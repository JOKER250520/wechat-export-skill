# 排错手册

按症状查。先跑 `wx-export.cmd -Check`，它把 db_dir、密钥缓存年龄、微信进程、会话数一次列清。

## 找不到 wechat-cli

```
找不到 wechat-cli：pip install -U wechat-cli
```

```bat
pip install -U wechat-cli
where wechat-cli
```

装到非默认 Python 时，脚本会用 `python -m wechat_cli` 兜底；若 `python` 不在 PATH，
把 `wx-export.cmd` 里的 `python` 换成绝对路径（如 `C:\Python313\python.exe`）。

已验证配合 `wechat-cli 0.2.4`；升级后若出现字段或格式报错，先跑 `-Check` 并对照 `integrity.md` 的 `未解析原始行`。

## sessions / history 返回空、exit 1

**最典型：会话名不对。** wechat-cli 对不存在的会话是静默失败（无输出、exit 1），
所以必须先 `-List` 拿准确名字。注意用的是**微信里显示的会话标题**：

- 单聊常是备注名（例如 `张三-技术部`），也可能是昵称；两者不一致时先 `-List` 看。
- 群聊要带全名，含括号后缀（例如 `XX读书分享群（禁言）`）。
- 模糊匹配命中多个时脚本会列出候选并退出，写全名再跑。

## UnicodeEncodeError: 'gbk' codec can't encode character

症状：手工调 `wechat-cli sessions --format json` 直接崩在 `json.dump`，字符像 `❤`。

原因：中文 Windows 下 Python stdout 是 GBK，微信用了 GBK 编不出的字符。

本 skill 已内置规避（子进程设 `PYTHONUTF8=1`/`PYTHONIOENCODING=utf-8`，再按 UTF-8
解码 bytes），不需要额外处理。手工调用时要自己加：

```bat
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
wechat-cli sessions --format json
```

## 密钥失效 / 微信升级后导不出来

症状：`-Check` 显示密钥缓存很旧，或 history 报解密失败。

```bat
:: 保持微信已登录并运行，然后
wechat-cli init --force
wx-export.cmd -Check
```

密钥缓存在 `%USERPROFILE%\.wechat-cli\all_keys.json`。微信**未运行**时仍能导出，
前提是这个缓存有效（实测可行）；但 `init` 必须在微信运行时做。

## 反复「命中上限，二分」

说明某时间窗内消息数 ≥ `-Limit`。两种调法：

```bat
wx-export.cmd -Chat "群名" -ChunkDays 7 -Limit 20000
```

窗口越窄、上限越高，查询次数越少。二分深度上限 12 层（约 1 天粒度），到顶或单日仍 ≥ `-Limit` 时会打告警并在 `integrity.md` 标记「可能截断」。

## 差额 > 0（数据集比微信统计少）

按概率排查：

1. **用了 `-Start/-End`**：脚本会跳过全量对账，差额无意义。
2. **出现截断或早停告警**：单窗达到 `-Limit` 请调大 `-Limit`；连续 24 个空窗口（默认约 2 年）提前停止时，若确有更早断联的历史记录，加 `-Start YYYY-MM-DD` 补抓。
3. **会话首条边界**：起点窗口的端点可能漏掉更早的 1 条，属正常。
4. **微信已清理的旧消息**：`stats.total` 统计的是库里还在的，两边口径本就可能不同。
5. **未解析原始行**：看 `integrity.md` 的 `未解析原始行`；>0 时用 `-KeepRaw` 复跑，
   比对 `raw.json` 的格式（常见是系统 XML、超长昵称、非标准时间戳）。解析器已覆盖
   `[系统] ...`、`发送者: 正文`、以及任意时间戳开头的兜底三种形态。

若差额为**负数**（数据集条数 > 微信统计），需排查窗口边界是否重复抓取或 `wechat-cli` 两端口径差异。

## 图片/语音/文件没有本体

`-Media` 只解析出本地路径（`msg\attach\<hash>\<YYYY-MM>\Img\<hash>_t.dat`），
**不解密**。`.dat` 是加壳文件：V2 头 `070856320807` 用 AES-128-ECB + 单字节 XOR，
V1 用固定 key `cfcd208495d565ef` + `0x88`，密钥要另取。导出记录不需要动它。

## 输出目录权限 / 位置

- 默认 `%USERPROFILE%\wx-export\`，创建后 `icacls /inheritance:r` 只留当前用户 + SYSTEM。
- `-Out` 指定目录时别选 OneDrive 同步的 Documents/桌面，否则文件会被传到云端。
- 上级目录若本身是共享 ACL，子目录已收紧但仍建议放到本地盘。
- 若在 `protect_dir` 处报 `UnicodeDecodeError: 'utf-8' codec can't decode byte 0xd1`
  或 `'NoneType' object has no attribute 'lower'`：是 `PYTHONUTF8=1` 下 `text=True`
  按 UTF-8 解 `icacls` 的 GBK 输出所致。现版脚本改为取 bytes 后按 `mbcs` 解码并
  对空输出兜底，不再复现。

## ExecutionPolicy 禁止运行脚本

本 skill 是 `.cmd` 包 `python`，不走 PowerShell 脚本执行，不受 ExecutionPolicy 限制。
若自己改回 `.ps1` 版本，用 `powershell -NoProfile -ExecutionPolicy Bypass -File xxx.ps1`，
并注意 **PowerShell 5.1 读无 BOM 的 UTF-8 脚本会乱码**（需存成 UTF-8 with BOM）。

## 语音转写相关问题

- **未安装可选依赖**：默认导出遇到语音时不会崩溃，会先保存完整文本并提示安装。推荐直接跑 `setup.cmd --mirror` 在独立 `.venv` 中装齐全部依赖（避免污染全局 Python，且锁定 `wechat-cli==0.2.4`）。若手动安装：`pip install -r requirements.txt -r requirements-voice.txt`。
- **想导文字 + 可直接点开听的原声**：加 `-ExportAudio -Html`，会在导出目录下生成 `audio/*.ogg`（Ogg/Opus 24kbps，比 WAV 小约 9 倍）和零依赖离线网页 `<会话>_聊天记录.html`（支持搜索、筛选和内嵌播放器）。
- **语音太多怕卡死超时**：待转写语音 >100 条时默认自动转入后台进程，主命令几秒返回并打印 `voice_status.json` 进度文件与 `voice_job.log` 路径；期间每 20 条自动保存增量缓存、每 200 条或每 60 秒（以及结束/中断/失败时）回写合并文档，中途中断重跑同一条命令即可断点续传。想强行等它跑完可加 `-VoiceForeground`。
- **用完清理临时解密数据库**：`wechat-cli` 自身会在 `%TEMP%\wechat_cli_cache\` 保留解密临时 SQLite 库，运行 `wx-export.cmd -CleanTempDb` 即可一键清理。
- **只想导文字、不想等语音转写**：加 `-NoVoice` 即可极速完成文本导出。
- **下载模型超时/慢**：设置 `set HF_ENDPOINT=https://hf-mirror.com` 后重试，或下载模型目录后传 `-VoiceModel D:\models\faster-whisper-small`。
- **有 NVIDIA 显卡却回退 CPU**：`faster-whisper` / CTranslate2 在 Windows 上使用 CUDA 12 需要 `cublas`/`cudnn` DLL；脚本在 `auto` 模式下会自动回退到 CPU `int8` 保证不崩溃。如需启用 GPU 加速（并自动启用 `BatchedInferencePipeline` 批处理），推荐运行 `setup.cmd --gpu`（或 `pip install -r requirements-gpu.txt`）。
- **中途中断或增量再导**：语音转写默认每 20 条自动落盘到本地缓存（`%USERPROFILE%\wx-export\_cache\`，哈希文件名、已收紧 ACL），重跑同一条命令会自动跳过已转写语音；要强制重跑用 `-NoVoiceCache`，要删缓存用 `-ClearVoiceCache`。
- **音频命中小于语音总数 / 存在 `missing`**：
  - 确认 `~/.wechat-cli/all_keys.json` 中包含 `message\media_*.db`（`-Check` 可直接查看数量，必要时打开微信运行 `wechat-cli init --force`）。
  - 电脑端未下载/未点开过的旧语音，以及无 `voicelength` 属性的空壳 `<msg>` 记录，本地 `media_*.db` 中没有音频本体；脚本会优先把真实音频精准配给带 `voicelength` 的消息，避免错位。
- **想对已导出的 JSON 单独补转写**：可直接跑
  `python scripts\voice_asr.py "路径\xxx_聊天记录.json" --model small --device auto --lang zh`（若需对外分享，请再跑脱敏）。

## 想换路线（wechat-cli 暂时不可用时）

本仓库只做 `wechat-cli` 的导出编排与脱敏，不包含数据库解密实现。若 `wechat-cli` 因微信大版本升级暂不可用：

- 优先关注 `wechat-cli` 上游更新，确认兼容性后再 `pip install -U wechat-cli` 与 `wechat-cli init --force`。
- 若需临时备份，可改用其他合规的本地导出或系统级备份方案，不要盲目把聊天记录交给未经审查的第三方脚本。
