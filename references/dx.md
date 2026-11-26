# DX 档与退出码（2026-11-24）

本页记的是「第一次用会不会撞墙」那一批改动，**是历史账，不是操作手册**。
跑卡只需要记两件：退出码表（下面第二节，天天要用）、以及 `aurora --version` 能查版本。

⛔ 本页不改任何裁决逻辑；七条全是对着实测出来的新手坑改的。

## DX 档（2026-11-24）

上一档解决「能不能跑完」，这一档解决「第一次用会不会撞墙」。七条全是对着实测出来的新手坑改的，
⛔ 不动任何裁决逻辑。

| 以前的坑 | 现在 |
|---|---|
| `tasks.example.json` 里 `implement_command`／`build_command`／`test_command` 全是 `null`，照抄第一次就被预检拒 | 换成能直接跑到 `ready_to_commit` 的演示卡，卡里注明「这是演示」 |
| `aurora.py`／`selftest.py` 裸 `import fcntl`，Windows 上连 `--help` 都跑不出来 | 新增 `scripts/filelock.py`：POSIX 走 `fcntl.flock`，Windows 走 `msvcrt.locking`，零依赖 |
| `status` 把 `task.json` 原样 dump，几十行字段 | 默认人读摘要（跑到哪／卡在哪／下一步敲什么），`--json` 才吐原始 |
| 没有 `--json`，退出码只有 0/2/3 | 全局与子命令都认 `--json`；退出码细分见下表 |
| `task not found` 就四个字 | `AuroraError` 自带 `fix`：打错 id 列出可选 id，没 init 指向 init |
| 标准改过要人记着补 `--rework` | `--resume` 自己判断，标准变了自动重来；`--rework` 降级为「强制重来」 |
| `setup.py` 20 个参数平铺，航海隐喻与真名混着 | 分三组（常用／进阶／三个角色），真名做主名、航海名做别名 |
| 每次都要敲 `python3 /长/路径/aurora.py --repo .` | `sh scripts/install-cli.sh` 装全局 `aurora`，之后 `aurora status` |
| 没有 `--version`，不知道自己装的哪版 | `aurora --version` |
| `status` 必须给 `--task`，想知道有几张卡得先 `ls` | 不给 `--task` 就列出所有卡的一行摘要 |
| resume 一律重跑实现器，评审挂了也再烧一遍模型 | 上一轮实现/build/test 都过、只卡评审时跳过实现器；worktree 被改过就不跳 |
| commit 前想看改动得自己 `cd` 进 worktree 再 `git diff` | `diff --task <id>`，`--patch` 看完整 diff |
| 日志只有「时间戳 中文」，耗时和重试得人肉算 | `loop.jsonl` 每行一条 JSON，attempt 事件带各阶段耗时；`loop.log` 格式不变 |

### 退出码

| 码 | 含义 |
|---|---|
| `0` | 成功（`ready_to_commit`／`committed`／查询类命令正常返回） |
| `2` | 通用失败（未细分的错误） |
| `3` | 需人工签字（`commit` 缺 `--yes` 或非交互终端） |
| `4` | 预检拒（卡本身不成立，还没花钱） |
| `5` | 重试用尽（测试红／评审红／目标未达成） |
| `6` | 越界（改动越过 `allowed_paths`／`protected_paths`） |
| `7` | 并发冲突（同一张卡已有 run 在跑） |
| `8` | 状态门拒（当前状态不允许这个动作） |
| `9` | 验收标准变更（`--resume` 时标准被改过） |

⛔ 没动的：worktree 约束、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。
