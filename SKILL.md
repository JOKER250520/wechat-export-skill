---
name: wechat-export
description: 从本机微信导出聊天记录（结构化 JSON + 可读 Markdown + 完整性报告），本地直读数据库、全程离线、不联网不上传。用于「导出微信聊天记录」「备份和某人的聊天记录」「把聊天记录整理成文件再说」。只做导出，不做内容分析、不做语音转文字。
---

# 微信聊天记录导出

一条命令把某个会话（单聊或群）的全部消息导成可核对的文件。走 wechat-cli 直读本地
SQLCipher 库，**不抓屏、不 OCR、不联网**。导出后原始正文只留在文件里，终端与报告
只出现计数。

## 何时用

- 要备份/归档某人的聊天、要按日期检索、要拿聊天记录做后续处理（分析交给别的 skill）。
- 想确认「到底导全了没有」——每个导出都带对账与断档报告。

## 何时不用

- 只想看某个人的资料/朋友圈 → 不归这里。
- 想导出语音文字、解密图片视频 → 本 skill 只导记录与元数据，媒体本体留在微信目录。
- 手机微信、非 Windows 机器、Mac/Wine → 换别的方案。

## 前置（一次性，约 1 分钟）

1. `pip install -U wechat-cli`（已验证配合 `wechat-cli 0.2.4`，升级后先跑 `-Check`）。
2. 电脑微信（Weixin 4.x）**登录过一次**。首次取密钥需要微信在运行：
   `wechat-cli init`（已缓存过密钥则可离线导出）。
3. 运行 `wx-export.cmd -Check` 确认 db_dir、密钥缓存、会话数都正常。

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
| 附带媒体路径 | `... -Chat "张三" -Media` |
| 要能分享的副本 | `... -Chat "张三" -Redact`（可加 `-ShiftDays 30` 平移日期、`-MaskNames "本人真名,同事名"` 补打码） |
| 大群/高频会话 | `... -Chat "群名" -Limit 5000 -ChunkDays 14` |
| 收紧密钥目录 | `wx-export.cmd -Harden` |
| 用完删密钥缓存 | `wx-export.cmd -PurgeKeys` |

`-Limit` 是单个时间窗的条数上限，命中就自动二分重抓；`-ChunkDays` 是时间窗宽度。
导全了却报「命中上限」在反复二分，就调小 `-ChunkDays`。

## 产出

| 文件 | 内容 |
| --- | --- |
| `<会话>_聊天记录.json` | 结构化数据集，`schema: wxchat/1`，逐条 `ts/sender/role/type/content/raw` |
| `<会话>_聊天记录.md` | 人读版，按天分节，`**16:02 我**：…` |
| `integrity.md` | 类型/匿名发送方/每月分布、抓取窗口、>7 天断档、对账差额、截断与早停告警、局限说明 |
| `share_*` | 仅 `-Redact` 时生成：姓名→我/对方/成员A、wxid→丢弃、号码打码、`raw` 丢弃 |

`type` 取值：`text image sticker voice video file link location call miniprogram
transfer redpacket system recall`。只有 `text` 有 `content`，其余看类型 + `media`/`dur_s`。

## 隐私红线（每次都要守）

1. **终端不输出聊天正文与原始行**。不要把 `content`、`raw`、`wxid` 打印到屏幕或贴进对话（`-List` 和导出状态行仅按需显示会话标题）。
2. **不上传、不贴聊天记录**。要给别人看或给模型读，先 `-Redact`（正文里若含本人真名请加 `-MaskNames`），只发 `share_*`。
3. **输出目录不进 git、不进同步盘**。默认目录已避开；`-Out` 自己指定时别选 OneDrive/Documents。
4. `.wechat-cli\all_keys.json` 是密钥材料：别拷走、别提交，导出完可 `-PurgeKeys` 删除，
   `-Harden` 可把该目录收紧到仅当前用户。
5. 原始消息行列表默认**不落盘**（要调试才加 `-KeepRaw`）。
6. 仅导出你有权处理的聊天记录；本 skill 只做 `wechat-cli` 编排与脱敏，不含数据库解密实现。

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
wx-export.cmd -Check
:: 把起止日期换成该会话近期有消息的区间
wx-export.cmd -Chat "文件传输助手" -Start 2026-01-01 -End 2026-01-10
```

期望：`-Check` 显示会话数 >0；导出条数与区间实际消息一致、`integrity.md` 无未解析行且无真实姓名、
`-Redact` 后 `share_*` 里搜不到任何真实姓名或 `wxid_`。
