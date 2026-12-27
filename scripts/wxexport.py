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
import json
import os
import re
import shutil
import subprocess
import sys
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
            "--start-time", f"{d0} 00:00", "--end-time", f"{d1} 23:59"]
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
    ("[系统]", "system"),
]
RE_VOICE = re.compile(r'voicelength="(\d+)"')
# 优先匹配带常见扩展名且可含空格的 Windows 路径，再兜底无空格路径
RE_PATH_EXT = re.compile(
    r'[A-Za-z]:\\[^"<>|\r\n]+?\.(?:dat|jpg|jpeg|png|gif|webp|bmp|mp4|mov|mkv|avi|'
    r'amr|silk|mp3|wav|m4a|pdf|docx?|xlsx?|pptx?|zip|rar|7z|txt|csv)(?=$|[\s"<>|])',
    re.I,
)
RE_PATH = re.compile(r'(?:[A-Za-z]:\\[^\s"<>]+)')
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
                    "miniprogram transfer redpacket system recall",
            "content": "仅文字消息有正文",
            "raw": "原始行（含类型前缀/XML），用于核对；分享前务必丢弃",
            "media": "本地媒体绝对路径（需 --media 解析）",
            "dur_s": "语音时长（秒）",
        },
        "messages": items,
    }


def render_md(doc: dict, path: Path) -> None:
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
            body = f"[语音 {it.get('dur_s') or '?'}s]"
        elif kind == "recall":
            body = "[撤回了一条消息]"
        elif kind == "system":
            body = "[系统消息]"
        else:
            body = f"[{kind}]"
        out.append(f"**{it['time'][:5]} {who}**：{body}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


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
        lines.append(f"- 差额：0（一致）")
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
        "- 非文字消息只留类型与元数据；图片/语音/视频本体仍在微信 msg\\ 目录，未复制未解密。",
        "- 不做语音转文字、不做内容分析——本工具只负责导出。",
        "- 微信升级/重新登录会换密钥：先打开微信，再 wechat-cli init --force。",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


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
        if it.get("dur_s"):
            o["dur_s"] = it["dur_s"]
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
            body = f"[语音 {m.get('dur_s') or '?'}s]"
        elif kind == "recall":
            body = "[撤回了一条消息]"
        elif kind == "system":
            body = "[系统消息]"
        else:
            body = f"[{kind}]"
        lines.append(f"**{m['ts'][11:16]} {m['who']}**：{body}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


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

    if a.purge:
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
        cfg = Path.home() / ".wechat-cli" / "config.json"
        if cfg.exists():
            try:
                db = json.loads(cfg.read_text(encoding="utf-8-sig")).get("db_dir", "")
                say(f"db_dir: {mask_path(db)}", "step")
                say(f"db_dir 存在: {bool(db) and Path(db).exists()}", "step")
            except (OSError, json.JSONDecodeError, AttributeError):
                say("~/.wechat-cli/config.json 无法解析（可尝试 wechat-cli init --force）", "warn")
        else:
            say("缺少 ~/.wechat-cli/config.json（先 wechat-cli init）", "warn")
        if key_path().exists():
            age = (dt.datetime.now() - dt.datetime.fromtimestamp(key_path().stat().st_mtime)).days
            say(f"密钥缓存: 存在，{age} 天前更新", "step")
            if age > 7:
                say("密钥较旧；导出失败就先打开微信再 init --force", "warn")
        else:
            say("缺少密钥缓存（首次需微信已登录并运行，执行 wechat-cli init）", "warn")
        say(f"微信进程: {'运行中' if weixin_running() else '未运行（缓存有效仍可离线导出）'}", "step")
        try:
            ss = sessions(base)
            say(f"会话数: {len(ss)}", "step")
        except CliError as e:
            say(str(e), "warn")
        return 0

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
    info = stats(name, base)
    total = int(info.get("total") or 0)
    say(f"会话：{name}{'（群）' if is_group else ''}   微信统计 {total:,} 条", "ok")

    # 输出目录
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    out_dir = Path(a.out) if a.out else (Path.home() / "wx-export" / f"{safe_name(name)}_{stamp}")
    out_dir.mkdir(parents=True, exist_ok=True)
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

    gaps = []
    for prev, cur in zip(doc["messages"], doc["messages"][1:]):
        d1 = dt.datetime.strptime(prev["ts"], "%Y-%m-%d %H:%M:%S")
        d2 = dt.datetime.strptime(cur["ts"], "%Y-%m-%d %H:%M:%S")
        if (d2 - d1).days >= 7:
            gaps.append((prev["ts"][:16], cur["ts"][:16], (d2 - d1).days))

    stem = safe_name(name)
    jf = out_dir / f"{stem}_聊天记录.json"
    jf.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    mf = out_dir / f"{stem}_聊天记录.md"
    render_md(doc, mf)
    rf = out_dir / "integrity.md"
    render_report(doc, gaps, rf)

    if a.keep_raw:
        (out_dir / "raw.json").write_text(
            json.dumps(raws, ensure_ascii=False), encoding="utf-8")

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
        say(f"数据集多出 {-delta:,} 条：可能存在窗口边界重复或统计口径差异（见 integrity.md）", "warn")
    else:
        say(f"差 {delta:,} 条：可能是提前停止、会话首条边界、已清理旧消息或未解析行（见 integrity.md）", "warn")
    say(f"区间 {doc['range']['start']} → {doc['range']['end']}", "step")
    say(f"数据集 {jf}")
    say(f"可读版 {mf}")
    say(f"完整性 {rf}")

    if a.redact:
        extra_names = [x.strip() for x in re.split(r"[,，]", a.mask_names) if x.strip()]
        share, counters = redact(doc, a.shift, extra_names)
        sj = out_dir / "share_聊天记录.json"
        sj.write_text(json.dumps(share, ensure_ascii=False, indent=1), encoding="utf-8")
        sm = out_dir / "share_聊天记录.md"
        render_share_md(share, sm)
        say("已生成可分享副本（姓名/wxid/路径/ID/号码打码，raw 已丢弃）", "ok")
        say(f"打码计数 {dict(counters)}", "step")
        say(f"分享版 {sm}")

    say(f"耗时 {(dt.datetime.now() - t0).total_seconds():.1f} 秒", "step")
    say("提醒：未脱敏 JSON 含真实姓名与原始行，别上传、别贴进对话；要分享用 share_ 那份。", "warn")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (CliError, ValueError, OSError, json.JSONDecodeError) as e:
        say(str(e), "warn")
        sys.exit(1)
