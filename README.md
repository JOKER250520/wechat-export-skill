# wechat-export · 微信聊天记录导出 Skill

> 一条命令，把某个微信会话（单聊 / 群聊）的全部**文本与语音**导出成结构化 JSON、可读 Markdown 和一份可核对的匿名完整性报告。
> 文本直读本地数据库、语音全离线转文字并支持断点续传；终端不输出聊天正文与原始行，内容只落在你自己的文件里。

`wechat-export` 是基于 [`wechat-cli`](https://pypi.org/project/wechat-cli/) 的**一体化文本 + 语音导出、解析、对账、脱敏与 Agent Skill 包装层**（本仓库不包含数据库解密或逆向实现）。
默认运行即自动导出文本与语音（未安装语音可选包的新电脑会温和提示并照常完成文本导出）。内容分析、图片/视频解密交给别的工具。

---

## ✨ 特性

- **一条命令导出**：`wx-export.cmd -Chat "会话名"`，默认抓完整会话，也支持 `-Start / -End` 按日期区间导出。
- **自动处理大历史**：按时间窗倒序抓取（默认 30 天 / 窗），命中单窗条数上限时自动二分重抓，尽量不漏消息。
- **结构化数据**：统一 `wxchat/1` schema，逐条包含时间、发送方、角色、类型、文本、原始行，下游可直接消费。
- **可核对的完整性报告**：导出条数 vs 微信统计总数、类型分布、匿名发送方分布、每月消息量、抓取窗口、超过 7 天的断档、截断与早停告警、未解析行计数。
- **消息类型覆盖**：`text` `image` `sticker` `voice` `video` `file` `link` `location` `call` `miniprogram` `transfer` `redpacket` `card` `system` `recall`；语音附带时长，`-Media` 附带图片/文件/链接本地路径，撤回消息按 `[撤回]` 前缀与系统标记识别，尽量不误伤普通聊天。
- **文本 + 语音一体化离线导出（先保文本、大会话自动后台）**：一条命令同时导出文字记录与语音转文字；**先原子落盘全部文本与报告**，再启动语音转写（即使模型/密钥报错也绝不丢文本）。默认待转写语音 >100 条自动转入后台进程运行并实时写 `voice_status.json`，每 20 条原子保存增量缓存，每 200 条或每 60 秒（以及结束/中断/失败时）回写合并文档，中断重跑秒接上。
- **精准语音配对与零 `ffmpeg` 原声归档**：从 `media_*.db` 提取 SILK v3 音频，采用「两轮 + 全局最小时长误差 + 跨分钟 ≤1.0s 补配对」（解决同分钟连发多条语音与空壳行混杂）；`silk-python`（预编译 wheel，兼容 Python 3.13）内存解码直喂 `faster-whisper`（GPU 自动尝试 `BatchedInferencePipeline` 批处理加速，缺 CUDA 运行库自动平滑回退 CPU `int8`）；`-ExportAudio` 用 PyAV Ogg/Opus 24kbps 导出小体积可播原声（4 小时约 50MB，比 WAV 小约 9 倍），配合 `-Html` 生成可搜索、可筛选、内嵌播放器的离线网页档案。
- **隐私优先的默认值**：终端不打印聊天正文、`raw` 和 `wxid`；`-Check` 掩码路径中的 `wxid_` 与用户名；默认输出目录避开 OneDrive 同步目录；创建后收紧 ACL 并校验结果；原始消息行列表默认不落盘。
- **可分享的脱敏副本**：`-Redact` 生成 `share_*` 文件：姓名换成「我 / 对方 / 成员A… / 系统」，`wxid_`、本机盘符路径、手机号（含空格/横线分隔）、15/18 位身份证、银行卡、邮箱、链接、@ 提及打码（邮箱域名与 @ 提及互不冲突），丢弃 `raw`、顶层 `username`、`media`；支持 `-MaskNames` 补打码本人真名，`-ShiftDays` 平移日期。
- **密钥卫生**：`-Harden` 收紧 `~/.wechat-cli` 权限，`-PurgeKeys` 删除密钥缓存。
- **Agent Skill 友好**：`SKILL.md` 写明何时用、何时不用、三步流程、输出说明、隐私红线与自检清单，并附排错手册。

---

## 🔒 隐私设计

这个项目按「聊天记录是敏感数据」来设计：

| 环节 | 做法 |
| --- | --- |
| 数据来源 | `wechat-cli` 直读本机 WeChat 4.x 的 SQLCipher 数据库；不抓屏、不 OCR、不上传。导出过程不访问网络（`pip install` 安装阶段除外）。 |
| 终端输出 | 不打印 `content`、`raw`、`wxid`；`-List` 与导出状态行仅按需显示会话标题（单聊可能是备注名）。`-Check` 会掩码 `db_dir` 中的 `wxid_` 与 Windows 用户名。 |
| 完整性报告 | `integrity.md` 不写正文、会话名与真实发送方昵称（发送方使用 `我 / 对方 / 成员A… / 系统` 匿名），仅包含计数与统计。 |
| 输出位置 | 默认 `%USERPROFILE%\wx-export\<会话名>_<时间戳>\`，刻意避开 OneDrive 会同步的文档/桌面目录。 |
| 目录权限 | 创建后用 `icacls` 去掉继承，只保留「当前用户 + SYSTEM」的完全控制，并校验返回码与继承状态。 |
| 原始数据 | 原始消息行列表默认不落盘；仅调试时加 `-KeepRaw` 才写出 `raw.json`。 |
| 分享副本 | 用 `-Redact` 生成 `share_*`；若正文里含本人真名请加 `-MaskNames`；需要隐藏真实日期再加 `-ShiftDays N`。 |
| 语音转写与原声 | `silk-python` 内存解码直喂本地 `faster-whisper`，不上传云端；默认不留音频文件，仅 `-ExportAudio` 时在导出目录生成 `audio/*.ogg`（脱敏 `share_*` 绝不引用）；增量缓存位于 `%USERPROFILE%\wx-export\_cache\`（哈希文件名、已收紧 ACL），可 `-ClearVoiceCache` 删除。 |
| 临时解密库 | `wechat-cli` 自身会在 `%TEMP%\wechat_cli_cache\` 缓存解密后的临时 SQLite 库，可用 `-CleanTempDb` 一键清理。 |
| 密钥缓存 | `~/.wechat-cli/all_keys.json` 可用 `-Harden` 收紧目录权限、导出完用 `-PurgeKeys` 删除。 |

> 说明：`-Redact` 是按姓名列表 + 正则做的脱敏，能去掉直接标识，但单字昵称/备注不会自动打码（请手动传 `-MaskNames`），座机号、邮箱前 1–3 字符与域名、`share_*` 的 `generated_at`/`shift_days` 以及正文里的地址/事件等间接线索仍可能保留，「脱敏」不等于「匿名化」。公开分享或发给模型前请人工过一遍，并只发 `share_*` 文件，不发未脱敏的 JSON / Markdown。

---

## 🖥️ 环境要求

- **Windows 10 / 11**（当前只适配 Windows；依赖 `icacls`、`tasklist` 和 `.cmd` 包装器）
- **微信 4.x 桌面版**，在本机登录过一次（进程名 `Weixin.exe`）
- **Python 3.9+**（主脚本自身仅使用标准库；已在 `Python 3.13` 验证）
- **wechat-cli**：`wechat-cli==0.2.4`（数据读取依赖，推荐通过 `setup.cmd` 装入独立 `.venv`）
- **可选（推荐，启用自动语音转文字）**：`pip install -r requirements-voice.txt`（即 `silk-python>=0.2.9,<1` 与 `faster-whisper>=1.2.1,<2`；Windows + Python 3.13 有预编译 wheel，无需 C++ 编译工具、无需 `ffmpeg`、无需 PyTorch；首次运行会下载模型，默认 `small` 约 460MB，之后纯离线；未安装时主命令仍会正常完成文本导出）
  - 国内网络下载模型慢可先设：`set HF_ENDPOINT=https://hf-mirror.com`
  - 或提前下好模型目录，用 `-VoiceModel <本地路径>` 纯离线加载
- 首次取密钥时微信需要保持运行：`wechat-cli init`（已缓存密钥后，微信不运行也能离线导出）

---

## 📦 安装

```bat
:: 1) 推荐：一键在独立 .venv 里装齐依赖并自检（不污染全局 Python，锁死 wechat-cli==0.2.4）
::    国内网络可加 --mirror；有 NVIDIA 显卡想加速可加 --gpu（约 800MB CUDA 运行库）
setup.cmd --mirror

:: 2) 把本目录放到 Agent 的 skills 目录（示例）
git clone https://github.com/JOKER250520/wechat-export-skill.git wechat-export
xcopy /E /I wechat-export "%USERPROFILE%\.agents\skills\wechat-export"

:: 3) 自检
wx-export.cmd -Check
```

`wx-export.cmd` 会优先使用目录内的 `.venv\Scripts\python.exe`（不存在则回退系统 `python`），并自动切 UTF-8 代码页避免中文 Windows 下 `❤` 等字符触发 GBK 编码错误。

---

## 🚀 快速开始

```bat
:: 1) 自检：看 db_dir、密钥缓存年龄、微信进程、会话数（不碰聊天正文）
wx-export.cmd -Check

:: 2) 找会话：必须用微信里显示的那个会话标题（可能是备注名，也可能是昵称）
wx-export.cmd -List

:: 3) 导出整个会话
wx-export.cmd -Chat "张三"
```

导出完成后的输出目录（默认）：

```
%USERPROFILE%\wx-export\张三_20261227-1800\
├─ 张三_聊天记录.json      # 结构化数据集，schema: wxchat/1
├─ 张三_聊天记录.md        # 按天分节的人读版
├─ integrity.md            # 匿名完整性报告（-SingleDoc 时并入 MD 文末）
├─ voice_status.json       # 可选：语音转写实时进度与计数（不含正文）
├─ 张三_聊天记录.html      # 可选：-Html 离线网页档案
├─ audio/*.ogg             # 可选：-ExportAudio 可播原声（不进 share_*）
└─ share_*                 # 可选：-Redact 脱敏分享副本
```

---

## 🧰 命令参数

```text
wx-export.cmd -Chat <会话名> [选项]
```

| 参数 | 说明 |
| --- | --- |
| `-Chat <名称>` | 要导出的会话名（`-List` 可查）；也接受会话 `username` |
| `-Start YYYY-MM-DD` | 起始日期（含）；区间导出会跳过全量对账 |
| `-End YYYY-MM-DD` | 结束日期（含） |
| `-Out <目录>` | 指定输出目录；建议放本地盘，避开同步盘 |
| `-ChunkDays N` | 抓取时间窗宽度，默认 `30` 天 |
| `-Limit N` | 单个时间窗条数上限，默认 `8000`；命中就自动二分重抓 |
| `-Media` | 解析图片 / 文件 / 链接的本地路径（不解密本体；语音本体已自动走转写） |
| `-ExportAudio` | 同时导出可播放原声至 `audio/*.ogg`（Ogg/Opus 24kbps，无 `libopus` 回退 `.wav`；与 `-NoVoice` 同用时跳过） |
| `-Html` | 额外生成零依赖离线 HTML 档案（支持搜索、类型筛选、配合 `-ExportAudio` 内嵌播放器） |
| `-SingleDoc` | 将完整性报告并入 `<会话>_聊天记录.md` 文末，不再单独写出 `integrity.md` |
| `-NoVoice` | 跳过语音离线转写（仅导出文本与元数据，极速模式） |
| `-Voice` | （现已默认开启）强制要求启用语音转写（缺依赖时报错退出，但文本仍已先保存） |
| `-VoiceBgThreshold N` | 待转写（未命中缓存）语音超过 `N` 条时自动转后台运行（默认 `100`） |
| `-VoiceForeground` | 强制前台同步等待全部语音转写完成 |
| `-VoiceBackground` | 强制把语音转写转入后台运行 |
| `-NoVoiceCache` | 忽略本地语音转写缓存，强制重新转写 |
| `-ClearVoiceCache` | 清理本地语音转写缓存（配合 `-Chat` 仅清该会话，不配合则清全部） |
| `-CleanTempDb` | 清理 `%TEMP%\wechat_cli_cache\` 中 `wechat-cli` 留下的解密临时库 |
| `-VoiceModel <名或路径>` | 指定 `faster-whisper` 模型名或本地目录（默认 `small`；GPU 可选 `large-v3-turbo`，老电脑可选 `base` / `tiny`） |
| `-VoiceDevice <模式>` | `auto`（默认，优先 CUDA，运行库缺失自动回退 CPU）/ `cpu` / `cuda` |
| `-VoiceLang <语言>` | 语言代码，默认 `zh`；传 `auto` 自动识别语种 |
| `-Redact` | 额外生成可分享的脱敏副本 `share_*` |
| `-ShiftDays N` | 在脱敏副本里把日期整体平移 N 天，隐藏真实日期 |
| `-MaskNames "名1,名2"` | 脱敏时额外打码的姓名/词语（逗号分隔，例如本人真名） |
| `-List` | 列出会话（默认前 100 个，群 / 人、最近一条时间） |
| `-All` | 与 `-List` 配合显示全部会话 |
| `-Check` | 环境自检（db_dir、密钥缓存、微信进程、会话数，路径已掩码） |
| `-Harden` | 收紧 `~/.wechat-cli` 目录权限（仅当前用户 + SYSTEM） |
| `-PurgeKeys` | 删除 `~/.wechat-cli/all_keys.json` 密钥缓存（与 `-Chat`/`-Check`/`-List` 同用时会在结束后执行；后台语音任务仍在运行时跳过并提醒） |
| `-KeepRaw` | 把原始消息行列表写到 `raw.json`（默认不落盘） |

常见组合：

```bat
:: 只要某半年，顺便解析媒体路径
wx-export.cmd -Chat "张三" -Start 2026-01-01 -End 2026-06-30 -Media

:: 要发给别人看的脱敏版（日期平移 30 天）
wx-export.cmd -Chat "张三" -Redact -ShiftDays 30

:: 超大群 / 高频会话
wx-export.cmd -Chat "群名" -Limit 20000 -ChunkDays 7
```

---

## 📄 输出文件

### `<会话>_聊天记录.json`

顶层字段（`schema: wxchat/1`）：

| 字段 | 含义 |
| --- | --- |
| `schema` / `chat` / `username` / `is_group` | 数据格式、会话标题、会话 ID、是否群聊 |
| `source` / `generated_at` | 数据来源说明、导出时间 |
| `range.start` / `range.end` | 实际覆盖的首尾时间 |
| `message_count` / `wechat_total` | 数据集条数、微信统计总数（对账用） |
| `types` / `senders` | 类型分布、发送方分布 |
| `media_failures` / `unparsed` / `unparsed_samples` | 媒体失败数、未解析行数与样例 |
| `windows` | 每个抓取窗口及其条数 |
| `voice_asr` | 语音离线转写汇总统计与状态（可选；如 `total`、`skipped_reason` 或后台状态） |
| `field_notes` | 字段含义的自描述 |
| `messages` | 消息数组（按下文排序，`i` 从 1 递增） |
| `partial` | 是否为区间导出 |

单条消息字段：

| 字段 | 含义 |
| --- | --- |
| `i` | 序号（从 1 开始） |
| `date` / `time` / `ts` | 日期（`YYYY-MM-DD`）、界面时间（精确到分钟）、排序用时间戳（`YYYY-MM-DD HH:MM:SS`） |
| `sender` | 原始发送方：`me` = 本人，其余为备注 / 昵称 |
| `role` | `me` / `other`（单聊对方）/ `member`（群成员）/ `system` |
| `type` | `text` `image` `sticker` `voice` `video` `file` `link` `location` `call` `miniprogram` `transfer` `redpacket` `card` `system` `recall` |
| `content` | 仅 `text` 有正文 |
| `raw` | 原始行（含类型前缀 / XML），用于核对；分享前务必丢弃 |
| `dur_s` | 语音时长（秒，可选） |
| `transcript` | 语音离线转写文本（已装语音依赖且未传 `-NoVoice` 时自动写入，分享前会被 `-Redact` 打码） |
| `voice_status` | 语音转写状态：`ok` / `empty` / `missing` / `failed` |
| `audio_file` | 可选原声音频相对路径（仅 `-ExportAudio` 时写入，`share_*` 会丢弃） |
| `media` | 本地媒体绝对路径（需 `-Media`，可选） |
| `mention` | 是否带 @ 提及（可选） |

### `<会话>_聊天记录.md`

按天分节的人读版：`**16:02 我**：…`，非文字消息折叠成 `[image]`、`[语音 3.2s]`、`[撤回了一条消息]` 等占位。

### `integrity.md`

- 数据集条数 vs 微信统计总数（`差额 = 总数 − 数据集条数`：`0` 为一致；为负需排查窗口边界重复或口径差异；为正需排查截断、早停、清理或未解析行）
- 区间导出提示、截断/早停告警、覆盖区间、未解析行、媒体失败数、语音转写统计与状态
- 类型分布 / 匿名发送方分布（`我 / 对方 / 成员A… / 系统`）/ 每月消息量
- 全部抓取窗口及每窗条数（含是否可能截断的备注）
- 超过 7 天的断档列表
- 已知局限（时间精度、媒体未解密、不做分析等）

### `share_聊天记录.json` / `share_聊天记录.md`（仅 `-Redact`）

`schema: wxchat-share/1`，每条包含 `i` / `ts` / `who` / `type` / `content`（可选 `dur_s`、`voice_status`、`transcript`）。
姓名替换、wxid 丢弃、本机路径/号码打码、URL 替换、`raw` 与 `audio_file` 丢弃。
注意：`-Redact` 生成的是独立的 `share_*` 副本，不会修改未脱敏的主 `.md` / `.html` / `.json`。

---

## ✅ 完整性对账

1. 打开 `integrity.md`，看「数据集条数」与「微信统计总数」以及是否有**截断/早停告警**。
2. 全量导出时差额为 `0` 且无告警即视为导全：
   - **差额为负**：说明抓到的条数多于微信统计，需核查窗口边界是否重复或两端口径是否不同。
   - **差额为正**：依次排查单窗达到 `-Limit` 截断、连续空窗（默认 24 个 ≈ 2 年）早停（可加 `-Start` 指定更早日期补抓）、是否用了 `-Start / -End`、会话首条时间边界、微信已清理旧消息、`未解析原始行` 是否大于 0（用 `-KeepRaw` 复跑比对格式）。
3. 看「超过 7 天的断档」是否符合你们的聊天习惯——符合就安心，不符合就单独补导那段时间。

---

## 🩺 常见问题

| 症状 | 处理 |
| --- | --- |
| 找不到 `wechat-cli` | `pip install -U wechat-cli`，确认 `where wechat-cli` 能定位；脚本也支持 `python -m wechat_cli` 兜底 |
| 会话查不到 / 导出空 | 用 `-List` 看微信里显示的准确标题：单聊可能是备注名也可能是昵称，群名带全名（含括号后缀） |
| 模糊匹配命中多个 | 按列出的候选用全名重新执行 |
| 密钥失效 / 升级微信后失败 | 打开并登录微信，执行 `wechat-cli init --force`，再 `wx-export.cmd -Check` |
| 反复提示「命中上限，二分」 | 调小 `-ChunkDays`（如 7）或调大 `-Limit`（如 20000） |
| 差额 > 0 | 见 `references/troubleshooting.md` 的「差额 > 0」一节 |
| 图片 / 语音 / 文件没有本体 | 本工具只导出记录与元数据；媒体本体留在微信 `msg\attach\...` 目录，未复制未解密 |
| 手工运行 `wechat-cli` 报 gbk 编码错误 | 先 `set PYTHONUTF8=1` 与 `set PYTHONIOENCODING=utf-8`；本 skill 的包装器已内置处理 |

更多排错细节见 [`references/troubleshooting.md`](references/troubleshooting.md)。

---

## 🤖 作为 Agent Skill 使用

将本目录放入 Agent 的 skills 目录后，直接用自然语言提需求即可，例如：

- 「把我和张三的聊天记录导出成文件」
- 「备份一下 XX 群最近半年的聊天记录」
- 「导出来一份能给别人看的脱敏版」

Agent 会按 `SKILL.md` 的流程执行：`-Check` → `-List` → `-Chat ...` → 读 `integrity.md` 汇报条数与差额。
`SKILL.md` 里写了隐私红线：终端只输出计数、不把正文贴进对话、对外一律用 `share_*`。

---

## 📁 仓库结构

```
wechat-export/
├─ SKILL.md                    # Agent Skill 主说明（何时用 / 三步流程 / 隐私红线 / 自检）
├─ README.md                   # 本文件
├─ LICENSE                     # MIT License
├─ .gitignore                  # 忽略 .venv、密钥、导出产物、音频与缓存
├─ .gitattributes              # 统一行尾（.cmd/.bat 使用 CRLF，其余 LF）
├─ setup.cmd                   # 一键创建独立 .venv 并安装锁版本依赖（--mirror / --gpu）
├─ requirements.txt            # 锁定 wechat-cli==0.2.4
├─ requirements-voice.txt      # silk-python + faster-whisper（预编译 wheel，无 ffmpeg）
├─ requirements-gpu.txt        # 可选 NVIDIA CUDA 12 运行库（nvidia-cublas-cu12/cudnn-cu12）
├─ wx-export.cmd               # Windows 入口：优先 .venv + UTF-8 包装
├─ CHANGELOG.md                # 版本变更记录
├─ scripts/
│  ├─ wxexport.py              # 主程序（先写文本再转语音、后台作业、HTML、脱敏与对账）
│  └─ voice_asr.py             # 语音提取、Ogg/Opus 原声导出、GPU 批处理与断点续传模块
├─ tests/
│  └─ test_smoke.py            # 纯合成冒烟测试（零真实聊天数据、零网络）
└─ references/
   └─ troubleshooting.md       # 排错手册
```

---

## ⚠️ 已知局限

- 仅支持 Windows + 微信 4.x 桌面版；macOS / Linux / 手机端未适配。
- 只导出记录与元数据：不解密图片/视频、不做内容分析；语音转文字已默认集成，首次需安装 `silk-python` 与 `faster-whisper` 并下载模型（未在电脑端加载的旧语音或无 `voicelength` 的空壳记录会记为 `missing`）。
- 时间精度为分钟（与微信库一致），同分钟内的消息顺序按抓取顺序。
- 依赖第三方 `wechat-cli`（已验证版本 `0.2.4`）；上游或微信大版本升级可能改变输出格式、数据库或密钥机制，届时需升级并重新验证。
- 单日消息数超过 `-Limit` 时不会再往下拆分（工具会发出告警并在 `integrity.md` 标记），超大群建议显式调大 `-Limit`。
- 未传 `-Start` 且仍少于微信统计时，默认连续 24 个空窗口（约 2 年）后会提前停止并告警；更早的断联会话请显式传 `-Start YYYY-MM-DD`。
- `-Redact` 是规则脱敏，不覆盖正文里的间接身份线索；正文里的本人真名需用 `-MaskNames` 手动传入；分享前请人工复核。

---

## 🙏 致谢

- 数据读取依赖 [`wechat-cli`](https://pypi.org/project/wechat-cli/)；本仓库只做导出编排、解析、对账与隐私包装。

## 📜 License

本项目采用 [MIT License](LICENSE)。

---

## 🛡️ 使用提醒与免责说明

本仓库仅提供基于公开 `wechat-cli` 的导出编排、格式转换、对账与脱敏工具，不包含数据库解密或逆向实现。请只导出你有权处理的个人聊天记录，并遵守相关法律法规与软件服务条款；因不当使用或分享未脱敏数据产生的风险由使用者自行承担。不要把 `~/.wechat-cli/all_keys.json`、`raw.json` 或未脱敏的 `*_聊天记录.json` 提交到 Git、网盘或公开对话里。
