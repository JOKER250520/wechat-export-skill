# Changelog

## 1.2.1 (2026-12-28)

- **Data completeness & concurrency (P1)**:
  - Fixed silent drop of the last 59 seconds (`23:59:01–23:59:59`) of every fetch window by passing explicit `00:00:00` and `23:59:59` timestamps to `wechat-cli history` (since `wechat-cli` only pads pure `YYYY-MM-DD` dates to `23:59:59`).
  - Default output directory now uses second-level timestamps (`YYYYMMDD-HHMMSS`) with atomic collision suffixes (`_1`, `_2`, ...); explicit `-Out` keeps its exact path for resume/re-export.
  - `launch_voice_job()` now immediately writes initial `voice_status.json` with the spawned **child PID** (`proc.pid`, via new optional `pid` parameter on `write_status_file`), closing the startup guard window before the child boots.
- **Correctness & docs (P2)**:
  - Added `[名片]` (`card`) and `[撤回]` (`recall`) prefixes to `TYPE_MAP` to match `wechat-cli 0.2.4` `format_msg_type` output, and updated `field_notes`, `SKILL.md`, and `README.md`.
  - `-Check` now logs a warning on voice environment probe exceptions instead of silently swallowing them (still non-fatal).
  - Deferred `-PurgeKeys` when combined with `-Check` / `-List` / `-Chat` so keys are deleted *after* the operation completes (skipped with a warning when a background voice job is still running).
  - Expanded redaction boundary reminders in `SKILL.md` and `README.md` (single-char names, landlines, email prefix/domain, `generated_at` / `shift_days`).
  - Added synthetic regression tests covering all `v1.2.1` fixes in `tests/test_smoke.py`.

## 1.2.0 (2026-12-27)

- **Reliability (P1)**:
  - `-Harden`, `-PurgeKeys`, `-ClearVoiceCache`, and `-CleanTempDb` now return exit code `0` when used standalone (without requiring `-Chat` or `wechat-cli`), while preserving combined usage with `-Chat`/`-Check`/`-List`.
  - `-Check` now returns `1` on fatal issues (missing/broken `config.json`, missing `db_dir`, missing `all_keys.json`, or `sessions()` failure), while keeping warnings (old key cache, missing optional voice packages, temp DB cache size) at `0`.
  - Background voice job failures (`_run_job_from_meta`) now update `doc["voice_asr"]` to `voice_error` and flush outputs so reports no longer stay stuck on `background_running`.
  - Added PID-based concurrency guard (`active_voice_job_pid`) to prevent duplicate background voice jobs from overwriting the same output directory.
- **Performance (P2)**:
  - `estimate_uncached_voices()` now queries only metadata (`include_blob=False`) instead of loading all voice BLOBs twice into memory.
  - Decoupled cache saves (every 20 items) from full document rewrites (every 200 items or 60s, plus completion/interrupt) to reduce write amplification on large chats.
  - Offline HTML search now pre-caches lowercase message text and debounces input (`180ms`).
- **Fixes & Docs (P3/P4)**:
  - Explicit warnings when combining `-NoVoice` with `-Voice` or `-ExportAudio`.
  - Fixed duplicate item numbering in `SKILL.md` privacy rules and clarified terminal output wording.
  - Aligned `README.md` dependency note and `share_*` schema fields (`transcript`, `voice_status`), and noted that `-Redact` produces separate `share_*` files.
  - Added upper bounds in `requirements-voice.txt` (`silk-python>=0.2.9,<1`, `faster-whisper>=1.2.1,<2`).
  - Added offline synthetic smoke test suite `tests/test_smoke.py`.

## 1.1.0 (2026-12-27)

- Integrated default offline voice ASR (`scripts/voice_asr.py`) using `silk-python` + `faster-whisper` (no `ffmpeg`, no PyTorch, CPU/CUDA auto fallback, bypasses `PyAV 19` `metadata_errors` incompatibility).
- Write text/report/HTML outputs atomically before running voice transcription so voice errors never lose text.
- Added two-pass global duration matching with cross-minute (`<=1.0s`) recovery, incremental cache & resume, automatic background jobs (`>100` uncached voices), `-ExportAudio` (Ogg/Opus 24kbps), `-Html` offline player, `-SingleDoc`, `-CleanTempDb`, and `setup.cmd` with pinned `wechat-cli==0.2.4`.

## 1.0.0 (2026-12-27)

- Initial public release: offline WeChat 4.x export (`wxchat/1` JSON, Markdown, anonymous `integrity.md`), automatic window bisection, redaction (`share_*`), and Windows ACL hardening.
