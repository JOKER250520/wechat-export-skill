# wechat-export · 微信聊天记录导出 Skill

> 一条命令，把某个微信会话（单聊 / 群聊）的全部消息导出成结构化 JSON、可读 Markdown 和一份可核对的完整性报告。
> 调用本地 `wechat-cli` 读取数据库，导出全程离线；终端不输出聊天正文与原始行，内容只落在你自己的文件里。

`wechat-export` 是基于 [`wechat-cli`](https://pypi.org/project/wechat-cli/) 的**导出编排、解析、对账、脱敏与 Agent Skill 包装层**（本仓库不包含数据库解密或逆向实现）。
它只负责「把记录导出来」，内容分析、语音转文字、图片解密交给别的工具。

---

## ✨ 特性

- **一条命令导出**：`wx-export.cmd -Chat "会话名"`，默认抓完整会话，也支持 `-Start / -End` 按日期区间导出。
- **自动处理大历史**：按时间窗倒序抓取（默认 30 天 / 窗），命中单窗条数上限时自动二分重抓，尽量不漏消息。
- **结构化数据**：统一 `wxchat/1` schema，逐条包含时间、发送方、角色、类型、文本、原始行，下游可直接消费。
- **可核对的完整性报告**：导出条数 vs 微信统计总数、类型分布、匿名发送方分布、每月消息量、抓取窗口、超过 7 天的断档、截断与早停告警、未解析行计数。
- **消息类型覆盖**：`text` `image` `sticker` `voice` `video` `file` `link` `location` `call` `miniprogram` `transfer` `redpacket` `system` `recall`；语音附带时长，`-Media` 附带本地媒体路径，撤回消息按系统标记识别，尽量不误伤普通聊天。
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
| 密钥缓存 | `~/.wechat-cli/all_keys.json` 可用 `-Harden` 收紧目录权限、导出完用 `-PurgeKeys` 删除。 |

> 说明：`-Redact` 是按姓名列表 + 正则做的脱敏，能去掉直接标识，但正文里的地址、独特事件、金额等仍可能让人推断出身份，「脱敏」不等于「匿名化」。公开分享前请自己过一遍，并尽量只分享 `share_*` 文件，不发未脱敏的 JSON / Markdown。

---

## 🖥️ 环境要求

- **Windows 10 / 11**（当前只适配 Windows；依赖 `icacls`、`tasklist` 和 `.cmd` 包装器）
- **微信 4.x 桌面版**，在本机登录过一次（进程名 `Weixin.exe`）
- **Python 3.9+**（仅使用标准库，无需额外 pip 依赖；已在 `Python 3.13` 验证）
- **wechat-cli**：`pip install -U wechat-cli`（已验证版本：`0.2.4`）
- 首次取密钥时微信需要保持运行：`wechat-cli init`（已缓存密钥后，微信不运行也能离线导出）

---

## 📦 安装

```bat
:: 1) 安装依赖
pip install -U wechat-cli

:: 2) 把本目录放到 Agent 的 skills 目录（示例）
::    ~/.agents/skills/wechat-export/
::    或者直接 git clone 后手动拷贝
git clone https://github.com/JOKER250520/wechat-export-skill.git wechat-export
xcopy /E /I wechat-export "%USERPROFILE%\.agents\skills\wechat-export"

:: 3) 自检
wx-export.cmd -Check
```

`wx-export.cmd` 会自动切 UTF-8 代码页并设置 `PYTHONUTF8` / `PYTHONIOENCODING`，避免中文 Windows 下 `❤` 等字符触发 GBK 编码错误。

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
└─ integrity.md            # 完整性报告（只有计数，可以直接给别人看）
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
| `-Media` | 解析图片 / 语音 / 视频 / 文件的本地路径（不解密本体） |
| `-Redact` | 额外生成可分享的脱敏副本 `share_*` |
| `-ShiftDays N` | 在脱敏副本里把日期整体平移 N 天，隐藏真实日期 |
| `-MaskNames "名1,名2"` | 脱敏时额外打码的姓名/词语（逗号分隔，例如本人真名） |
| `-List` | 列出会话（默认前 100 个，群 / 人、最近一条时间） |
| `-All` | 与 `-List` 配合显示全部会话 |
| `-Check` | 环境自检（db_dir、密钥缓存、微信进程、会话数，路径已掩码） |
| `-Harden` | 收紧 `~/.wechat-cli` 目录权限（仅当前用户 + SYSTEM） |
| `-PurgeKeys` | 删除 `~/.wechat-cli/all_keys.json` 密钥缓存 |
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
| `type` | `text` `image` `sticker` `voice` `video` `file` `link` `location` `call` `miniprogram` `transfer` `redpacket` `system` `recall` |
| `content` | 仅 `text` 有正文 |
| `raw` | 原始行（含类型前缀 / XML），用于核对；分享前务必丢弃 |
| `dur_s` | 语音时长（秒，可选） |
| `media` | 本地媒体绝对路径（需 `-Media`，可选） |
| `mention` | 是否带 @ 提及（可选） |

### `<会话>_聊天记录.md`

按天分节的人读版：`**16:02 我**：…`，非文字消息折叠成 `[image]`、`[语音 3.2s]`、`[撤回了一条消息]` 等占位。

### `integrity.md`

- 数据集条数 vs 微信统计总数（`差额 = 总数 − 数据集条数`：`0` 为一致；为负需排查窗口边界重复或口径差异；为正需排查截断、早停、清理或未解析行）
- 区间导出提示、截断/早停告警、覆盖区间、未解析行、媒体失败数
- 类型分布 / 匿名发送方分布（`我 / 对方 / 成员A… / 系统`）/ 每月消息量
- 全部抓取窗口及每窗条数（含是否可能截断的备注）
- 超过 7 天的断档列表
- 已知局限（时间精度、媒体未解密、不做分析等）

### `share_聊天记录.json` / `share_聊天记录.md`（仅 `-Redact`）

`schema: wxchat-share/1`，每条只有 `i` / `ts` / `who` / `type` / `content`（可选 `dur_s`）。
姓名替换、wxid 丢弃、号码打码、URL 替换、`raw` 丢弃。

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
├─ .gitignore                  # 忽略密钥、导出产物与 Python 缓存
├─ wx-export.cmd               # Windows 入口：UTF-8 包装 + 调用 Python
├─ scripts/
│  └─ wxexport.py              # 主程序（纯标准库）
└─ references/
   └─ troubleshooting.md       # 排错手册
```

---

## ⚠️ 已知局限

- 仅支持 Windows + 微信 4.x 桌面版；macOS / Linux / 手机端未适配。
- 只导出记录与元数据：不转写语音、不解密图片视频、不做内容分析。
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
