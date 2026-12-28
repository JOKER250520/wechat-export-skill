---
name: wechat-export
description: 从本机微信一条命令同时导出文本与离线语音转文字（结构化 JSON + 可读 Markdown + 匿名完整性报告），本地直读数据库、全程离线、不联网不上传、自动断点续传。用于「导出微信聊天记录」「备份和某人的聊天记录」「把语音聊天也转成文字」。不做内容分析、不解密图片视频。
---

# 微信聊天记录导出（文本 + 语音一体化）

一条命令把某个会话（单聊或群）的全部**文本与语音**导成可核对的文件（语音自动离线转文字并带增量缓存/断点续传）。走 `wechat-cli` 直读本地 SQLCipher 库，**不抓屏、不 OCR、不联网**。导出后原始正文与转写文字只留在文件里；终端不输出正文/转写/原始行，报告只含匿名统计与计数。

## 何时用

- 要备份/归档某人的聊天、要按日期检索、要拿聊天记录做后续处理（分析交给别的 skill）。
- 想确认「到底导全了没有」——每个导出都带对账与断档报告。

## 何时不用

- 只想看某个人的资料/朋友圈 → 不归这里。
- 想解密图片/视频 → 本 skill 只导记录与元数据，图片视频本体留在微信目录。
- 手机微信、非 Windows 机器、Mac/Wine → 换别的方案（`scripts/voice_asr.py` 本身跨平台，但主包装器为 Windows `.cmd`）。

## 前置（一次性，约 1 分钟）

1. 新电脑推荐一键安装到独立 `.venv`（不污染全局 Python，锁死已验证版本 `wechat-cli==0.2.4`）：
   - `setup.cmd`（国内可加 `--mirror`；有 NVIDIA 显卡想提速可加 `--gpu`）
   - 手动安装也可以：`pip install -r requirements.txt -r requirements-voice.txt`
2. 电脑微信（Weixin 4.x）**登录过一次**。首次取密钥需要微信在运行：
   `wechat-cli init`（已缓存过密钥则可离线导出）。
3. 运行 `wx-export.cmd -Check` 确认 `db_dir`、密钥缓存、语音转写与 Ogg/Opus 编码、会话数都正常。

## 标准三步

```bat
:: 1) 自检（不碰任何聊天内容）
wx-export.cmd -Check

:: 2) 找会话名（导出要用「微信里显示的会话标题」，不是备注）
wx-export.cmd -List

:: 3) 导出
wx-export.cmd -Chat "张三"
```

输出目录默认 `%USERPROFILE%\wx-export\<会话名>_<时间戳>\`，创建后立即用 icacls
收紧为「仅当前用户 + SYSTEM」，且刻意避开 OneDrive 会同步的 Documents。

## 常用命令

| 目的 | 命令 |
| --- | --- |
| 全量导出 | `wx-export.cmd -Chat "张三"` |
| 只要某段 | `wx-export.cmd -Chat "张三" -Start 2026-01-01 -End 2026-06-30` |
| 指定输出目录 | `... -Chat "张三" -Out D:\bak\zhangsan` |
| 附带媒体路径 | `... -Chat "张三" -Media`（仅图片/文件/链接，语音已默认自动转写） |
| 留原声 + 离线网页播放器 | `... -Chat "张三" -ExportAudio -Html`（Ogg/Opus 24kbps，比 WAV 小约 9 倍） |
| 单文档（报告并入 MD 末尾） | `... -Chat "张三" -SingleDoc` |
| 只要文本（跳过语音） | `... -Chat "张三" -NoVoice` |
| 大语音强行前台 / 后台 | `... -Chat "张三" -VoiceForeground` / `-VoiceBackground`（默认 >100 条自动转后台） |
| 语音高配/低配选型 | `... -Chat "张三" -VoiceModel large-v3-turbo`（建议先 `setup.cmd --gpu`）/ `base` |
| 语音指定设备或语言 | `... -Chat "张三" -VoiceDevice cpu -VoiceLang auto` |
| 强制重转 / 清语音缓存 | `... -Chat "张三" -NoVoiceCache` / `wx-export.cmd -ClearVoiceCache` |
| 清理临时解密数据库缓存 | `wx-export.cmd -CleanTempDb`（清理 `%TEMP%\wechat_cli_cache\`） |
| 要能分享的副本 | `... -Chat "张三" -Redact`（可加 `-ShiftDays 30` 平移日期、`-MaskNames "本人真名,同事名"` 补打码） |
| 大群/高频会话 | `... -Chat "群名" -Limit 5000 -ChunkDays 14` |
| 收紧密钥目录 | `wx-export.cmd -Harden` |
| 用完删密钥缓存 | `wx-export.cmd -PurgeKeys`（与 `-Chat`/`-Check`/`-List` 同用时会在完成后执行；后台语音未完成时跳过） |

`-Limit` 是单个时间窗的条数上限，命中就自动二分重抓；`-ChunkDays` 是时间窗宽度。
导全了却报「命中上限」在反复二分，就调小 `-ChunkDays`。

## 产出

| 文件 | 内容 |
| --- | --- |
| `<会话>_聊天记录.json` | 结构化数据集，`schema: wxchat/1`，逐条 `ts/sender/role/type/content/raw`（语音含 `transcript/voice_status/audio_file`） |
| `<会话>_聊天记录.md` | 人读版，按天分节，`**16:02 我**：…`；`-SingleDoc` 会把报告附在文末 |
| `<会话>_聊天记录.html` | 仅 `-Html` 时生成：零依赖离线网页，支持搜索/筛选，配合 `-ExportAudio` 可直接点播放听原声 |
| `audio/*.ogg` | 仅 `-ExportAudio` 时生成：Ogg/Opus 24kbps 原声音频（无 `libopus` 回退 `.wav`） |
| `integrity.md` | 类型/匿名发送方/每月分布、抓取窗口、>7 天断档、语音转写统计、对账差额、告警与局限（`-SingleDoc` 时并入 MD） |
| `voice_status.json` | 语音转写时实时的计数/进度/ETA/设备状态（不含正文） |
| `share_*` | 仅 `-Redact` 时生成：姓名→我/对方/成员A、wxid/路径/号码/链接打码、`raw` 与 `audio_file` 丢弃 |

`type` 取值：`text image sticker voice video file link location call miniprogram
transfer redpacket card system recall`。只有 `text` 有 `content`，其余看类型 + `media`/`dur_s`；
语音消息在已安装 `silk-python` + `faster-whisper` 且未传 `-NoVoice` 时自动转写并写入
`transcript` 与 `voice_status`（`ok / empty / missing / failed`），
`-Redact` 会对 `transcript` 执行与正文相同的打码规则。
本地转写缓存位于 `%USERPROFILE%\wx-export\_cache\`（按会话哈希命名、已收紧 ACL），
支持断点续传与增量重跑，可用 `-ClearVoiceCache` 删除。

## 隐私红线（每次都要守）

1. **终端不输出聊天正文、转写文本与原始行**。不要把 `content`、`transcript`、`raw`、`wxid` 打印到屏幕或贴进对话（`-List` 和导出状态行仅按需显示会话标题）。
2. **不上传、不贴聊天记录**。要给别人看或给模型读，先 `-Redact`（单字昵称/备注不会自动打码，本人真名或单字名请手动加 `-MaskNames`），只发 `share_*`。规则脱敏 ≠ 匿名化（座机号、邮箱前 1–3 字符与完整域名、`share_*` 的 `generated_at`/`shift_days` 仍会保留），发给模型或他人前请人工复核一遍。
3. **语音转写全程本地离线**：默认不留音频文件；开启 `-ExportAudio` 时才写出 `audio/*.ogg`（不进 `share_*`）；缓存放在 `%USERPROFILE%\wx-export\_cache\` 且已收紧 ACL（可 `-ClearVoiceCache` 删除）；另 `wechat-cli` 自身会在 `%TEMP%\wechat_cli_cache\` 缓存解密临时库，用完可 `-CleanTempDb` 清理。不要把私人语音发往云端 ASR API。
4. **先保文本再转语音**：任何语音转写错误都不会导致已抓取的文本丢失；遇到大语音会话（默认 >100 条待转写）自动切入后台运行并写入 `voice_status.json`，**Agent 不要为了怕超时擅自加 `-NoVoice` 丢掉语音**，汇报后台进度文件与日志路径即可。
5. **输出目录不进 git、不进同步盘**。默认目录已避开；`-Out` 自己指定时别选 OneDrive/Documents。
6. `.wechat-cli\all_keys.json` 是密钥材料：别拷走、别提交，导出完可 `-PurgeKeys` 删除，
   `-Harden` 可把该目录收紧到仅当前用户。
7. 原始消息行列表默认**不落盘**（要调试才加 `-KeepRaw`）。
8. 仅导出你有权处理的聊天记录；本 skill 只做 `wechat-cli` 编排、离线转写与脱敏，不含数据库解密实现。

## 对账与验收

- `integrity.md` 里 `数据集条数` 与 `微信统计总数` 相等（差额为 `0`），且无截断/早停告警，即算导全。
- 差额为负时说明抓到的比统计多，需检查是否窗口边界重复或统计口径差异。
- 差额为正时先看告警（单窗截断、连续空窗早停），再看区间导出（`-Start/-End` 会跳过全量对账）、
  会话首条边界、微信已清理的旧消息及 `未解析原始行`。
- 报告不含正文、会话名与真实发送方昵称（发送方用 `我 / 对方 / 成员A… / 系统` 匿名），可以直接贴给别人看。

## 故障排查

见 `references/troubleshooting.md`（空输出、GBK 报错、密钥失效、媒体缺失、差额来源）。

## 自检清单（改完脚本必跑）

```bat
python -m unittest tests/test_smoke.py
wx-export.cmd -Check
:: 把起止日期换成该会话近期有消息的区间
wx-export.cmd -Chat "文件传输助手" -Start 2026-01-01 -End 2026-01-10
```

期望：`-Check` 显示会话数 >0；导出条数与区间实际消息一致、`integrity.md` 无未解析行且无真实姓名、
`-Redact` 后 `share_*` 里搜不到任何真实姓名或 `wxid_`。
