#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""纯合成冒烟测试（零真实聊天数据、零网络、纯标准库 unittest）。

运行方式：
  python -m unittest tests/test_smoke.py
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / rel))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


wx = _load("wxexport", "scripts/wxexport.py")
va = _load("voice_asr", "scripts/voice_asr.py")


class TestParsingAndMasking(unittest.TestCase):
    def test_mask_path(self):
        out = wx.mask_path(r"C:\Users\Alice\Documents\xwechat_files\wxid_abc123_def\db_storage")
        self.assertNotIn("Alice", out)
        self.assertNotIn("wxid_abc123_def", out)
        self.assertIn(r"C:\Users\<user>", out)
        self.assertIn("wxid_***", out)

    def test_parse_one_types_and_edge_cases(self):
        # Normal text mentioning recall must NOT be wiped
        m_txt = wx.parse_one("[2026-01-02 10:00] me: 我刚才好像撤回了一条消息，你看到了吗？", False)
        self.assertEqual(m_txt["type"], "text")
        self.assertIn("撤回了一条消息", m_txt["content"])

        # Real recall (XML system + quoted line)
        m_rec1 = wx.parse_one("[2026-01-02 10:01] [系统] <sysmsg><revokemsg>x</revokemsg></sysmsg>", False)
        self.assertEqual(m_rec1["type"], "recall")
        self.assertEqual(m_rec1["role"], "system")
        m_rec2 = wx.parse_one('[2026-01-02 10:02] "李四" 撤回了一条消息', True)
        self.assertEqual(m_rec2["type"], "recall")

        # System line containing colon must stay system
        m_sys = wx.parse_one("[2026-01-02 10:03] [系统] <sysmsg>a:b</sysmsg>", True)
        self.assertEqual(m_sys["role"], "system")
        self.assertEqual(m_sys["sender"], "[系统]")

        # Long sender name (>40 chars)
        long_name = "A" * 55
        m_long = wx.parse_one(f"[2026-01-02 10:04] {long_name}: hi", True)
        self.assertEqual(m_long["sender"], long_name)
        self.assertEqual(m_long["role"], "member")

        # Media path containing spaces
        m_img = wx.parse_one(r"[2026-01-02 10:05] me: [图片] C:\Users\My Name\msg\a b.dat", False)
        self.assertEqual(m_img.get("media"), r"C:\Users\My Name\msg\a b.dat")

        # Voice duration parsed
        m_v = wx.parse_one('[2026-01-02 10:06] me: [语音] voicelength="3200"', False)
        self.assertEqual(m_v["type"], "voice")
        self.assertEqual(m_v["dur_s"], 3.2)

        # wechat-cli 0.2.4 [名片] and [撤回] prefixes (including non-standard recall text)
        m_card = wx.parse_one("[2026-01-02 10:07] me: [名片] 某公众号", False)
        self.assertEqual(m_card["type"], "card")
        self.assertEqual(m_card["content"], "")
        m_rec3 = wx.parse_one("[2026-01-02 10:08] [系统] [撤回] 自定义撤回文案或较长内容" + "X" * 50, False)
        self.assertEqual(m_rec3["type"], "recall")
        self.assertEqual(m_rec3["content"], "")
        m_rec4 = wx.parse_one("[2026-01-02 10:09] 李四: [撤回] <sysmsg><revokemsg/></sysmsg>", True)
        self.assertEqual(m_rec4["type"], "recall")
        self.assertEqual(m_rec4["content"], "")

    def test_redact_all_rules_and_email_punctuation(self):
        raws = [
            "[2026-01-02 10:00] me: 加我wxid_secret999 邮箱alice@example.com @王五 手机138-1234-5678 15位110101850101123 18位11010119900101123X 我叫赵六",
            r"[2026-01-02 10:01] 张三: 文件D:\secret\a.txt，邮箱bob@test.org https://secret.example/a?b=1",
            "[2026-01-02 10:02] 系统消息 加入群聊",
            "[2026-01-02 10:03] 奇奇怪怪无冒号行",
            '[2026-01-02 10:04] me: [语音] voicelength="3500"',
        ]
        doc = wx.build(raws, True, "测试群聊", "12345@chatroom", 0, [{"window": "2026-01-01 ~ 2026-01-31", "count": 5}], 5)
        doc["messages"][4]["voice_status"] = "ok"
        doc["messages"][4]["transcript"] = r"找张三，手机13900001111，D:\a\b.doc，邮箱carol@demo.cn"
        doc["messages"][4]["audio_file"] = "audio/00005_20260102_100400.ogg"

        share, _ = wx.redact(doc, 0, extra_names=["赵六"])
        c0 = share["messages"][0]["content"]
        self.assertNotIn("wxid_secret999", c0)
        self.assertIn("<wxid>", c0)
        self.assertIn("邮箱ali***@example.com", c0)
        self.assertIn("@某人", c0)
        self.assertNotIn("王五", c0)
        self.assertIn("138****5678", c0)
        self.assertIn("110101******123", c0)
        self.assertIn("110101********123X", c0)
        self.assertNotIn("赵六", c0)

        c1 = share["messages"][1]["content"]
        self.assertIn("<本机路径>，邮箱bob***@test.org", c1)
        self.assertIn("<链接>", c1)

        self.assertEqual(share["messages"][2]["who"], "系统")
        self.assertEqual(share["messages"][3]["who"], "系统")

        v4 = share["messages"][4]
        self.assertNotIn("audio_file", v4)
        self.assertNotIn("张三", v4["transcript"])
        self.assertNotIn("13900001111", v4["transcript"])
        self.assertIn("car***@demo.cn", v4["transcript"])
        self.assertIn("<本机路径>", v4["transcript"])


class TestOutputsAndHtml(unittest.TestCase):
    def test_single_doc_html_xss_and_anonymous_report(self):
        raws = [
            "[2026-12-01 10:00] me: <script>alert(1)</script> 你好",
            '[2026-12-01 10:01] 张三: [语音] voicelength="3200"',
        ]
        doc = wx.build(raws, False, "张三", "wxid_1", 0, [{"window": "2026-12-01 ~ 2026-12-01", "count": 2, "truncated": True}], 2)
        doc["truncated_windows"] = 1
        doc["messages"][1]["voice_status"] = "ok"
        doc["messages"][1]["transcript"] = "<b>测试</b>"
        doc["messages"][1]["audio_file"] = "audio/00002_20261201_100100.ogg"
        doc["voice_asr"] = {"total": 1, "matched": 1, "missing": 0, "cached": 0, "transcribed": 1, "empty": 0, "failed": 0, "exported_audio": 1, "dur_mismatch": 0, "model": "small", "device": "cpu", "compute_type": "int8"}

        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            res = wx.write_outputs(doc, [], td, "t", {"single_doc": True, "html": True, "redact": True, "shift": 0, "extra_names": []})
            self.assertIsNone(res["report"])
            self.assertFalse((td / "integrity.md").exists())
            md = res["md"].read_text(encoding="utf-8")
            self.assertIn("# 完整性检查（单聊）", md)
            self.assertIn("可能截断", md)
            self.assertIn("audio/00002_20261201_100100.ogg", md)

            ht = res["html"].read_text(encoding="utf-8")
            self.assertNotIn("<script>alert(1)</script>", ht)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", ht)
            self.assertIn("&lt;b&gt;测试&lt;/b&gt;", ht)
            self.assertIn('<source src="audio/00002_20261201_100100.ogg" type="audio/ogg">', ht)
            self.assertIn("setTimeout(apply,180)", ht)

            smd = res["share_md"].read_text(encoding="utf-8")
            self.assertNotIn("audio/", smd)
            self.assertNotIn("原声", smd)

            # Standalone anonymous report hides chat title and real sender names
            rp = td / "integrity.md"
            wx.render_report(doc, [], rp)
            rt = rp.read_text(encoding="utf-8")
            self.assertNotIn("张三", rt)
            self.assertIn("对方", rt)


class TestFetchAndVoiceMatching(unittest.TestCase):
    def test_history_passes_full_second_bounds(self):
        captured = {}

        def fake_cli_json(argv, base):
            captured["argv"] = argv
            return {"messages": [], "failures": []}

        with mock.patch.object(wx, "cli_json", side_effect=fake_cli_json):
            wx.history("t", dt.date(2026, 1, 1), dt.date(2026, 1, 31), 8000, False, ["wechat-cli"])
        argv = captured["argv"]
        self.assertEqual(argv[argv.index("--start-time") + 1], "2026-01-01 00:00:00")
        self.assertEqual(argv[argv.index("--end-time") + 1], "2026-01-31 23:59:59")

    def test_fetch_crosses_9_month_gap_and_warns_on_truncation(self):
        orig = wx.history
        try:
            def fake_gap(name, d0, d1, limit, want_media, base):
                msgs = []
                if d0 <= dt.date(2026, 12, 20) <= d1:
                    msgs.append("[2026-12-20 10:00] me: recent")
                if d0 <= dt.date(2026, 3, 10) <= d1:
                    msgs.append("[2026-03-10 10:00] me: old")
                return {"messages": msgs, "failures": []}

            wx.history = fake_gap
            acc, _, _, meta = wx.fetch_all("t", 2, None, dt.date(2026, 12, 27), 30, 100, False, ["x"])
            self.assertEqual(len(acc), 2)
            self.assertTrue(acc[0].startswith("[2026-03-10"))
            self.assertFalse(meta["stopped_early"])

            def fake_trunc(name, d0, d1, limit, want_media, base):
                if d0 <= dt.date(2026, 12, 20) <= d1:
                    return {"messages": ["[2026-12-20 10:00] me: x"] * limit, "failures": []}
                return {"messages": [], "failures": []}

            wx.history = fake_trunc
            _, wins, _, meta2 = wx.fetch_all("t", 999, dt.date(2026, 12, 19), dt.date(2026, 12, 21), 10, 5, False, ["x"])
            self.assertEqual(meta2["truncated_windows"], 1)
            self.assertTrue(any(w.get("truncated") for w in wins))
        finally:
            wx.history = orig

    def test_two_pass_matching_and_cross_minute_recovery(self):
        t0 = int(dt.datetime(2026, 12, 1, 10, 0, 0).timestamp())
        voices = [
            {"ts": "2026-12-01 10:00:00", "dur_s": None},   # empty shell must NOT steal audio
            {"ts": "2026-12-01 10:00:00", "dur_s": 3.0},
            {"ts": "2026-12-01 10:00:00", "dur_s": 10.0},
            {"ts": "2026-12-01 16:09:00", "dur_s": 3.9},    # delivered across minute boundary
        ]
        t_cross = int(dt.datetime(2026, 12, 1, 16, 8, 5).timestamp())
        cands = [
            {"key": ("m", t0 + 1, 1, 101), "create_time": t0 + 1, "local_id": 1, "svr_id": 101, "dur": 10.02},
            {"key": ("m", t0 + 2, 2, 102), "create_time": t0 + 2, "local_id": 2, "svr_id": 102, "dur": 2.98},
            {"key": ("m", t_cross, 3, 103), "create_time": t_cross, "local_id": 3, "svr_id": 103, "dur": 3.88},
        ]
        matched, dm = va.match_candidates_to_voices(voices, cands, decode_dur_fn=lambda c, i: c["dur"])
        self.assertIsNone(matched[0])
        self.assertEqual(matched[1]["svr_id"], 102)
        self.assertEqual(matched[2]["svr_id"], 101)
        self.assertEqual(matched[3]["svr_id"], 103)
        self.assertEqual(dm, 0)

    def test_cache_key_distinguishes_model_and_lang(self):
        c = {"create_time": 100, "local_id": 2, "svr_id": 3}
        self.assertNotEqual(va._cand_cache_key(c, "small", "zh"), va._cand_cache_key(c, "medium", "zh"))
        self.assertNotEqual(va._cand_cache_key(c, "small", "zh"), va._cand_cache_key(c, "small", "en"))


class TestExitCodesAndConcurrency(unittest.TestCase):
    def test_standalone_harden_and_purge_return_zero(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = pathlib.Path(td)
            wc = fake_home / ".wechat-cli"
            wc.mkdir()
            (wc / "all_keys.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(pathlib.Path, "home", return_value=fake_home), \
                 mock.patch.object(wx, "protect_dir", return_value=True), \
                 mock.patch.object(sys, "argv", ["wxexport", "-Harden"]):
                self.assertEqual(wx.main(), 0)
            with mock.patch.object(pathlib.Path, "home", return_value=fake_home), \
                 mock.patch.object(sys, "argv", ["wxexport", "-PurgeKeys"]):
                self.assertEqual(wx.main(), 0)
            self.assertFalse((wc / "all_keys.json").exists())

    def test_check_returns_nonzero_on_fatal_missing_config(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = pathlib.Path(td)
            with mock.patch.object(pathlib.Path, "home", return_value=fake_home), \
                 mock.patch.object(wx, "find_cli", return_value=["wechat-cli"]), \
                 mock.patch.object(wx, "cli", return_value="wechat-cli, version 0.2.4"), \
                 mock.patch.object(wx, "sessions", side_effect=wx.CliError("no sessions")), \
                 mock.patch.object(sys, "argv", ["wxexport", "-Check"]):
                self.assertEqual(wx.main(), 1)

    def test_active_voice_job_pid_detection(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            (d / "voice_status.json").write_text(
                json.dumps({"state": "running", "pid": 99999}), encoding="utf-8"
            )
            with mock.patch.object(wx, "is_pid_alive", return_value=True):
                self.assertEqual(wx.active_voice_job_pid(d), 99999)
            with mock.patch.object(wx, "is_pid_alive", return_value=False):
                self.assertIsNone(wx.active_voice_job_pid(d))

    def test_background_job_failure_flushes_doc(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            jf = d / "t_聊天记录.json"
            doc = wx.build(['[2026-12-01 10:00] me: [语音] voicelength="2000"'], False, "t", "u", 0, [], 1)
            doc["voice_asr"] = {"total": 1, "skipped_reason": "background_running"}
            jf.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            meta = d / "voice_job_meta.json"
            sp = d / "voice_status.json"
            meta.write_text(json.dumps({
                "out_dir": str(d), "json_path": str(jf), "status_path": str(sp),
                "stem": "t", "render_opts": {"single_doc": False, "html": False, "redact": False},
            }), encoding="utf-8")
            with mock.patch.object(va, "transcribe_doc_voices", side_effect=RuntimeError("boom")):
                rc = va._run_job_from_meta(meta)
            self.assertEqual(rc, 1)
            updated = json.loads(jf.read_text(encoding="utf-8"))
            self.assertEqual(updated["voice_asr"]["skipped_reason"], "voice_error")
            self.assertIn("boom", (d / "integrity.md").read_text(encoding="utf-8"))
            self.assertEqual(json.loads(sp.read_text(encoding="utf-8"))["state"], "failed")
            self.assertFalse(meta.exists())

    def test_make_default_out_dir_second_precision_and_suffix(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = pathlib.Path(td)
            fixed = dt.datetime(2026, 12, 28, 16, 10, 5)
            with mock.patch.object(pathlib.Path, "home", return_value=fake_home):
                d1 = wx.make_default_out_dir("测试会话", now=fixed)
                d2 = wx.make_default_out_dir("测试会话", now=fixed)
            self.assertEqual(d1.name, "测试会话_20261228-161005")
            self.assertEqual(d2.name, "测试会话_20261228-161005_1")
            self.assertTrue(d1.is_dir() and d2.is_dir())

    def test_launch_voice_job_writes_child_pid_immediately(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            jf = d / "t_聊天记录.json"
            jf.write_text("{}", encoding="utf-8")
            fake_proc = mock.MagicMock()
            fake_proc.pid = 54321
            with mock.patch.object(wx.subprocess, "Popen", return_value=fake_proc):
                pid, sp, _ = wx.launch_voice_job(
                    d, jf, "t", {}, "small", "auto", "zh", True, False, todo_total=12
                )
            self.assertEqual(pid, 54321)
            st = json.loads(sp.read_text(encoding="utf-8"))
            self.assertEqual(st["state"], "running")
            self.assertEqual(st["pid"], 54321)
            self.assertNotEqual(st["pid"], os.getpid())
            self.assertEqual(st["todo_total"], 12)

    def test_check_warns_on_voice_probe_exception(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = pathlib.Path(td)
            wc = fake_home / ".wechat-cli"
            wc.mkdir()
            db_dir = fake_home / "db"
            db_dir.mkdir()
            (wc / "config.json").write_text(json.dumps({"db_dir": str(db_dir)}), encoding="utf-8")
            (wc / "all_keys.json").write_text("{}", encoding="utf-8")
            msgs = []
            with mock.patch.object(pathlib.Path, "home", return_value=fake_home), \
                 mock.patch.object(wx, "find_cli", return_value=["wechat-cli"]), \
                 mock.patch.object(wx, "cli", return_value="wechat-cli, version 0.2.4"), \
                 mock.patch.object(wx, "sessions", return_value=[]), \
                 mock.patch.object(va, "probe_voice_env", side_effect=ImportError("broken fw")), \
                 mock.patch.object(wx, "say", side_effect=lambda m, t="": msgs.append((t, m))), \
                 mock.patch.object(sys, "argv", ["wxexport", "-Check"]):
                rc = wx.main()
            self.assertEqual(rc, 0)
            self.assertTrue(any(t == "warn" and "ImportError" in m and "broken fw" in m for t, m in msgs))

    def test_purge_keys_deferred_after_check(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = pathlib.Path(td)
            wc = fake_home / ".wechat-cli"
            wc.mkdir()
            db_dir = fake_home / "db"
            db_dir.mkdir()
            (wc / "config.json").write_text(json.dumps({"db_dir": str(db_dir)}), encoding="utf-8")
            kp = wc / "all_keys.json"
            kp.write_text("{}", encoding="utf-8")
            with mock.patch.object(pathlib.Path, "home", return_value=fake_home), \
                 mock.patch.object(wx, "find_cli", return_value=["wechat-cli"]), \
                 mock.patch.object(wx, "cli", return_value="wechat-cli, version 0.2.4"), \
                 mock.patch.object(wx, "sessions", return_value=[]), \
                 mock.patch.object(sys, "argv", ["wxexport", "-PurgeKeys", "-Check"]):
                rc = wx.main()
            self.assertEqual(rc, 0)
            self.assertFalse(kp.exists())


if __name__ == "__main__":
    unittest.main()
