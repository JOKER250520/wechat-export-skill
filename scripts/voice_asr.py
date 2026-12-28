#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""微信语音消息离线提取、可选原声导出与转写模块（零外部 ffmpeg 依赖）。

设计原则：
1. 不自写 SQLCipher 解密逻辑：复用已安装的 wechat-cli 的 AppContext / DBCache，
   只读打开 message\\media_*.db 的 VoiceInfo 表。
2. 零硬件绑定：CPU / NVIDIA CUDA 自动检测，CUDA 启用时优先尝试 BatchedInferencePipeline
   批处理加速，运行库缺失时自动平滑回退 CPU int8。
3. 大会话友好：
   - 匹配阶段仅缓存标量时长，转写阶段逐条流式解码（不囤积全量 PCM 数组）；
   - 两轮 + 全局最小时长误差配对 + 跨分钟严格 <=1.0s 补配对；
   - 本地持久化增量缓存与断点续传（默认 %USERPROFILE%\\wx-export\\_cache\\voice_<hash>.json，
     每 20 条原子落盘，文件名不含对方姓名/wxid，创建后收紧 ACL）；
   - 支持 --job 独立后台运行模式，实时写 voice_status.json 并定期原子回写合并后的文档。
4. 可选原声归档：export_audio=True 时优先用 PyAV Ogg/Opus（24kbps，比 WAV 小约 9 倍，
   浏览器原生可播）导出至 <out_dir>/audio/，不可用时自动退回标准库 WAV。
5. 全程离线、零正文上屏：终端、日志与 voice_status.json 只含计数与状态。
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import hashlib
import io
import json
import os
import pathlib
import sqlite3
import tempfile
import wave
from pathlib import Path
from typing import Callable


class VoiceError(RuntimeError):
    pass


class MissingVoiceDepsError(VoiceError):
    pass


DEFAULT_MODEL = "small"
SAMPLE_RATE = 16000
SILK_MAGIC = b"#!SILK_V3"
WECHAT_SILK_MAGIC = b"\x02#!SILK_V3"
CACHE_DIR = Path.home() / "wx-export" / "_cache"
CACHE_SAVE_EVERY = 20
DOC_FLUSH_EVERY = 200
DOC_FLUSH_INTERVAL_S = 60.0


def _say_default(msg: str, tone: str = "") -> None:
    tag = {"ok": "[OK] ", "warn": "[!]  ", "step": "     "}.get(tone, "")
    print(tag + msg, flush=True)


def probe_voice_env() -> dict:
    """只读探测语音转写依赖与密钥缓存中的 media_*.db 键（不读取任何密钥值或音频）。"""
    decoder = None
    try:
        import pysilk  # noqa: F401  # type: ignore
        decoder = "pysilk"
    except ImportError:
        try:
            import pilk  # noqa: F401  # type: ignore
            decoder = "pilk"
        except ImportError:
            decoder = None

    fw_ok = False
    cuda_devs = 0
    try:
        import ctranslate2  # type: ignore
        import faster_whisper  # noqa: F401  # type: ignore
        fw_ok = True
        try:
            cuda_devs = int(ctranslate2.get_cuda_device_count())
        except Exception:
            cuda_devs = 0
    except ImportError:
        fw_ok = False

    opus_ok = False
    try:
        import av  # type: ignore
        av.Codec("libopus", "w")
        opus_ok = True
    except Exception:
        opus_ok = False

    media_key_count = 0
    kp = Path.home() / ".wechat-cli" / "all_keys.json"
    if kp.exists():
        try:
            keys = json.loads(kp.read_text(encoding="utf-8-sig"))
            media_key_count = sum(1 for k in keys if "media" in k.lower())
        except Exception:
            media_key_count = 0

    return {
        "decoder": decoder,
        "faster_whisper": fw_ok,
        "cuda_devices": cuda_devs,
        "opus_encoder": opus_ok,
        "media_keys": media_key_count,
        "ready": bool(decoder and fw_ok),
    }


def check_optional_deps() -> tuple:
    """延迟导入可选依赖（优先 silk-python 预编译 wheel，兼容 pilk），避免影响普通导出。"""
    missing = []
    decoder_kind = None
    decoder_mod = None
    fw_mod = None
    ct2_mod = None
    try:
        import pysilk as decoder_mod  # type: ignore
        decoder_kind = "pysilk"
    except ImportError:
        try:
            import pilk as decoder_mod  # type: ignore
            decoder_kind = "pilk"
        except ImportError:
            missing.append("silk-python")
    try:
        import ctranslate2 as ct2_mod  # type: ignore
        import faster_whisper as fw_mod  # type: ignore
    except ImportError:
        missing.append("faster-whisper")
    if missing:
        pkgs = " ".join(missing)
        raise MissingVoiceDepsError(
            f"缺少语音转写可选依赖：{pkgs}；"
            f"建议运行 setup.cmd（或 pip install -U {pkgs}）"
        )
    return (decoder_kind, decoder_mod), fw_mod, ct2_mod


def _load_wechat_cli_context():
    """复用 wechat-cli 自身的 AppContext 与密钥缓存，不自写解密实现。"""
    try:
        from wechat_cli.core.context import AppContext  # type: ignore
    except ImportError as exc:
        raise VoiceError(
            f"无法导入 wechat-cli 的上下文接口（可能上游版本结构已变）：{exc}"
        ) from exc
    cfg_path = Path.home() / ".wechat-cli" / "config.json"
    if not cfg_path.exists():
        raise VoiceError("缺少 ~/.wechat-cli/config.json，请先运行 wechat-cli init")
    try:
        return AppContext(str(cfg_path))
    except Exception as exc:
        raise VoiceError(f"初始化 wechat-cli 上下文失败：{exc}") from exc


def extract_voice_candidates(username: str, include_blob: bool = True) -> list[dict]:
    """遍历所有 message\\media_*.db 分片，按 Name2Id 提取目标会话的 VoiceInfo 行。
    include_blob=False 时仅读取时间戳与 ID 元数据（用于快速估算，避免把全会话音频读入内存）。
    """
    if not username:
        return []
    ctx = _load_wechat_cli_context()
    media_keys = sorted(k for k in ctx.all_keys if "media" in k.lower())
    if not media_keys:
        raise VoiceError("密钥缓存中未找到 media_*.db，请打开微信并执行 wechat-cli init --force")

    candidates: list[dict] = []
    for rel_key in media_keys:
        db_path = ctx.cache.get(rel_key)
        if not db_path:
            continue
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "Name2Id" not in tables or "VoiceInfo" not in tables:
                continue
            n2i = con.execute(
                "SELECT rowid FROM Name2Id WHERE user_name = ?", (username,)
            ).fetchone()
            if not n2i:
                continue
            chat_id = n2i[0]
            if include_blob:
                rows = con.execute(
                    "SELECT create_time, local_id, svr_id, voice_data "
                    "FROM VoiceInfo WHERE chat_name_id = ? "
                    "ORDER BY create_time ASC, local_id ASC",
                    (chat_id,),
                ).fetchall()
                for ct, lid, sid, blob in rows:
                    if not blob:
                        continue
                    candidates.append(
                        {
                            "key": (rel_key, int(ct), int(lid), int(sid)),
                            "create_time": int(ct),
                            "local_id": int(lid),
                            "svr_id": int(sid),
                            "data": bytes(blob),
                        }
                    )
            else:
                rows = con.execute(
                    "SELECT create_time, local_id, svr_id "
                    "FROM VoiceInfo WHERE chat_name_id = ? AND voice_data IS NOT NULL AND length(voice_data) > 0 "
                    "ORDER BY create_time ASC, local_id ASC",
                    (chat_id,),
                ).fetchall()
                for ct, lid, sid in rows:
                    candidates.append(
                        {
                            "key": (rel_key, int(ct), int(lid), int(sid)),
                            "create_time": int(ct),
                            "local_id": int(lid),
                            "svr_id": int(sid),
                        }
                    )
        finally:
            con.close()

    candidates.sort(key=lambda c: (c["create_time"], c["local_id"]))
    return candidates


def normalize_silk_bytes(blob: bytes) -> bytes:
    """去掉微信私有 0x02 前缀，返回标准 SILK_V3 字节流。"""
    if blob.startswith(WECHAT_SILK_MAGIC):
        return blob[1:]
    if blob.startswith(SILK_MAGIC):
        return blob
    idx = blob.find(SILK_MAGIC)
    if 0 <= idx <= 16:
        return blob[idx:]
    return blob


def decode_silk_to_pcm(
    decoder: tuple[str, object],
    blob: bytes,
    work_dir: Path,
    tag: str,
    sample_rate: int = SAMPLE_RATE,
) -> bytes:
    """把 SILK v3 解码为 16-bit signed LE 单声道 PCM 字节流。"""
    kind, mod = decoder
    silk_bytes = normalize_silk_bytes(blob)
    if kind == "pysilk":
        pcm_buf = io.BytesIO()
        mod.decode(io.BytesIO(silk_bytes), pcm_buf, sample_rate)
        pcm_data = pcm_buf.getvalue()
    else:
        silk_path = work_dir / f"{tag}.silk"
        pcm_path = work_dir / f"{tag}.pcm"
        silk_path.write_bytes(silk_bytes)
        try:
            try:
                mod.decode(str(silk_path), str(pcm_path), pcm_rate=sample_rate)
            except TypeError:
                mod.decode(str(silk_path), str(pcm_path), sample_rate)
            pcm_data = pcm_path.read_bytes()
        finally:
            for p in (silk_path, pcm_path):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass
    if not pcm_data:
        raise VoiceError("SILK 解码结果为空")
    if len(pcm_data) % 2:
        pcm_data = pcm_data[:-1]
    return pcm_data


def pcm_to_float_audio(pcm_data: bytes, sample_rate: int = SAMPLE_RATE):
    """把 16-bit PCM 转为 float32 numpy 数组并返回 (audio, dur_s)。"""
    import numpy as np  # type: ignore

    audio = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
    dur_s = round(len(audio) / float(sample_rate), 2)
    return audio, dur_s


def decode_silk_to_audio(
    decoder: tuple[str, object],
    blob: bytes,
    work_dir: Path,
    tag: str,
    sample_rate: int = SAMPLE_RATE,
):
    pcm_data = decode_silk_to_pcm(decoder, blob, work_dir, tag, sample_rate=sample_rate)
    return pcm_to_float_audio(pcm_data, sample_rate=sample_rate)


def export_pcm_audio(
    pcm_data: bytes,
    audio_dir: Path,
    stem: str,
    sample_rate: int = SAMPLE_RATE,
) -> str:
    """把 PCM 导出为可直接在浏览器/手机播放的音频文件（优先 Ogg/Opus 24kbps，回退 WAV）。"""
    audio_dir.mkdir(parents=True, exist_ok=True)
    # 优先用 PyAV 的 libopus 写小体积 .ogg（4 小时约 50MB，而非 WAV 的 500MB）
    try:
        import av  # type: ignore
        import numpy as np  # type: ignore

        av.Codec("libopus", "w")
        samples = np.frombuffer(pcm_data, dtype=np.int16)
        out_path = audio_dir / f"{stem}.ogg"
        tmp_path = audio_dir / f"{stem}.ogg.tmp"
        with av.open(str(tmp_path), mode="w", format="ogg") as container:
            stream = container.add_stream("libopus", rate=sample_rate)
            # 兼容 PyAV 19+ cctx 与老版本直接属性
            if hasattr(stream, "cctx") and stream.cctx is not None:
                try:
                    stream.cctx.layout = "mono"
                    stream.cctx.bit_rate = 24000
                except Exception:
                    pass
            else:
                stream.layout = "mono"
                stream.bit_rate = 24000
            frame = av.AudioFrame.from_ndarray(
                samples.reshape(1, -1), format="s16", layout="mono"
            )
            frame.sample_rate = sample_rate
            for pkt in stream.encode(frame):
                container.mux(pkt)
            for pkt in stream.encode():
                container.mux(pkt)
        os.replace(tmp_path, out_path)
        return f"audio/{out_path.name}"
    except Exception:
        # 清理可能残留的 .ogg.tmp
        try:
            tp = audio_dir / f"{stem}.ogg.tmp"
            if tp.exists():
                tp.unlink()
        except OSError:
            pass

    out_path = audio_dir / f"{stem}.wav"
    tmp_path = audio_dir / f"{stem}.wav.tmp"
    with wave.open(str(tmp_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)
    os.replace(tmp_path, out_path)
    return f"audio/{out_path.name}"


def _msg_window(ts_str: str) -> tuple[int, int]:
    parsed = dt.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    t0 = int(parsed.timestamp())
    if parsed.second == 0:
        return t0 - 5, t0 + 65
    return t0 - 5, t0 + 5


def match_candidates_to_voices(
    voice_items: list[dict],
    candidates: list[dict],
    decode_dur_fn: Callable[[dict, int], float | None] | None = None,
) -> tuple[list[dict | None], int]:
    """两轮 + 全局最小差值一对一配对 + 跨分钟严格 <=1.0s 补配对。"""
    n = len(voice_items)
    matched: list[dict | None] = [None] * n
    used: set[tuple] = set()
    dur_cache: dict[tuple, float | None] = {}
    dur_mismatch = 0

    def _cand_dur(cand: dict, seq: int) -> float | None:
        ck = cand["key"]
        if ck not in dur_cache:
            dur_cache[ck] = decode_dur_fn(cand, seq) if decode_dur_fn else None
        return dur_cache[ck]

    c_times = [c["create_time"] for c in candidates]

    def _pool_indices(lo: int, hi: int) -> list[int]:
        i0 = bisect.bisect_left(c_times, lo)
        i1 = bisect.bisect_right(c_times, hi)
        return [ci for ci in range(i0, i1) if candidates[ci]["key"] not in used]

    with_dur = [i for i, it in enumerate(voice_items) if it.get("dur_s") is not None]
    without_dur = [i for i, it in enumerate(voice_items) if it.get("dur_s") is None]

    single_candidates: list[tuple[int, int]] = []
    multi_edges: list[tuple[float, int, int, int, int]] = []
    seq = 0
    for mi in with_dur:
        lo, hi = _msg_window(voice_items[mi]["ts"])
        pidx = _pool_indices(lo, hi)
        if not pidx:
            continue
        if len(pidx) == 1:
            single_candidates.append((mi, pidx[0]))
        else:
            target_dur = float(voice_items[mi]["dur_s"])
            for ci in pidx:
                cand = candidates[ci]
                if decode_dur_fn is not None:
                    real_dur = _cand_dur(cand, seq)
                    seq += 1
                    diff = abs(real_dur - target_dur) if real_dur is not None else 9999.0
                else:
                    diff = 0.0
                multi_edges.append((diff, cand["create_time"], cand["local_id"], mi, ci))

    all_edges: list[tuple[float, int, int, int, int]] = list(multi_edges)
    for mi, ci in single_candidates:
        cand = candidates[ci]
        target_dur = float(voice_items[mi]["dur_s"])
        if decode_dur_fn is not None:
            real_dur = _cand_dur(cand, seq)
            seq += 1
            diff = abs(real_dur - target_dur) if real_dur is not None else 9999.0
        else:
            diff = 0.0
        all_edges.append((diff, cand["create_time"], cand["local_id"], mi, ci))

    all_edges.sort(key=lambda e: (e[0], e[1], e[2]))
    assigned_msgs: set[int] = set()
    for diff, _, _, mi, ci in all_edges:
        if mi in assigned_msgs:
            continue
        ck = candidates[ci]["key"]
        if ck in used:
            continue
        matched[mi] = candidates[ci]
        assigned_msgs.add(mi)
        used.add(ck)
        if decode_dur_fn is not None and 1.5 < diff < 9990.0:
            dur_mismatch += 1

    # 跨分钟补配对（严格时长误差 <=1.0s）
    unmatched_dur = [i for i in with_dur if matched[i] is None]
    if unmatched_dur:
        wide_edges: list[tuple[float, int, int, int, int]] = []
        for mi in unmatched_dur:
            lo, hi = _msg_window(voice_items[mi]["ts"])
            pidx = _pool_indices(lo - 115, hi + 115)
            if not pidx:
                continue
            target_dur = float(voice_items[mi]["dur_s"])
            for ci in pidx:
                cand = candidates[ci]
                if decode_dur_fn is not None:
                    real_dur = _cand_dur(cand, seq)
                    seq += 1
                    diff = abs(real_dur - target_dur) if real_dur is not None else 9999.0
                    if diff <= 1.0:
                        wide_edges.append((diff, abs(cand["create_time"] - (lo + 5)), cand["local_id"], mi, ci))
                else:
                    wide_edges.append((0.0, abs(cand["create_time"] - (lo + 5)), cand["local_id"], mi, ci))
        wide_edges.sort(key=lambda e: (e[0], e[1], e[2]))
        for _, _, _, mi, ci in wide_edges:
            if matched[mi] is not None:
                continue
            ck = candidates[ci]["key"]
            if ck in used:
                continue
            matched[mi] = candidates[ci]
            used.add(ck)

    # 第二轮：无 dur_s 空壳行仅配剩余未使用候选
    for mi in without_dur:
        lo, hi = _msg_window(voice_items[mi]["ts"])
        pidx = _pool_indices(lo, hi)
        if not pidx:
            continue
        cand = candidates[pidx[0]]
        matched[mi] = cand
        used.add(cand["key"])

    return matched, dur_mismatch


def _cache_file_for(username: str) -> Path:
    digest = hashlib.sha256((username or "unknown").encode("utf-8")).hexdigest()[:16]
    return CACHE_DIR / f"voice_{digest}.json"


def _cand_cache_key(cand: dict, model_name: str, lang: str) -> str:
    return (
        f"{cand['create_time']}:{cand['local_id']}:{cand['svr_id']}:"
        f"{model_name or DEFAULT_MODEL}:{lang or 'zh'}"
    )


def _load_voice_cache(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _save_voice_cache(
    path: Path,
    cache: dict[str, dict],
    protect_dir_fn: Callable[[Path], bool] | None = None,
) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if protect_dir_fn is not None:
        try:
            protect_dir_fn(CACHE_DIR)
        except Exception:
            pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def clear_voice_cache(username: str | None = None) -> int:
    if not CACHE_DIR.exists():
        return 0
    if username:
        p = _cache_file_for(username)
        if p.exists():
            p.unlink()
            return 1
        return 0
    removed = 0
    for p in CACHE_DIR.glob("voice_*.json"):
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _is_cuda_runtime_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("cuda", "cublas", "cudnn", "gpu", "driver", "nvrtc"))


def load_whisper_model(
    fw_mod,
    ct2_mod,
    model_name: str,
    device_pref: str,
    say: Callable[[str, str], None],
):
    resolved_model = model_name or DEFAULT_MODEL
    cuda_available = False
    try:
        cuda_available = ct2_mod.get_cuda_device_count() > 0
    except Exception:
        cuda_available = False

    def _build(dev: str, ctype: str):
        return fw_mod.WhisperModel(resolved_model, device=dev, compute_type=ctype)

    if device_pref == "cuda" or (device_pref == "auto" and cuda_available):
        try:
            model = _build("cuda", "float16")
            return model, "cuda", "float16", resolved_model
        except Exception as exc:
            if device_pref == "cuda":
                raise VoiceError(f"CUDA 加载模型失败（可改用 -VoiceDevice cpu）：{exc}") from exc
            say(f"CUDA 初始化失败，自动回退 CPU int8（{type(exc).__name__}）", "warn")

    try:
        model = _build("cpu", "int8")
        return model, "cpu", "int8", resolved_model
    except Exception as exc:
        raise VoiceError(
            f"加载语音模型 '{resolved_model}' 失败：{exc}\n"
            "     网络较慢可设置 HF_ENDPOINT=https://hf-mirror.com，"
            "或传入本地模型目录 -VoiceModel <路径>"
        ) from exc


def _join_segments(texts: list[str]) -> str:
    out = ""
    for raw in texts:
        part = raw.strip()
        if not part:
            continue
        if out and out[-1].isascii() and out[-1].isalnum() and part[0].isascii() and part[0].isalnum():
            out += " " + part
        else:
            out += part
    return out


def _audio_stem(item: dict) -> str:
    stamp = item.get("ts", "").replace("-", "").replace(":", "").replace(" ", "_")
    return f"{int(item.get('i') or 0):05d}_{stamp}"


def write_status_file(status_path: Path | None, state: str, stats: dict,
                      done: int, todo_total: int, started_at: dt.datetime,
                      error: str = "", pid: int | None = None) -> None:
    if status_path is None:
        return
    elapsed = max((dt.datetime.now() - started_at).total_seconds(), 0.001)
    eta_s = None
    if state == "running" and done > 0 and todo_total > done:
        eta_s = round((elapsed / done) * (todo_total - done))
    payload = {
        "state": state,
        "pid": os.getpid() if pid is None else int(pid),
        "total_voices": stats.get("total", 0),
        "matched": stats.get("matched", 0),
        "missing": stats.get("missing", 0),
        "cached": stats.get("cached", 0),
        "todo_total": todo_total,
        "done": done,
        "transcribed": stats.get("transcribed", 0),
        "empty": stats.get("empty", 0),
        "failed": stats.get("failed", 0),
        "exported_audio": stats.get("exported_audio", 0),
        "model": stats.get("model", ""),
        "device": stats.get("device", ""),
        "compute_type": stats.get("compute_type", ""),
        "elapsed_s": round(elapsed, 1),
        "eta_s": eta_s,
        "error": error[:200] if error else "",
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    try:
        _atomic_write_json(status_path, payload)
    except OSError:
        pass


def estimate_uncached_voices(
    doc: dict,
    model_name: str = DEFAULT_MODEL,
    lang: str = "zh",
    use_cache: bool = True,
) -> dict:
    """快速估算待转写（未命中缓存）的语音条数与总时长，不加载 ASR 模型。"""
    voice_items = [m for m in doc.get("messages", []) if m.get("type") == "voice"]
    if not voice_items:
        return {"total": 0, "matched": 0, "cached": 0, "todo": 0, "todo_dur_s": 0.0}
    decoder, _, _ = check_optional_deps()
    username = str(doc.get("username") or "")
    candidates = extract_voice_candidates(username, include_blob=False)
    cache = _load_voice_cache(_cache_file_for(username)) if use_cache else {}

    # 估算时只按时间窗快配（不解码），速度毫秒级
    matched, _ = match_candidates_to_voices(voice_items, candidates, decode_dur_fn=None)
    matched_cnt = 0
    cached_cnt = 0
    todo_cnt = 0
    todo_dur_s = 0.0
    for item, cand in zip(voice_items, matched):
        if cand is None:
            continue
        matched_cnt += 1
        ckey = _cand_cache_key(cand, model_name or DEFAULT_MODEL, lang or "zh")
        hit = cache.get(ckey) if use_cache else None
        if isinstance(hit, dict) and hit.get("status") in ("ok", "empty"):
            cached_cnt += 1
        else:
            todo_cnt += 1
            if item.get("dur_s"):
                todo_dur_s += float(item["dur_s"])
    return {
        "total": len(voice_items),
        "matched": matched_cnt,
        "cached": cached_cnt,
        "todo": todo_cnt,
        "todo_dur_s": round(todo_dur_s, 1),
        "decoder": decoder[0],
    }


def transcribe_doc_voices(
    doc: dict,
    model_name: str = DEFAULT_MODEL,
    device_pref: str = "auto",
    lang: str = "zh",
    use_cache: bool = True,
    out_dir: Path | None = None,
    export_audio: bool = False,
    status_path: Path | None = None,
    on_flush: Callable[[dict], None] | None = None,
    protect_dir_fn: Callable[[Path], bool] | None = None,
    say: Callable[[str, str], None] = _say_default,
) -> dict:
    """原地为 doc['messages'] 中的语音消息写入 transcript / voice_status / audio_file。"""
    voice_items = [m for m in doc.get("messages", []) if m.get("type") == "voice"]
    resolved_model = model_name or DEFAULT_MODEL
    lang_norm = lang or "zh"
    stats = {
        "total": len(voice_items),
        "matched": 0,
        "missing": 0,
        "cached": 0,
        "transcribed": 0,
        "empty": 0,
        "failed": 0,
        "exported_audio": 0,
        "dur_mismatch": 0,
        "device": "",
        "compute_type": "",
        "model": resolved_model,
        "batched": False,
        "skipped_reason": "",
    }
    if not voice_items:
        return stats

    started_at = dt.datetime.now()
    write_status_file(status_path, "running", stats, 0, len(voice_items), started_at)

    decoder, fw_mod, ct2_mod = check_optional_deps()
    username = str(doc.get("username") or "")
    say(f"正在检索 media_*.db 中的语音数据（解码器：{decoder[0]}，共 {len(voice_items)} 条语音）...", "step")
    candidates = extract_voice_candidates(username)
    say(f"会话音频候选：{len(candidates)} 条", "step")

    cache_path = _cache_file_for(username)
    cache = _load_voice_cache(cache_path) if use_cache else {}
    audio_dir = (out_dir / "audio") if (export_audio and out_dir is not None) else None

    with tempfile.TemporaryDirectory(prefix="wxvoice_") as td:
        work_dir = Path(td)

        # 匹配阶段仅缓存标量时长，不囤积大块 PCM 数组
        def _decode_dur_only(cand: dict, idx: int) -> float | None:
            try:
                _, dur_s = decode_silk_to_audio(decoder, cand["data"], work_dir, f"m{idx}")
                return dur_s
            except Exception:
                return None

        matched, dur_mismatch = match_candidates_to_voices(
            voice_items, candidates, decode_dur_fn=_decode_dur_only
        )
        stats["dur_mismatch"] = dur_mismatch
        stats["matched"] = sum(1 for c in matched if c is not None)
        stats["missing"] = stats["total"] - stats["matched"]

        if stats["matched"] == 0:
            for item in voice_items:
                item["voice_status"] = "missing"
            stats["skipped_reason"] = "no_media"
            doc["voice_asr"] = stats
            write_status_file(status_path, "done", stats, 0, 0, started_at)
            say("未在本地 media_*.db 中匹配到任何音频（可能尚未在电脑微信加载）", "warn")
            return stats

        todo: list[tuple[int, dict, dict, str]] = []
        for idx, (item, cand) in enumerate(zip(voice_items, matched), 1):
            if cand is None:
                item["voice_status"] = "missing"
                continue
            if audio_dir is not None:
                # 若导出原声且尚无文件，直接从 cand 解码落盘一次
                stem = _audio_stem(item)
                if not ((audio_dir / f"{stem}.ogg").exists() or (audio_dir / f"{stem}.wav").exists()):
                    try:
                        pcm_tmp = decode_silk_to_pcm(decoder, cand["data"], work_dir, f"e{idx}")
                        rel_audio = export_pcm_audio(pcm_tmp, audio_dir, stem)
                        item["audio_file"] = rel_audio
                        stats["exported_audio"] += 1
                    except Exception:
                        pass
                else:
                    existing = f"{stem}.ogg" if (audio_dir / f"{stem}.ogg").exists() else f"{stem}.wav"
                    item["audio_file"] = f"audio/{existing}"
                    stats["exported_audio"] += 1

            ckey = _cand_cache_key(cand, resolved_model, lang_norm)
            hit = cache.get(ckey) if use_cache else None
            if isinstance(hit, dict) and hit.get("status") in ("ok", "empty"):
                item["transcript"] = hit.get("transcript", "")
                item["voice_status"] = hit["status"]
                if item.get("dur_s") is None and hit.get("dur_s") is not None:
                    item["dur_s"] = round(float(hit["dur_s"]), 1)
                stats["cached"] += 1
                if hit["status"] == "ok":
                    stats["transcribed"] += 1
                else:
                    stats["empty"] += 1
            else:
                todo.append((idx, item, cand, ckey))

        say(
            f"音频匹配：{stats['matched']} / {stats['total']} 条"
            + (f"（缺失 {stats['missing']} 条）" if stats["missing"] else "")
            + (f"（缓存命中 {stats['cached']} 条）" if stats["cached"] else "")
            + (f"（导出原声 {stats['exported_audio']} 个）" if audio_dir is not None else "")
            + (f"（时长偏差 >1.5s：{dur_mismatch} 条）" if dur_mismatch else ""),
            "step",
        )

        if not todo:
            stats["device"] = "cache"
            stats["compute_type"] = "-"
            doc["voice_asr"] = stats
            if on_flush is not None:
                on_flush(doc)
            write_status_file(status_path, "done", stats, 0, 0, started_at)
            say(
                f"语音全部命中本地缓存：成功 {stats['transcribed']} / 空 {stats['empty']} / 缺失 {stats['missing']}",
                "ok",
            )
            return stats

        model, dev, ctype, rmodel = load_whisper_model(fw_mod, ct2_mod, resolved_model, device_pref, say)
        stats["device"] = dev
        stats["compute_type"] = ctype
        stats["model"] = rmodel

        # GPU 上尝试使用 BatchedInferencePipeline 加速，失败则自动回退单条推理
        batched_pipe = None
        if dev == "cuda" and hasattr(fw_mod, "BatchedInferencePipeline"):
            try:
                batched_pipe = fw_mod.BatchedInferencePipeline(model=model)
                stats["batched"] = True
            except Exception:
                batched_pipe = None

        say(
            f"已加载本地 ASR 模型：{rmodel}（{dev} / {ctype}"
            + (" / batched" if batched_pipe else "")
            + f"，待转写 {len(todo)} 条）",
            "step",
        )
        if dev == "cuda" and rmodel == DEFAULT_MODEL:
            say("检测到 GPU：如需更高中文准确率可试 -VoiceModel large-v3-turbo", "step")

        t0 = dt.datetime.now()
        last_doc_flush = t0
        lang_arg = None if (not lang_norm or lang_norm.lower() == "auto") else lang_norm
        first_err: str | None = None
        dirty = 0

        def _fallback_to_cpu() -> None:
            nonlocal model, batched_pipe, dev, ctype
            say("CUDA 推理缺少运行库（如 cublas/cudnn），自动切换 CPU int8 继续...", "warn")
            model = fw_mod.WhisperModel(rmodel, device="cpu", compute_type="int8")
            batched_pipe = None
            dev, ctype = "cpu", "int8"
            stats["device"] = dev
            stats["compute_type"] = ctype
            stats["batched"] = False

        def _run_asr(audio) -> str:
            nonlocal batched_pipe
            try:
                if batched_pipe is not None:
                    segs, _ = batched_pipe.transcribe(
                        audio,
                        language=lang_arg,
                        batch_size=8,
                        condition_on_previous_text=False,
                    )
                else:
                    segs, _ = model.transcribe(
                        audio,
                        language=lang_arg,
                        beam_size=5,
                        vad_filter=True,
                        condition_on_previous_text=False,
                    )
                return _join_segments([s.text for s in segs])
            except Exception as exc:
                if dev == "cuda" and device_pref == "auto" and _is_cuda_runtime_error(exc):
                    _fallback_to_cpu()
                    segs, _ = model.transcribe(
                        audio,
                        language=lang_arg,
                        beam_size=5,
                        vad_filter=True,
                        condition_on_previous_text=False,
                    )
                    return _join_segments([s.text for s in segs])
                raise

        doc["voice_asr"] = stats
        write_status_file(status_path, "running", stats, 0, len(todo), started_at)

        try:
            for done_cnt, (idx, item, cand, ckey) in enumerate(todo, 1):
                try:
                    pcm_data = decode_silk_to_pcm(decoder, cand["data"], work_dir, f"v{idx}")
                    audio, real_dur = pcm_to_float_audio(pcm_data)
                    if item.get("dur_s") is None:
                        item["dur_s"] = round(real_dur, 1)
                    text = _run_asr(audio)
                    item["transcript"] = text
                    if text:
                        item["voice_status"] = "ok"
                        stats["transcribed"] += 1
                    else:
                        item["voice_status"] = "empty"
                        stats["empty"] += 1
                    if use_cache:
                        cache[ckey] = {
                            "status": item["voice_status"],
                            "transcript": text,
                            "dur_s": real_dur,
                        }
                        dirty += 1
                except Exception as exc:
                    item["voice_status"] = "failed"
                    stats["failed"] += 1
                    if first_err is None:
                        first_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                finally:
                    now_dt = dt.datetime.now()
                    if done_cnt % CACHE_SAVE_EVERY == 0 or done_cnt == len(todo):
                        if use_cache and dirty:
                            _save_voice_cache(cache_path, cache, protect_dir_fn)
                            dirty = 0
                        doc["voice_asr"] = stats
                        write_status_file(status_path, "running", stats, done_cnt, len(todo), started_at)
                        say(f"语音转写进度：{done_cnt} / {len(todo)}", "step")
                    # 降低写放大：大文档每 200 条或每 60 秒（以及结束/中断时）才全量回写
                    need_doc_flush = (
                        done_cnt == len(todo)
                        or done_cnt % DOC_FLUSH_EVERY == 0
                        or (now_dt - last_doc_flush).total_seconds() >= DOC_FLUSH_INTERVAL_S
                    )
                    if need_doc_flush and on_flush is not None:
                        doc["voice_asr"] = stats
                        on_flush(doc)
                        last_doc_flush = now_dt
        except KeyboardInterrupt:
            if use_cache and dirty:
                _save_voice_cache(cache_path, cache, protect_dir_fn)
            doc["voice_asr"] = stats
            if on_flush is not None:
                on_flush(doc)
            write_status_file(status_path, "interrupted", stats, done_cnt if "done_cnt" in locals() else 0, len(todo), started_at)
            say("收到中断信号，已保存当前进度与缓存；下次重跑可断点续传", "warn")
            raise
        finally:
            if use_cache and dirty:
                _save_voice_cache(cache_path, cache, protect_dir_fn)

        elapsed = (dt.datetime.now() - t0).total_seconds()
        say(
            f"语音转写完成：成功 {stats['transcribed']}（含缓存 {stats['cached']}）/ "
            f"空 {stats['empty']} / 失败 {stats['failed']} / 缺失 {stats['missing']}，耗时 {elapsed:.1f} 秒",
            "ok" if stats["failed"] == 0 else "warn",
        )
        if first_err:
            say(f"首条失败原因：{first_err}", "warn")

    doc["voice_asr"] = stats
    if on_flush is not None:
        on_flush(doc)
    write_status_file(status_path, "done", stats, len(todo), len(todo), started_at)
    return stats


def _run_job_from_meta(meta_path: Path) -> int:
    """后台独立作业入口：读 voice_job_meta.json，转写并实时回写全部输出文件。"""
    import sys

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import wxexport

    out_dir = Path(meta["out_dir"])
    jf = Path(meta["json_path"])
    status_path = Path(meta["status_path"])
    stem = meta["stem"]
    opts = meta.get("render_opts") or {}

    doc = json.loads(jf.read_text(encoding="utf-8"))
    gaps = wxexport.compute_gaps(doc)

    def _on_flush(cur_doc: dict) -> None:
        wxexport.write_outputs(cur_doc, gaps, out_dir, stem, opts)

    try:
        transcribe_doc_voices(
            doc,
            model_name=meta.get("model", DEFAULT_MODEL),
            device_pref=meta.get("device", "auto"),
            lang=meta.get("lang", "zh"),
            use_cache=bool(meta.get("use_cache", True)),
            out_dir=out_dir,
            export_audio=bool(meta.get("export_audio", False)),
            status_path=status_path,
            on_flush=_on_flush,
            protect_dir_fn=wxexport.protect_dir,
            say=wxexport.say,
        )
        _on_flush(doc)
        return 0
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        va_info = dict(doc.get("voice_asr") or {"total": doc.get("types", {}).get("voice", 0)})
        va_info["skipped_reason"] = "voice_error"
        va_info["error"] = err_msg[:160]
        doc["voice_asr"] = va_info
        try:
            _on_flush(doc)
        except Exception:
            pass
        write_status_file(
            status_path,
            "failed",
            va_info,
            0,
            0,
            dt.datetime.now(),
            error=err_msg,
        )
        _say_default(f"后台语音作业失败：{exc}", "warn")
        return 1
    finally:
        try:
            if meta_path.exists():
                meta_path.unlink()
        except OSError:
            pass


def _cli_main() -> int:
    ap = argparse.ArgumentParser(
        prog="voice_asr",
        description="对 wxchat/1 导出的 JSON 执行离线语音转写（支持断点续传与后台作业，不打印正文）。",
    )
    ap.add_argument("json_path", nargs="?", help="*_聊天记录.json 文件路径")
    ap.add_argument("--job", help="内部后台作业元数据文件路径（voice_job_meta.json）")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="faster-whisper 模型名或本地目录（默认 small）")
    ap.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    ap.add_argument("--lang", default="zh", help="语言代码（默认 zh，auto 自动识别）")
    ap.add_argument("--export-audio", action="store_true", help="同时导出原声（Ogg/Opus 或 WAV）")
    ap.add_argument("--no-cache", action="store_true", help="忽略本地转写缓存强制重跑")
    ap.add_argument("--clear-cache", action="store_true", help="清空本地语音转写缓存后退出")
    args = ap.parse_args()

    if args.job:
        return _run_job_from_meta(pathlib.Path(args.job))
    if args.clear_cache:
        cnt = clear_voice_cache()
        _say_default(f"已清理 {cnt} 个语音转写缓存文件", "ok")
        return 0
    if not args.json_path:
        ap.error("请提供 *_聊天记录.json 文件路径，或使用 --clear-cache / --job")

    jp = pathlib.Path(args.json_path)
    doc = json.loads(jp.read_text(encoding="utf-8"))
    transcribe_doc_voices(
        doc,
        model_name=args.model,
        device_pref=args.device,
        lang=args.lang,
        use_cache=not args.no_cache,
        out_dir=jp.parent,
        export_audio=args.export_audio,
    )
    _atomic_write_json(jp, doc)
    _say_default(f"已回写 {jp}", "ok")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(_cli_main())
    except VoiceError as exc:
        _say_default(str(exc), "warn")
        raise SystemExit(1)
