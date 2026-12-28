#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""微信聊天记录导出（本地直读 · 全程离线）。只导出，不做分析。

Why Python: 中文 Windows 下 wechat-cli 的 stdout 是 GBK，遇到 ❤ 之类字符会
UnicodeEncodeError；这里用 UTF-8 环境变量 + bytes 解码彻底避开。同时不把任何
聊天正文打到终端。

用法见 wx-export.cmd 或下方 --help。
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 已验证配合的 wechat-cli 版本（上游改输出格式时供提示）
TESTED_CLI_VERSION = "0.2.4"
MAX_EMPTY_WINDOWS = 24
SYSTEM_SENDERS = {"系统", "[系统]", "system", "系统消息", "?"}
RE_USER_PATH = re.compile(r"([A-Za-z]:\\Users\\)[^\\/\s]+", re.I)


# ---------------------------------------------------------------- 终端输出

def say(msg: str, tone: str = "") -> None:
    """打印进度。只允许计数/路径/状态，绝不打印聊天正文。"""
    tag = {"ok": "[OK] ", "warn": "[!]  ", "step": "     "}.get(tone, "")
    line = tag + msg
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)


def mask_path(path_str: str) -> str:
    """掩码路径中的 wxid 与 Windows 用户名，便于安全贴出 -Check 输出。"""
    s = RE_WXID.sub("wxid_***", path_str)
    s = RE_USER_PATH.sub(r"\1<user>", s)
    return s


class CliError(RuntimeError):
    pass


# ---------------------------------------------------------------- wechat-cli

def find_cli() -> list[str]:
    exe = shutil.which("wechat-cli")
    if exe:
        return [exe]
    probe = subprocess.run([sys.executable, "-c", "import wechat_cli"],
                           capture_output=True)
    if probe.returncode == 0:
        return [sys.executable, "-m", "wechat_cli"]
    raise CliError("找不到 wechat-cli：pip install -U wechat-cli")


def cli(argv: list[str], base: list[str]) -> str:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(base + argv, capture_output=True, env=env)
    out = p.stdout.decode("utf-8", "replace")
    if p.returncode != 0 or not out.strip():
        tail = p.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise CliError(
            f"wechat-cli {argv[0]} 失败(exit {p.returncode})"
            + ("：" + " / ".join(tail) if tail else "（无输出，多半会话名不对）")
        )
    return out


def cli_json(argv: list[str], base: list[str]):
    text = cli(argv, base)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise CliError(f"wechat-cli {argv[0]} 输出不是 JSON，首行：{text.splitlines()[0][:60]}")


def sessions(base: list[str]) -> list[dict]:
    return cli_json(["sessions", "--limit", "3000", "--format", "json"], base)


def stats(name: str, base: list[str]) -> dict:
    return cli_json(["stats", name, "--format", "json"], base)


def history(name: str, d0: dt.date, d1: dt.date, limit: int,
            want_media: bool, base: list[str]) -> dict:
    argv = ["history", name, "--limit", str(limit), "--format", "json",
            "--start-time", f"{d0} 00:00:00", "--end-time", f"{d1} 23:59:59"]
    if want_media:
        argv.append("--media")
    return cli_json(argv, base)


# ---------------------------------------------------------------- 消息解析

RE_LINE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})(?::(\d{2}))?\] ([^:\n]{1,120}): ?(.*)$", re.S)
# 系统消息没有「发送者:」分隔，形如 [ts] [系统] <sysmsg …>
RE_SYS = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})(?::(\d{2}))?\] (\[系统\]|系统|系统消息) (.*)$", re.S)
# 兜底：任何以时间戳开头的行都不丢，标成 unknown 保留原文
RE_ANY = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})(?::(\d{2}))?\] (.*)$", re.S)
RE_WXID = re.compile(r"wxid_[A-Za-z0-9_-]+")
RE_RECALL_LINE = re.compile(r'^.{0,40}撤回了一条消息[。！!]?$')
TYPE_MAP = [
    ("[动画表情]", "sticker"), ("[图片]", "image"), ("[表情]", "sticker"),
    ("[语音]", "voice"), ("[视频]", "video"), ("[文件]", "file"),
    ("[链接]", "link"), ("[位置]", "location"), ("[通话]", "call"),
    ("[小程序]", "miniprogram"), ("[转账]", "transfer"), ("[红包]", "redpacket"),
    ("[名片]", "card"), ("[撤回]", "recall"), ("[系统]", "system"),
]
RE_VOICE = re.compile(r'voicelength="(\d+)"')
# 优先匹配带常见扩展名且可含空格的 Windows 路径，再兜底无空格路径
RE_PATH_EXT = re.compile(
    r'[A-Za-z]:\\[^"<>|\r\n]+?\.(?:dat|jpg|jpeg|png|gif|webp|bmp|mp4|mov|mkv|avi|'
    r'amr|silk|mp3|wav|m4a|pdf|docx?|xlsx?|pptx?|zip|rar|7z|txt|csv)(?=$|[\s"<>|])',
    re.I,
)
RE_PATH = re.compile(r'(?:[A-Za-z]:\\[^\s"<>，。；、！？：（）【】《》“”‘’]+)')
RE_AT = re.compile(r"@[^\s@]{1,40}")


def classify(body: str):
    text = body.strip()
    for prefix, kind in TYPE_MAP:
        if text.startswith(prefix):
            return kind, text[len(prefix):].strip()
    if text.startswith("<?xml") or text.startswith("<msg") or text.startswith("<sysmsg"):
        return "system", text
    return "text", body


def parse_one(raw: str, is_group: bool):
    # 先匹配系统行，防止系统消息正文里的冒号被 RE_LINE 抢匹配
    m = RE_SYS.match(raw)
    if m:
        date, hhmm, sec, sender, body = m.groups()
    else:
        m = RE_LINE.match(raw)
        if m:
            date, hhmm, sec, sender, body = m.groups()
        else:
            m = RE_ANY.match(raw)
            if not m:
                return None
            date, hhmm, sec, body = m.groups()
            sender = "?"
    kind, content = classify(body)
    body_stripped = body.strip()
    if (
        (kind == "system" and ("revokemsg" in body or "撤回了一条消息" in body))
        or RE_RECALL_LINE.match(body_stripped)
    ):
        kind = "recall"
    if sender == "me":
        role = "me"
    elif sender in SYSTEM_SENDERS:
        role = "system"
    else:
        role = "member" if is_group else "other"

    item = {
        "i": 0,
        "date": date,
        "time": hhmm if not sec else f"{hhmm}:{sec}",
        "ts": f"{date} {hhmm}" + (f":{sec}" if sec else ":00"),
        "sender": sender,
        "role": role,
        "type": kind,
        "content": content if kind == "text" else "",
        "raw": raw,
    }
    if kind == "voice":
        mv = RE_VOICE.search(body)
        item["dur_s"] = round(int(mv.group(1)) / 1000, 1) if mv else None
    mp = RE_PATH_EXT.search(body) or RE_PATH.search(body)
    if mp:
        item["media"] = mp.group(0)
    if kind == "text" and content.startswith("@") and RE_AT.match(content):
        item["mention"] = True
    return item


# ---------------------------------------------------------------- 抓取

def fetch_all(name: str, total: int, start: dt.date | None, end: dt.date | None,
              chunk: int, limit: int, want_media: bool, base: list[str]):
    """按时间窗倒序分片抓取，命中上限就二分。返回 (messages, windows, failures, meta)。"""
    chunks: list[tuple[dt.date, list[str]]] = []
    windows: list[dict] = []
    failures = 0
    truncated = 0
    stopped_early = False
    fetched_count = 0

    def grab(d0: dt.date, d1: dt.date, depth: int = 0) -> None:
        nonlocal failures, truncated, fetched_count
        resp = history(name, d0, d1, limit, want_media, base)
        msgs = resp.get("messages") or []
        failures += len(resp.get("failures") or [])
        if len(msgs) >= limit:
            if d1 > d0 and depth < 12:
                mid = d0 + dt.timedelta(days=(d1 - d0).days // 2)
                say(f"命中上限 {limit}，二分 {d0} → {mid} / {mid + dt.timedelta(days=1)} → {d1}", "step")
                grab(d0, mid, depth + 1)
                grab(mid + dt.timedelta(days=1), d1, depth + 1)
                return
            truncated += 1
            windows.append({"window": f"{d0} ~ {d1}", "count": len(msgs), "truncated": True})
            say(f"[{len(windows):>3}] {d0} → {d1}  {len(msgs)} 条（已达单窗上限，可能截断）", "warn")
        else:
            windows.append({"window": f"{d0} ~ {d1}", "count": len(msgs)})
            say(f"[{len(windows):>3}] {d0} → {d1}  " + (f"{len(msgs)} 条" if msgs else "空窗"))
        chunks.append((d0, msgs))
        fetched_count += len(msgs)

    cursor = end or dt.date.today()
    empty_streak = 0
    guard = 0
    while True:
        guard += 1
        if guard > 800:
            stopped_early = True
            say("窗口数达上限 800，提前结束", "warn")
            break
        w0 = cursor - dt.timedelta(days=chunk - 1)
        if start and w0 < start:
            w0 = start
        before = fetched_count
        grab(w0, cursor)
        got = fetched_count - before

        if start:
            if w0 <= start:
                break
        else:
            if total > 0 and fetched_count >= total:
                break
            empty_streak = empty_streak + 1 if got == 0 else 0
            if empty_streak >= MAX_EMPTY_WINDOWS:
                if total == 0 or fetched_count < total:
                    stopped_early = True
                    say(
                        f"连续 {MAX_EMPTY_WINDOWS} 个空窗口提前停止"
                        + (f"（仍差 {total - fetched_count:,} 条，若存在更早断联请用 -Start 指定起始日期）"
                           if total > fetched_count else ""),
                        "warn",
                    )
                break
        nxt = w0 - dt.timedelta(days=1)
        if nxt.year < 2011:
            break
        cursor = nxt

    # 按窗口起日升序拼接，保证同分钟消息保持自然时间顺序
    chunks.sort(key=lambda pair: pair[0])
    acc: list[str] = []
    for _, msgs in chunks:
        acc.extend(msgs)

    meta = {"truncated_windows": truncated, "stopped_early": stopped_early}
    return acc, windows, failures, meta


# ---------------------------------------------------------------- 数据集

def build(raws: list[str], is_group: bool, chat: str, username: str,
          failures: int, windows: list[dict], total: int) -> dict:
    items, unparsed = [], 0
    dropped: list[str] = []
    for raw in raws:
        it = parse_one(raw, is_group)
        if it is None:
            unparsed += 1
            if len(dropped) < 5:
                dropped.append(raw[:16] + "…")
        else:
            items.append(it)
    items.sort(key=lambda x: x["ts"])
    for n, it in enumerate(items, 1):
        it["i"] = n

    def counter(key):
        return dict(collections.Counter(x[key] for x in items).most_common())

    return {
        "schema": "wxchat/1",
        "chat": chat,
        "username": username,
        "is_group": is_group,
        "source": "wechat-cli history（SQLCipher 直读本地库，全程离线）",
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "range": {"start": items[0]["ts"] if items else None,
                  "end": items[-1]["ts"] if items else None},
        "message_count": len(items),
        "wechat_total": total,
        "types": counter("type"),
        "senders": counter("sender"),
        "media_failures": failures,
        "unparsed": unparsed,
        "unparsed_samples": dropped,
        "windows": windows,
        "field_notes": {
            "ts": "YYYY-MM-DD HH:MM:SS，排序与筛选用",
            "date/time": "微信界面显示的日期与时间（原始精度到分钟）",
            "sender": "原始发送者：me=本人，其余为会话标题/群成员昵称",
            "role": "me / other（单聊对方）/ member（群成员）/ system",
            "type": "text image sticker voice video file link location call "
                    "miniprogram transfer redpacket card system recall",
            "content": "仅文字消息有正文",
            "raw": "原始行（含类型前缀/XML），用于核对；分享前务必丢弃",
            "media": "本地媒体绝对路径（需 --media 解析）",
            "dur_s": "语音时长（秒）",
            "transcript": "语音离线转写文本（已装语音依赖且未传 -NoVoice 时写入；分享前会随 -Redact 一并打码）",
            "voice_status": "语音转写状态：ok / empty / missing / failed",
            "audio_file": "可选原声音频相对路径（仅 -ExportAudio 时写入，share_* 会丢弃）",
        },
        "messages": items,
    }


def atomic_write_text(path: Path, text: str) -> None:
    """原子写文本文件（先写 .tmp 再 replace），防止中途中断或后台回写留下残缺文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def compute_gaps(doc: dict) -> list[tuple[str, str, int]]:
    gaps = []
    msgs = doc.get("messages") or []
    for prev, cur in zip(msgs, msgs[1:]):
        d1 = dt.datetime.strptime(prev["ts"], "%Y-%m-%d %H:%M:%S")
        d2 = dt.datetime.strptime(cur["ts"], "%Y-%m-%d %H:%M:%S")
        if (d2 - d1).days >= 7:
            gaps.append((prev["ts"][:16], cur["ts"][:16], (d2 - d1).days))
    return gaps


def _voice_md_body(it: dict, include_audio: bool = False) -> str:
    dur = it.get("dur_s")
    label = f"[语音 {dur if dur is not None else '?'}s]"
    tr = (it.get("transcript") or "").strip()
    parts = [label]
    if tr:
        parts.append(tr.replace("\n", "  \n"))
    else:
        st = it.get("voice_status")
        if st == "missing":
            parts.append("（未找到本地音频）")
        elif st == "failed":
            parts.append("（转写失败）")
        elif st == "empty":
            parts.append("（无有效人声）")
    if include_audio and it.get("audio_file"):
        parts.append(f"[▶ 原声]({it['audio_file']})")
    return " ".join(parts)


def build_report_lines(doc: dict, gaps) -> list[str]:
    """构建匿名完整性报告文本行：不含正文、会话名或真实昵称。"""
    delta = doc["wechat_total"] - doc["message_count"]
    alias = build_aliases(doc)
    truncated = int(doc.get("truncated_windows") or 0)
    stopped_early = bool(doc.get("stopped_early"))
    chat_kind = "群聊" if doc["is_group"] else "单聊"
    lines = [
        f"# 完整性检查（{chat_kind}）", "",
        f"- 数据集条数：**{doc['message_count']}**",
        f"- 微信统计总数：{doc['wechat_total']}",
    ]
    if doc.get("partial"):
        lines.append("- 本次为**区间导出**，上面的总数仅供参照，不做全量对账")
    elif delta == 0:
        lines.append("- 差额：0（一致）")
    elif delta < 0:
        lines.append(f"- 差额：{delta}（数据集多于微信统计，可能存在窗口边界重复或统计口径差异）")
    else:
        lines.append(f"- 差额：{delta}（数据集少于微信统计，请排查下方告警与未解析行）")
    if truncated:
        lines.append(f"- **告警：有 {truncated} 个窗口达到条数上限，可能已截断，请调大 `-Limit` 重跑**")
    if stopped_early:
        lines.append("- **告警：因连续空窗口过多提前停止，若存在更早断联请用 `-Start` 指定起始日期补抓**")
    lines += [
        f"- 覆盖区间：{doc['range']['start']} → {doc['range']['end']}",
        f"- 来源：{doc['source']}",
        f"- 未解析原始行：{doc['unparsed']}",
        f"- 媒体路径解析失败：{doc['media_failures']}",
    ]
    va = doc.get("voice_asr")
    if isinstance(va, dict) and va.get("total", 0) > 0:
        reason = va.get("skipped_reason")
        lines += ["", "## 语音离线转写", ""]
        if reason == "missing_deps":
            lines += [
                f"- 语音条数：{va.get('total', 0)}",
                "- 状态：未运行（缺少可选依赖，运行 `setup.cmd` 或 `pip install -U silk-python faster-whisper` 后重跑即可自动补全）",
            ]
        elif reason == "no_voice_flag":
            lines += [
                f"- 语音条数：{va.get('total', 0)}",
                "- 状态：已按 `-NoVoice` 跳过",
            ]
        elif reason == "background_running":
            lines += [
                f"- 语音条数：{va.get('total', 0)}",
                f"- 状态：后台转写进行中（待转写 {va.get('todo', '?')} 条，缓存命中 {va.get('cached', 0)} 条，完成后自动合并更新；进度见 `voice_status.json`）",
            ]
        elif reason == "voice_error":
            lines += [
                f"- 语音条数：{va.get('total', 0)}",
                f"- 状态：转写出错已保留全部文本（{va.get('error', '未知错误')}）",
            ]
        else:
            lines += [
                f"- 语音条数：{va.get('total', 0)}",
                f"- 音频命中：{va.get('matched', 0)}（缺失 {va.get('missing', 0)}）",
                f"- 转写成功：{va.get('transcribed', 0)}（其中缓存复用 {va.get('cached', 0)}）/ 空 {va.get('empty', 0)} / 失败 {va.get('failed', 0)}",
                f"- 原声导出：{va.get('exported_audio', 0)}",
                f"- 时长偏差 >1.5s：{va.get('dur_mismatch', 0)}",
                f"- 模型 / 设备：{va.get('model') or '-'} / {va.get('device') or '-'} ({va.get('compute_type') or '-'})"
                + (" [batched]" if va.get("batched") else ""),
            ]
    lines += [
        "", "## 类型分布", "", "| 类型 | 条数 |", "| --- | ---: |",
    ]
    lines += [f"| {k} | {v} |" for k, v in doc["types"].items()]
    lines += [
        "", "## 发送方分布（已匿名）", "",
        "> 真实昵称仅保存在未脱敏 JSON 中，本报告可直接用于排查对账。", "",
        "| 发送方 | 条数 |", "| --- | ---: |",
    ]
    agg_senders: collections.Counter[str] = collections.Counter()
    for sender, count in doc["senders"].items():
        agg_senders[alias.get(sender, "对方")] += count
    lines += [f"| {k} | {v} |" for k, v in agg_senders.most_common()]
    months = collections.Counter(x["date"][:7] for x in doc["messages"])
    lines += ["", "## 每月消息量", "", "| 月份 | 条数 |", "| --- | ---: |"]
    lines += [f"| {k} | {months[k]} |" for k in sorted(months)]
    lines += ["", f"## 抓取窗口（{len(doc['windows'])} 个）", "",
              "| 窗口 | 条数 | 备注 |", "| --- | ---: | --- |"]
    lines += [
        f"| {w['window']} | {w['count']} | {'可能截断' if w.get('truncated') else ''} |"
        for w in doc["windows"]
    ]
    lines += ["", "## 超过 7 天的断档", ""]
    lines += [f"- {a} → {b}（{d} 天）" for a, b, d in gaps[:40]] or ["- 无"]
    lines += [
        "", "## 局限", "",
        "- 时间精度为分钟（微信库原始粒度），同分钟内顺序按抓取顺序。",
        "- 非文字消息只留类型与元数据；图片/视频本体仍在微信目录，未复制未解密。",
        "- 默认在已安装 `silk-python` + `faster-whisper` 时自动离线转写语音（可 `-NoVoice` 跳过）；加 `-ExportAudio` 可导出小体积原声（Ogg/Opus）。",
        "- 微信升级/重新登录会换密钥：先打开微信，再 wechat-cli init --force。",
        "",
    ]
    return lines


def render_md(doc: dict, path: Path, gaps=None, single_doc: bool = False) -> None:
    out = [f"# {doc['chat']} 聊天记录", "",
           f"- 条数：{doc['message_count']}",
           f"- 区间：{doc['range']['start']} → {doc['range']['end']}",
           f"- 导出：{doc['generated_at']}", ""]
    cur = None
    for it in doc["messages"]:
        if it["date"] != cur:
            cur = it["date"]
            out += ["", f"## {cur}", ""]
        who = "我" if it["role"] == "me" else it["sender"]
        kind = it["type"]
        if kind == "text":
            body = it["content"].replace("\n", "  \n")
        elif kind == "voice":
            body = _voice_md_body(it, include_audio=True)
        elif kind == "recall":
            body = "[撤回了一条消息]"
        elif kind == "system":
            body = "[系统消息]"
        else:
            body = f"[{kind}]"
        out.append(f"**{it['time'][:5]} {who}**：{body}")
    if single_doc and gaps is not None:
        out += ["", "---", ""] + build_report_lines(doc, gaps)
    atomic_write_text(path, "\n".join(out) + "\n")


def render_html(doc: dict, path: Path) -> None:
    """生成零外部依赖的离线 HTML 聊天档案（全文 html.escape 防 XSS，支持搜索/筛选/原声播放）。"""
    esc = html_lib.escape
    title = esc(f"{doc['chat']} 聊天记录")
    rows = []
    cur_date = None
    for it in doc["messages"]:
        d = it["date"]
        if d != cur_date:
            cur_date = d
            rows.append(f'<div class="day" data-day="{esc(d)}">{esc(d)}</div>')
        role = it["role"]
        who = "我" if role == "me" else it["sender"]
        kind = it["type"]
        cls = "msg me" if role == "me" else ("msg sys" if role == "system" else "msg other")
        if kind == "text":
            body_html = f'<div class="body">{esc(it["content"]).replace(chr(10), "<br>")}</div>'
        elif kind == "voice":
            dur = it.get("dur_s")
            label = f"语音 {dur if dur is not None else '?'}s"
            tr = (it.get("transcript") or "").strip()
            if tr:
                txt_html = f'<div class="tr">{esc(tr).replace(chr(10), "<br>")}</div>'
            else:
                st = it.get("voice_status") or ""
                note = {"missing": "未找到本地音频", "failed": "转写失败", "empty": "无有效人声"}.get(st, "")
                txt_html = f'<div class="tr muted">{esc(note)}</div>' if note else ""
            audio_html = ""
            af = it.get("audio_file")
            if af:
                mime = "audio/ogg" if af.endswith(".ogg") else "audio/wav"
                audio_html = f'<audio controls preload="none"><source src="{esc(af)}" type="{mime}"></audio>'
            body_html = f'<div class="body"><span class="badge">{esc(label)}</span>{txt_html}{audio_html}</div>'
        elif kind == "recall":
            body_html = '<div class="body muted">[撤回了一条消息]</div>'
        elif kind == "system":
            body_html = '<div class="body muted">[系统消息]</div>'
        else:
            body_html = f'<div class="body muted">[{esc(kind)}]</div>'
        rows.append(
            f'<div class="{cls}" data-type="{esc(kind)}" data-date="{esc(d)}">'
            f'<div class="meta"><span class="who">{esc(who)}</span>'
            f'<span class="tm">{esc(it["time"][:5])}</span></div>{body_html}</div>'
        )
    types_opts = "".join(
        f'<option value="{esc(k)}">{esc(k)} ({v})</option>'
        for k, v in doc.get("types", {}).items()
    )
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
:root{{--bg:#f4f5f7;--card:#fff;--me:#d8f0ff;--other:#fff;--text:#1f2329;--muted:#6b7280;--border:#e5e7eb;--accent:#0b6bcb}}
@media(prefers-color-scheme:dark){{:root{{--bg:#111418;--card:#1b2028;--me:#163854;--other:#1f2630;--text:#e6edf3;--muted:#9aa4b2;--border:#2d3748;--accent:#58a6ff}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}}
header{{position:sticky;top:0;z-index:10;background:var(--card);border-bottom:1px solid var(--border);padding:12px 16px;display:flex;flex-wrap:wrap;gap:10px;align-items:center}}
header h1{{margin:0;font-size:16px;margin-right:auto}}
input,select{{padding:6px 10px;border:1px solid var(--border);border-radius:8px;background:var(--bg);color:var(--text);font-size:14px}}
input{{min-width:220px}}main{{max-width:860px;margin:0 auto;padding:16px}}
.count{{font-size:12px;color:var(--muted)}}
.day{{text-align:center;color:var(--muted);font-size:12px;margin:20px 0 10px}}
.msg{{max-width:80%;margin:8px 0;padding:10px 12px;border-radius:12px;background:var(--other);border:1px solid var(--border);word-break:break-word}}
.msg.me{{margin-left:auto;background:var(--me);border-color:transparent}}
.msg.sys{{margin:8px auto;max-width:90%;text-align:center;background:transparent;border:none;color:var(--muted);font-size:12px}}
.meta{{display:flex;gap:8px;align-items:baseline;font-size:12px;color:var(--muted);margin-bottom:4px}}
.who{{font-weight:600;color:var(--text)}}.body{{line-height:1.5;font-size:14px}}
.badge{{display:inline-block;padding:1px 7px;border-radius:999px;font-size:12px;background:var(--accent);color:#fff;margin-bottom:4px}}
.tr{{margin-top:4px}}.muted{{color:var(--muted)}}
audio{{display:block;width:100%;max-width:340px;height:32px;margin-top:6px}}
.hidden{{display:none!important}}
</style>
</head>
<body>
<header>
<h1>{title}（{doc['message_count']} 条）</h1>
<input id="q" type="search" placeholder="搜索文字 / 语音转写...">
<select id="tp"><option value="">全部类型</option>{types_opts}</select>
<span id="cnt" class="count"></span>
</header>
<main id="list">{''.join(rows)}</main>
<script>
const q=document.getElementById('q'),tp=document.getElementById('tp'),cnt=document.getElementById('cnt');
const items=[...document.querySelectorAll('.msg')].map(el=>({{el,type:el.dataset.type,date:el.dataset.date,hay:el.textContent.toLowerCase()}}));
const days=[...document.querySelectorAll('.day')];
let timer=null;
function apply(){{
  const kw=q.value.trim().toLowerCase(),t=tp.value;let shown=0;const daySet=new Set();
  for(const it of items){{
    const ok=(!t||it.type===t)&&(!kw||it.hay.includes(kw));
    it.el.classList.toggle('hidden',!ok);
    if(ok){{shown++;daySet.add(it.date);}}
  }}
  for(const d of days)d.classList.toggle('hidden',!daySet.has(d.dataset.day));
  cnt.textContent=`显示 ${{shown}} / ${{items.length}}`;
}}
q.addEventListener('input',()=>{{clearTimeout(timer);timer=setTimeout(apply,180);}});
tp.addEventListener('change',apply);apply();
</script>
</body>
</html>
"""
    atomic_write_text(path, page)


def build_aliases(doc: dict) -> dict[str, str]:
    """把发送方映射为匿名标签（我 / 对方 / 成员A… / 系统）。"""
    is_group = doc["is_group"]
    senders = [s for s in doc["senders"] if s != "me" and s not in SYSTEM_SENDERS]
    alias: dict[str, str] = {"me": "我"}
    for s in SYSTEM_SENDERS:
        alias[s] = "系统"
    for i, s in enumerate(senders):
        alias[s] = f"成员{LABELS[i] if i < len(LABELS) else 'M' + str(i)}" if is_group else "对方"
    return alias


def render_report(doc: dict, gaps, path: Path) -> None:
    """完整性报告：仅含计数与匿名发送方标签，不含正文、会话名或真实昵称。"""
    atomic_write_text(path, "\n".join(build_report_lines(doc, gaps)) + "\n")


# ---------------------------------------------------------------- 脱敏

RE_ID = re.compile(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)")
RE_ID_15 = re.compile(r"(?<!\d)(\d{6})\d{6}(\d{3})(?!\d)")
RE_CARD = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")
RE_PHONE = re.compile(r"(?<!\d)(1[3-9]\d)[\s-]?(\d{4})[\s-]?(\d{4})(?!\d)")
RE_EMAIL = re.compile(r"([A-Za-z0-9_.+-]{1,3})[A-Za-z0-9_.+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
RE_URL = re.compile(r"https?://\S+")
RE_MENTION = re.compile(r"(?<![A-Za-z0-9_.+-])@[^\s@]{1,40}")
EMAIL_AT_SENTINEL = "\x00"
MASK = "〔已隐去〕"
LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def redact(doc: dict, shift_days: int, extra_names: list[str] | None = None):
    is_group = doc["is_group"]
    senders = [s for s in doc["senders"] if s != "me" and s not in SYSTEM_SENDERS]
    alias = build_aliases(doc)

    extra = [n.strip() for n in (extra_names or []) if n and n.strip()]
    names = sorted({n for n in [doc["chat"]] + senders + extra if n and len(n) >= 2},
                   key=len, reverse=True)
    counters = collections.Counter()
    shift = dt.timedelta(days=shift_days)

    def mask_email(m: re.Match[str]) -> str:
        # 用占位符暂存邮箱里的 @，避免被随后的 RE_MENTION 改写成 @某人
        return m.group(1) + "***" + EMAIL_AT_SENTINEL + m.group(2)[1:]

    def mask(text: str) -> str:
        text, n = RE_URL.subn("<链接>", text); counters["url"] += n
        text, n = RE_PATH_EXT.subn("<本机路径>", text); counters["path"] += n
        text, n = RE_PATH.subn("<本机路径>", text); counters["path"] += n
        text, n = RE_WXID.subn("<wxid>", text); counters["wxid"] += n
        for nm in names:
            if nm and nm in text:
                counters["name"] += text.count(nm)
                text = text.replace(nm, MASK)
        text, n = RE_ID.subn(r"\1********\2", text); counters["id"] += n
        text, n = RE_CARD.subn(r"\1********\2", text); counters["card"] += n
        text, n = RE_ID_15.subn(r"\1******\2", text); counters["id"] += n
        text, n = RE_PHONE.subn(r"\1****\3", text); counters["phone"] += n
        text, n = RE_EMAIL.subn(mask_email, text); counters["email"] += n
        text, n = RE_MENTION.subn("@某人", text); counters["mention"] += n
        text = text.replace(EMAIL_AT_SENTINEL, "@")
        return text

    out = []
    for it in doc["messages"]:
        ts = dt.datetime.strptime(it["ts"], "%Y-%m-%d %H:%M:%S") + shift
        default_who = "系统" if it["role"] == "system" else "对方"
        o = {"i": it["i"], "ts": ts.strftime("%Y-%m-%d %H:%M:%S"),
             "who": alias.get(it["sender"], default_who), "type": it["type"],
             "content": mask(it["content"]) if it["type"] == "text" else ""}
        if it.get("dur_s") is not None:
            o["dur_s"] = it["dur_s"]
        if it["type"] == "voice":
            if it.get("voice_status"):
                o["voice_status"] = it["voice_status"]
            if it.get("transcript"):
                o["transcript"] = mask(it["transcript"])
        out.append(o)

    share = {
        "schema": "wxchat-share/1",
        "note": "已脱敏：姓名/wxid/本机路径/号码打码，raw 原始行与媒体路径字段已丢弃。"
                "规则脱敏不等于匿名化，分享前请自行复核。",
        "is_group": is_group,
        "shift_days": shift_days,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "message_count": len(out),
        "types": dict(collections.Counter(m["type"] for m in out)),
        "messages": out,
    }
    return share, counters


def render_share_md(share: dict, path: Path) -> None:
    lines = [f"# 聊天记录（已脱敏，{len(share['messages'])} 条）", ""]
    cur = None
    for m in share["messages"]:
        d = m["ts"][:10]
        if d != cur:
            cur = d
            lines += ["", f"## {d}", ""]
        kind = m["type"]
        if kind == "text":
            body = m["content"].replace("\n", "  \n")
        elif kind == "voice":
            # share_* 刻意不传 include_audio，不引用本机音频路径
            body = _voice_md_body(m, include_audio=False)
        elif kind == "recall":
            body = "[撤回了一条消息]"
        elif kind == "system":
            body = "[系统消息]"
        else:
            body = f"[{kind}]"
        lines.append(f"**{m['ts'][11:16]} {m['who']}**：{body}")
    atomic_write_text(path, "\n".join(lines) + "\n")


def write_outputs(doc: dict, gaps, out_dir: Path, stem: str, opts: dict) -> dict:
    """统一原子写出全部产出（供前台与后台语音作业共用）。"""
    jf = out_dir / f"{stem}_聊天记录.json"
    atomic_write_text(jf, json.dumps(doc, ensure_ascii=False, indent=1))
    mf = out_dir / f"{stem}_聊天记录.md"
    single_doc = bool(opts.get("single_doc"))
    render_md(doc, mf, gaps=gaps, single_doc=single_doc)
    rf = None
    if not single_doc:
        rf = out_dir / "integrity.md"
        render_report(doc, gaps, rf)
    hf = None
    if opts.get("html"):
        hf = out_dir / f"{stem}_聊天记录.html"
        render_html(doc, hf)
    sm = None
    sj = None
    counters = None
    if opts.get("redact"):
        extra_names = opts.get("extra_names") or []
        share, counters = redact(doc, int(opts.get("shift") or 0), extra_names)
        sj = out_dir / "share_聊天记录.json"
        atomic_write_text(sj, json.dumps(share, ensure_ascii=False, indent=1))
        sm = out_dir / "share_聊天记录.md"
        render_share_md(share, sm)
    return {
        "json": jf,
        "md": mf,
        "report": rf,
        "html": hf,
        "share_json": sj,
        "share_md": sm,
        "redact_counters": counters,
    }


def temp_db_cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "wechat_cli_cache"


def clean_temp_db_cache() -> tuple[int, int]:
    """清理 wechat-cli 在 %TEMP%\\wechat_cli_cache 留下的明文解密临时数据库。"""
    cdir = temp_db_cache_dir()
    if not cdir.exists():
        return 0, 0
    files = 0
    freed = 0
    for p in list(cdir.iterdir()):
        if p.is_file():
            try:
                freed += p.stat().st_size
                p.unlink()
                files += 1
            except OSError:
                pass
    return files, freed


def is_pid_alive(pid: int) -> bool:
    """跨平台判断进程 PID 是否仍在运行（用于后台语音作业并发锁）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            p = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                capture_output=True,
            )
            out = (p.stdout or b"").decode("mbcs", "replace")
            return f'"{pid}"' in out
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def active_voice_job_pid(out_dir: Path) -> int | None:
    """若同目录已有存活的后台语音作业，返回其 PID，避免并发写坏文档与状态。"""
    status_path = out_dir / "voice_status.json"
    if not status_path.exists():
        return None
    try:
        st = json.loads(status_path.read_text(encoding="utf-8"))
        if st.get("state") == "running":
            pid = int(st.get("pid") or 0)
            if pid and pid != os.getpid() and is_pid_alive(pid):
                return pid
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return None


def launch_voice_job(out_dir: Path, jf: Path, stem: str, render_opts: dict,
                     model_name: str, device_pref: str, lang: str,
                     use_cache: bool, export_audio: bool,
                     todo_total: int = 0) -> tuple[int, Path, Path]:
    """以 detached 后台进程启动语音转写，防止大会话在 Agent 或终端中超时中断。"""
    existing_pid = active_voice_job_pid(out_dir)
    if existing_pid is not None:
        raise CliError(
            f"该输出目录已有正在运行的后台语音任务（PID={existing_pid}），"
            f"请等待完成或查看 {out_dir / 'voice_status.json'}"
        )
    status_path = out_dir / "voice_status.json"
    meta_path = out_dir / "voice_job_meta.json"
    log_path = out_dir / "voice_job.log"
    meta = {
        "out_dir": str(out_dir),
        "json_path": str(jf),
        "status_path": str(status_path),
        "stem": stem,
        "model": model_name,
        "device": device_pref,
        "lang": lang,
        "use_cache": use_cache,
        "export_audio": export_audio,
        "render_opts": render_opts,
    }
    atomic_write_text(meta_path, json.dumps(meta, ensure_ascii=False, indent=1))
    voice_script = Path(__file__).resolve().parent / "voice_asr.py"
    cmd = [sys.executable, str(voice_script), "--job", str(meta_path)]
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "env": env,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        kwargs["start_new_session"] = True

    with open(log_path, "ab") as log_f:
        proc = subprocess.Popen(cmd, stdout=log_f, stderr=log_f, **kwargs)
    # 立刻以子进程 PID 写入初始 running 状态，堵住子进程启动前的并发守卫空窗
    try:
        already_child = False
        if status_path.exists():
            try:
                cur = json.loads(status_path.read_text(encoding="utf-8"))
                already_child = int(cur.get("pid") or 0) == proc.pid
            except (OSError, ValueError, json.JSONDecodeError):
                already_child = False
        if not already_child:
            script_dir = str(Path(__file__).resolve().parent)
            if script_dir not in sys.path:
                sys.path.insert(0, script_dir)
            import voice_asr
            voice_asr.write_status_file(
                status_path,
                "running",
                {"total": todo_total},
                0,
                todo_total,
                dt.datetime.now(),
                pid=proc.pid,
            )
    except Exception:
        pass
    return proc.pid, status_path, log_path


# ---------------------------------------------------------------- 系统

def current_user() -> str:
    try:
        p = subprocess.run(["whoami"], capture_output=True)
        u = (p.stdout or b"").decode("mbcs", "replace").strip()
        if u:
            return u
    except OSError:
        pass
    return f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"


def protect_dir(path: Path) -> bool:
    if os.name != "nt":
        return False
    me = current_user()
    if not me or me == "\\":
        return False
    for args in (["icacls", str(path), "/inheritance:r"],
                 ["icacls", str(path), "/grant:r", f"{me}:(OI)(CI)F",
                  "SYSTEM:(OI)(CI)F"]):
        r = subprocess.run(args, capture_output=True)
        if r.returncode != 0:
            return False
    p = subprocess.run(["icacls", str(path)], capture_output=True)
    if p.returncode != 0:
        return False
    out = (p.stdout or b"").decode("mbcs", "replace")
    return me.lower() in out.lower() and "(I)" not in out


def safe_name(s: str) -> str:
    bad = set('\\/:*?"<>|') | {" "}
    out = "".join("_" if c in bad else c for c in s)
    return out[:40] or "chat"


def make_default_out_dir(name: str, now: dt.datetime | None = None) -> Path:
    """生成秒级时间戳默认输出目录，避免同一分钟重导覆盖并发生并发竞态。"""
    base = Path.home() / "wx-export"
    stamp = (now or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    stem = safe_name(name)
    n = 0
    while True:
        suffix = f"_{n}" if n else ""
        cand = base / f"{stem}_{stamp}{suffix}"
        try:
            cand.mkdir(parents=True, exist_ok=False)
            return cand
        except FileExistsError:
            n += 1


def key_path() -> Path:
    return Path.home() / ".wechat-cli" / "all_keys.json"


def weixin_running() -> bool:
    if os.name != "nt":
        return False
    p = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Weixin.exe"],
                       capture_output=True, text=True, errors="replace")
    return "Weixin.exe" in (p.stdout or "")


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(
        prog="wxexport",
        description="导出微信聊天记录（本地直读、离线）。只导出，不分析。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="例： wx-export.cmd -Chat 张三\n     wx-export.cmd -Chat 张三 -Start 2026-01-01 -End 2026-06-30 -Media -Redact")
    ap.add_argument("-Chat", dest="chat", help="会话名（或用 -List 查看）")
    ap.add_argument("-Start", dest="start", help="起始日期 YYYY-MM-DD")
    ap.add_argument("-End", dest="end", help="结束日期 YYYY-MM-DD（含）")
    ap.add_argument("-Out", dest="out", help="输出目录")
    ap.add_argument("-ChunkDays", dest="chunk", type=int, default=30)
    ap.add_argument("-Limit", dest="limit", type=int, default=8000,
                    help="单个时间窗上限，命中即二分（默认 8000）")
    ap.add_argument("-Media", dest="media", action="store_true", help="解析媒体本地路径")
    ap.add_argument("-Voice", dest="voice", action="store_true",
                    help="（现已默认开启）强制启用本地离线语音转写")
    ap.add_argument("-NoVoice", dest="no_voice", action="store_true",
                    help="跳过语音离线转写（仅导出文本与元数据，极速模式）")
    ap.add_argument("-NoVoiceCache", dest="no_voice_cache", action="store_true",
                    help="忽略本地语音转写缓存，强制重新转写")
    ap.add_argument("-ClearVoiceCache", dest="clear_voice_cache", action="store_true",
                    help="清理本地语音转写缓存（配合 -Chat 仅清该会话）")
    ap.add_argument("-VoiceModel", dest="voice_model", default="small",
                    help="语音模型名或本地目录（默认 small；有 GPU 可选 large-v3-turbo，老电脑可选 base）")
    ap.add_argument("-VoiceDevice", dest="voice_device", choices=("auto", "cpu", "cuda"),
                    default="auto", help="语音推理设备（默认 auto，CUDA 不可用自动回退 CPU）")
    ap.add_argument("-VoiceLang", dest="voice_lang", default="zh",
                    help="语音语言代码（默认 zh，传 auto 自动识别）")
    ap.add_argument("-VoiceBgThreshold", dest="voice_bg_threshold", type=int, default=100,
                    help="待转写语音数超过该阈值时自动转后台运行（默认 100）")
    ap.add_argument("-VoiceForeground", dest="voice_fg", action="store_true",
                    help="强制前台同步等待全部语音转写完成")
    ap.add_argument("-VoiceBackground", dest="voice_bg", action="store_true",
                    help="强制把语音转写转入后台运行")
    ap.add_argument("-ExportAudio", dest="export_audio", action="store_true",
                    help="同时导出可播放的原声音频至 audio/（优先小体积 Ogg/Opus，回退 WAV）")
    ap.add_argument("-Html", dest="html", action="store_true",
                    help="额外生成零依赖离线 HTML 档案（支持搜索、筛选与原声播放）")
    ap.add_argument("-SingleDoc", dest="single_doc", action="store_true",
                    help="将完整性报告并入聊天记录 Markdown 文末，不再单独生成 integrity.md")
    ap.add_argument("-CleanTempDb", dest="clean_temp_db", action="store_true",
                    help="清理 wechat-cli 在系统临时目录留下的明文解密数据库缓存")
    ap.add_argument("-Redact", dest="redact", action="store_true", help="另存可分享的脱敏副本")
    ap.add_argument("-ShiftDays", dest="shift", type=int, default=0,
                    help="脱敏时整体平移日期，隐藏真实日期")
    ap.add_argument("-MaskNames", dest="mask_names", default="",
                    help="脱敏时额外打码的姓名/词（逗号分隔，如本人真名）")
    ap.add_argument("-List", dest="list", action="store_true", help="列出会话（默认前 100 个）")
    ap.add_argument("-All", dest="show_all", action="store_true", help="与 -List 配合显示全部会话")
    ap.add_argument("-Check", dest="check", action="store_true", help="环境自检")
    ap.add_argument("-Harden", dest="harden", action="store_true", help="收紧密钥目录权限")
    ap.add_argument("-PurgeKeys", dest="purge", action="store_true", help="删除密钥缓存")
    ap.add_argument("-KeepRaw", dest="keep_raw", action="store_true",
                    help="保留原始消息行列表 raw.json（默认不落盘，减少副本）")
    a = ap.parse_args()

    say("")
    say("微信聊天记录导出 · 本地直读 · 离线")

    if a.chunk <= 0:
        say("-ChunkDays 必须为正整数", "warn")
        return 2
    if a.limit <= 0:
        say("-Limit 必须为正整数", "warn")
        return 2

    start = None
    end = None
    try:
        if a.start:
            start = dt.date.fromisoformat(a.start)
        if a.end:
            end = dt.date.fromisoformat(a.end)
    except ValueError:
        say("日期格式应为 YYYY-MM-DD（检查 -Start / -End）", "warn")
        return 2
    if start and end and start > end:
        say(f"-Start ({start}) 不能晚于 -End ({end})", "warn")
        return 2

    if a.clean_temp_db and not a.chat:
        cnt, freed = clean_temp_db_cache()
        say(f"已清理 wechat-cli 临时解密库：{cnt} 个文件（释放 {freed / (1024 * 1024):.1f} MB）", "ok")

    if a.clear_voice_cache and not a.chat:
        script_dir = str(Path(__file__).resolve().parent)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        import voice_asr
        cnt = voice_asr.clear_voice_cache()
        say(f"已清理 {cnt} 个语音转写缓存文件", "ok")

    def _do_purge_keys() -> None:
        kp = key_path()
        if kp.exists():
            kp.unlink()
            say(f"已删除密钥缓存 {mask_path(str(kp))}", "ok")
        else:
            say("密钥缓存不存在", "step")

    if a.harden:
        kd = Path.home() / ".wechat-cli"
        if kd.exists():
            ok = protect_dir(kd)
            say("已收紧 ~/.wechat-cli 权限（仅当前用户 + SYSTEM）" if ok
                else "权限收紧失败，可手动 icacls 处理", "ok" if ok else "warn")
        else:
            say("未发现 ~/.wechat-cli", "step")

    # 维护性开关单独使用时不要求 -Chat，也不依赖 wechat-cli 可用，直接返回 0
    did_maint = bool(a.clean_temp_db or a.clear_voice_cache or a.purge or a.harden)
    if did_maint and not (a.chat or a.check or a.list):
        if a.purge:
            _do_purge_keys()
        return 0

    base = find_cli()
    try:
        ver = cli(["--version"], base).strip().splitlines()[0]
    except CliError as e:
        say(str(e), "warn")
        return 1
    say(ver, "step")
    if TESTED_CLI_VERSION not in ver:
        say(f"提示：当前版本与已验证版本 {TESTED_CLI_VERSION} 不同，若解析异常请核对完整性报告", "warn")

    if a.check:
        fatal = False
        cfg = Path.home() / ".wechat-cli" / "config.json"
        if cfg.exists():
            try:
                db = json.loads(cfg.read_text(encoding="utf-8-sig")).get("db_dir", "")
                say(f"db_dir: {mask_path(db)}", "step")
                db_ok = bool(db) and Path(db).exists()
                say(f"db_dir 存在: {db_ok}", "step")
                if not db_ok:
                    fatal = True
            except (OSError, json.JSONDecodeError, AttributeError):
                say("~/.wechat-cli/config.json 无法解析（可尝试 wechat-cli init --force）", "warn")
                fatal = True
        else:
            say("缺少 ~/.wechat-cli/config.json（先 wechat-cli init）", "warn")
            fatal = True
        if key_path().exists():
            age = (dt.datetime.now() - dt.datetime.fromtimestamp(key_path().stat().st_mtime)).days
            say(f"密钥缓存: 存在，{age} 天前更新", "step")
            if age > 7:
                say("密钥较旧；导出失败就先打开微信再 init --force", "warn")
        else:
            say("缺少密钥缓存（首次需微信已登录并运行，执行 wechat-cli init）", "warn")
            fatal = True
        say(f"微信进程: {'运行中' if weixin_running() else '未运行（缓存有效仍可离线导出）'}", "step")
        try:
            script_dir = str(Path(__file__).resolve().parent)
            if script_dir not in sys.path:
                sys.path.insert(0, script_dir)
            import voice_asr
            ve = voice_asr.probe_voice_env()
            if ve["ready"]:
                opus_note = "Ogg/Opus" if ve.get("opus_encoder") else "WAV"
                say(
                    f"语音转写: 就绪（{ve['decoder']} + faster-whisper，原声={opus_note}，CUDA 设备={ve['cuda_devices']}，media 密钥={ve['media_keys']}）",
                    "ok",
                )
            else:
                say(
                    f"语音转写: 缺少可选依赖（decoder={ve['decoder'] or '无'}，faster_whisper={ve['faster_whisper']}）；"
                    "运行 setup.cmd 或 pip install -U silk-python faster-whisper 启用",
                    "warn",
                )
        except Exception as e:
            say(f"语音转写自检异常：{type(e).__name__}: {e}", "warn")
        cdir = temp_db_cache_dir()
        if cdir.exists():
            t_bytes = sum(p.stat().st_size for p in cdir.iterdir() if p.is_file())
            if t_bytes > 0:
                say(f"临时解密库缓存: {t_bytes / (1024 * 1024):.1f} MB（可加 -CleanTempDb 清理）", "step")
        try:
            ss = sessions(base)
            say(f"会话数: {len(ss)}", "step")
        except CliError as e:
            say(str(e), "warn")
            fatal = True
        if a.purge:
            _do_purge_keys()
        return 1 if fatal else 0

    if a.list:
        ss = sessions(base)
        say(f"共 {len(ss)} 个会话", "ok")
        shown = ss if a.show_all else ss[:100]
        for s in shown:
            tag = "[群]" if s.get("is_group") else "[人]"
            t = s.get("time") or s.get("timestamp") or ""
            say(f"{tag} {s.get('chat', ''):<22} 末条 {t}", "step")
        if not a.show_all and len(ss) > 100:
            say(f"仅显示前 100 个，共 {len(ss)} 个；加 -All 显示全部", "step")
        if a.purge:
            _do_purge_keys()
        return 0

    if not a.chat:
        say("请用 -Chat 指定会话名（-List 可查）", "warn")
        return 2

    # 解析会话名
    say(f"解析会话：{a.chat}", "step")
    ss = sessions(base)
    hit = next((s for s in ss if s.get("chat") == a.chat or s.get("username") == a.chat), None)
    if hit is None:
        fuzzy = [s for s in ss if a.chat in (s.get("chat") or "") or a.chat in (s.get("username") or "")]
        if len(fuzzy) == 1:
            hit = fuzzy[0]
        elif len(fuzzy) > 1:
            say("匹配到多个会话，请写全名：", "warn")
            for s in fuzzy[:20]:
                say(f"  {'[群]' if s.get('is_group') else '[人]'} {s.get('chat')}", "step")
            return 2
    if hit is None:
        raise CliError(f"找不到会话：{a.chat}（用 -List 查看）")

    name = hit["chat"]
    is_group = bool(hit.get("is_group"))
    if a.clear_voice_cache:
        script_dir = str(Path(__file__).resolve().parent)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        import voice_asr
        cnt = voice_asr.clear_voice_cache(str(hit.get("username") or ""))
        say(f"已清理该会话的语音转写缓存（{cnt} 个文件）", "ok")
    info = stats(name, base)
    total = int(info.get("total") or 0)
    say(f"会话：{name}{'（群）' if is_group else ''}   微信统计 {total:,} 条", "ok")

    # 输出目录（默认秒级时间戳 + 碰撞后缀；显式 -Out 保持原路径以支持重导/续传）
    if a.out:
        out_dir = Path(a.out)
        out_dir.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = make_default_out_dir(name)
    say("输出目录权限已收紧（仅当前用户 + SYSTEM）" if protect_dir(out_dir)
        else "权限收紧失败，请手动 icacls 检查且别把目录放同步盘", "step")

    t0 = dt.datetime.now()
    raws, windows, failures, meta = fetch_all(
        name, total, start, end, a.chunk, a.limit, a.media, base
    )
    say(f"抓取完成：{len(raws):,} 条 / 统计 {total:,} 条，窗口 {len(windows)} 个，媒体失败 {failures}")

    doc = build(raws, is_group, name, str(hit.get("username") or ""), failures, windows, total)
    doc["partial"] = bool(start or end)
    doc["truncated_windows"] = meta["truncated_windows"]
    doc["stopped_early"] = meta["stopped_early"]

    gaps = compute_gaps(doc)
    stem = safe_name(name)
    extra_names = [x.strip() for x in re.split(r"[,，]", a.mask_names) if x.strip()]
    render_opts = {
        "single_doc": bool(a.single_doc),
        "html": bool(a.html),
        "redact": bool(a.redact),
        "shift": int(a.shift),
        "extra_names": extra_names,
    }

    # 先原子落盘文本、报告与可选 HTML/脱敏版：确保后续即使语音转写异常也不会丢失任何文本
    voice_count = doc["types"].get("voice", 0)
    if a.no_voice and a.voice:
        say("同时传入 -NoVoice 与 -Voice：以 -Voice（强制开启语音转写）为准", "warn")
    want_voice = (not a.no_voice) or a.voice
    if a.export_audio and not want_voice:
        say("同时传入 -ExportAudio 与 -NoVoice：已跳过语音，本次不会导出原声音频", "warn")
    if voice_count > 0 and not want_voice:
        doc["voice_asr"] = {"total": voice_count, "skipped_reason": "no_voice_flag"}

    paths = write_outputs(doc, gaps, out_dir, stem, render_opts)
    jf = paths["json"]
    mf = paths["md"]
    rf = paths["report"]

    if a.keep_raw:
        atomic_write_text(out_dir / "raw.json", json.dumps(raws, ensure_ascii=False))

    bg_launched = None
    if voice_count > 0:
        if not want_voice:
            say(f"发现 {voice_count:,} 条语音，已按 -NoVoice 跳过转写", "step")
        else:
            script_dir = str(Path(__file__).resolve().parent)
            if script_dir not in sys.path:
                sys.path.insert(0, script_dir)
            import voice_asr
            try:
                est = voice_asr.estimate_uncached_voices(
                    doc,
                    model_name=a.voice_model,
                    lang=a.voice_lang,
                    use_cache=not a.no_voice_cache,
                )
                todo_cnt = est["todo"]
                go_bg = (
                    a.voice_bg
                    or (not a.voice_fg and todo_cnt > max(a.voice_bg_threshold, 0))
                )
                if go_bg and todo_cnt > 0:
                    existing_pid = active_voice_job_pid(out_dir)
                    if existing_pid is not None:
                        say(
                            f"该输出目录已有存活的后台语音任务（PID={existing_pid}），跳过重复启动",
                            "warn",
                        )
                        bg_launched = (existing_pid, out_dir / "voice_status.json", out_dir / "voice_job.log", todo_cnt, None)
                    else:
                        doc["voice_asr"] = {
                            "total": voice_count,
                            "todo": todo_cnt,
                            "cached": est["cached"],
                            "skipped_reason": "background_running",
                        }
                        paths = write_outputs(doc, gaps, out_dir, stem, render_opts)
                        pid, sp, lp = launch_voice_job(
                            out_dir, jf, stem, render_opts,
                            a.voice_model, a.voice_device, a.voice_lang,
                            not a.no_voice_cache, bool(a.export_audio),
                            todo_total=todo_cnt,
                        )
                        est_min = round((est["todo_dur_s"] / 6.7) / 60, 1) if est["todo_dur_s"] else None
                        bg_launched = (pid, sp, lp, todo_cnt, est_min)
                else:
                    def _on_flush(cur_doc: dict) -> None:
                        write_outputs(cur_doc, gaps, out_dir, stem, render_opts)

                    voice_asr.transcribe_doc_voices(
                        doc,
                        model_name=a.voice_model,
                        device_pref=a.voice_device,
                        lang=a.voice_lang,
                        use_cache=not a.no_voice_cache,
                        out_dir=out_dir,
                        export_audio=bool(a.export_audio),
                        status_path=(out_dir / "voice_status.json"),
                        on_flush=_on_flush,
                        protect_dir_fn=protect_dir,
                        say=say,
                    )
                    paths = write_outputs(doc, gaps, out_dir, stem, render_opts)
            except voice_asr.MissingVoiceDepsError as exc:
                doc["voice_asr"] = {"total": voice_count, "skipped_reason": "missing_deps"}
                paths = write_outputs(doc, gaps, out_dir, stem, render_opts)
                if a.voice:
                    say(f"已先保存全部文本导出至 {out_dir}", "step")
                    raise CliError(str(exc)) from exc
                say(str(exc), "warn")
                say("已保存完整文本记录；运行 setup.cmd 装好依赖后重跑即可自动补全语音文字", "step")
            except voice_asr.VoiceError as exc:
                doc["voice_asr"] = {
                    "total": voice_count,
                    "skipped_reason": "voice_error",
                    "error": str(exc)[:120],
                }
                paths = write_outputs(doc, gaps, out_dir, stem, render_opts)
                say(f"语音转写失败但全部文本已安全保存：{exc}", "warn")
            except Exception as exc:
                doc["voice_asr"] = {
                    "total": voice_count,
                    "skipped_reason": "voice_error",
                    "error": f"{type(exc).__name__}: {str(exc)[:100]}",
                }
                paths = write_outputs(doc, gaps, out_dir, stem, render_opts)
                say(f"语音转写异常但全部文本已安全保存：{type(exc).__name__}: {exc}", "warn")

    if a.clean_temp_db and not bg_launched:
        cnt, freed = clean_temp_db_cache()
        say(f"已清理 wechat-cli 临时解密库：{cnt} 个文件（释放 {freed / (1024 * 1024):.1f} MB）", "ok")
    if a.purge:
        if bg_launched is not None:
            say("已跳过 -PurgeKeys：后台语音任务仍在运行，需要读取 media_*.db 密钥；完成后请单独运行 -PurgeKeys", "warn")
        else:
            _do_purge_keys()

    delta = total - doc["message_count"]
    say("")
    say("== 结果 ==")
    say(f"条数 {doc['message_count']:,} / 微信统计 {total:,}", "ok")
    if doc["partial"]:
        say("区间导出：只对所选区间负责，跳过全量对账", "step")
    elif meta["truncated_windows"]:
        say(f"警告：有 {meta['truncated_windows']} 个窗口达上限可能截断，请调大 -Limit 重跑", "warn")
    elif delta == 0:
        say("对账通过：数据集条数与微信统计一致", "ok")
    elif delta < 0:
        say(f"数据集多出 {-delta:,} 条：可能存在窗口边界重复或统计口径差异（见完整性报告）", "warn")
    else:
        say(f"差 {delta:,} 条：可能是提前停止、会话首条边界、已清理旧消息或未解析行（见完整性报告）", "warn")
    say(f"区间 {doc['range']['start']} → {doc['range']['end']}", "step")
    say(f"数据集 {jf}")
    say(f"可读版 {mf}" + ("（已并入完整性报告）" if a.single_doc else ""))
    if rf is not None:
        say(f"完整性 {rf}")
    if paths.get("html") is not None:
        say(f"离线网页 {paths['html']}")
    if bg_launched is not None:
        pid, sp, lp, todo_cnt, est_min = bg_launched
        eta_txt = f"（CPU 预估约 {est_min} 分钟，GPU 更快）" if est_min else ""
        say(f"语音已转入后台运行：PID={pid}，待转写 {todo_cnt} 条{eta_txt}", "ok")
        say(f"进度文件 {sp}", "step")
        say(f"后台日志 {lp}", "step")
        say("完成后会自动回写合并上述文档；中途中断重跑同命令可断点续传", "step")
    if paths.get("share_md") is not None:
        say("已生成可分享副本（姓名/wxid/路径/ID/号码打码，raw 与音频路径已丢弃）", "ok")
        say(f"打码计数 {dict(paths['redact_counters'])}", "step")
        say(f"分享版 {paths['share_md']}")

    say(f"耗时 {(dt.datetime.now() - t0).total_seconds():.1f} 秒", "step")
    say("提醒：未脱敏 JSON 含真实姓名与原始行，别上传、别贴进对话；要分享用 share_ 那份。", "warn")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (CliError, ValueError, OSError, json.JSONDecodeError) as e:
        say(str(e), "warn")
        sys.exit(1)
