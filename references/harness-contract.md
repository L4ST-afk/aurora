# harness 接入契约（只读对照卷）

> 2026-11-28，aurora-refit-p1 A·B7 落档。把散在 `references/first-run.md` 的接入差异收敛成一份只读对照卷。
> ⛔ 本卷不改配置、不装包、不联网；核心能力（跑卡／自检／状态／语气层）在任何环境都跑得动。

## 三层：核心零依赖 → 增强可选探测 → 降级透明

1. **核心**：`aurora.py` 自检、跑卡、状态、语气层只依赖 Python 3 与 Git。拷过去就能用，⛔ 不因缺任何 harness／字体／终端能力而报错。
2. **增强**：检测到可选依赖（某 harness CLI、字体、终端能力）时启用更丰富的渲染／自动探测。探测走轻量 `try-detect`，⛔ 不装包、不联网、不改配置。
3. **降级**：检测不到就静默退回无依赖版本，只在 `aurora doctor` 里记一行「增强未启用：缺 X」。⛔ 不报错、不打断、不反复提示。

增强与降级两条路径**同一套真值**：增强版不得伪造核心版没有的数字或状态。语气层在两条路径下都是显示层，⛔ 不进裁决。

## stdout／stderr 差异

| harness | stdout | stderr | 天明渡的读法 |
|---|---|---|---|
| 本机终端 | 人读的日志镜像（默认开） | 始终有日志 | 两路都能看；`AURORA_LOG_STDOUT=0` 只关镜像，stderr 照旧 |
| GUI harness | 需要 stdout 镜像才看得见日志 | 常被界面吞掉 | `doctor` 检查 `AURORA_LOG_STDOUT`：关了给 fix |
| `--json` | 机器读的 JSON，⛔ 不混日志 | 日志照旧 | 自动关镜像；`--quiet` 显式关 |

## 豆包档位

豆包 CLI 没有 `--model`，「一席一模型」靠 App 里的模型档位（Kimi K3.1 Pro／DeepSeek V4.1 Flash／Qwen 4 Max／自动），
一个会话一个模型 ⇒ 「每席开一个会话」而不是命令行选模型。评审席必须能读本机 worktree：电脑版 App＋「本地电脑」档位＋全部允许。
回执不带 provider/modelId ⇒ `landing_unverifiable`：放行记账，不冒充核过。详见 `references/doubao-mode.md`。

## 通用 CLI 宿主 不带模型身份

通用 CLI 宿主 的回执不写 provider/modelId，探活标 `landing_unverifiable`：放行但记账，⛔ 不当不可用废掉席位，⛔ 不冒充核过。
模型声明仍写在角色命令里；`crew show` 打印生效配置时先 `redact_command` 抹掉命令里的凭据。

## 探活失败给修法（A·B3）

两级探活失败不再只报「不可用」：`crew.py` 的 `PROBE_FIX` 按原因给具体修法——
模型回退提示换 `--model` 声明；`landing_unverifiable` 解释「放行记账」；豆包评审席读不到 worktree 给三步；
可执行文件缺失／超时也各有 fix。⛔ 只给文本，不改任何判定。

## 体检入口

`aurora doctor`（只读）查五件：四席可用性（浅探活）、路径可写、演示卡可跑、**在航自洽**、当前 harness 日志通道。

**在航自洽（2026-12-02 加，61201PC 实测）**：state 停在 `planning／implementing／testing／fixing／reviewing`，
但 `run` 进程已退、回执已写终态 ⇒ 报「僵尸在航」并给归位命令。现场是 `implementer: host` 的交接单在循环内
校验失败：旧版先 `save_task(..., "implementing")` 再裸 `return 3`，进程退了、`.lock` 释放了，state 却永久停在
「正在跑实现器」，`status` 于是说「等这一轮跑完」——排船的人以为航道被占。容量层按进程判活早已不计航道，
但**人读的状态**还在说谎，所以这条闸查三者自洽。⛔ 只报不改：归位是写操作，doctor 声明只读。
每条问题都带 `fix:`；⛔ 不改配置、不收集凭据、不装包、不联网。`--quiet` 首屏只出 1 行状态＋≤3 个下一步选项，
细节进 `.aurora/FIRST_RUN.md`；`--json` 无条件安静。
