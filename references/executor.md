# executor 层 · 契约与落点（2026-11-25）

**目录**：[一句话](#一句话) ｜ [四个函数](#四个函数) ｜ [事件形](#事件形) ｜ [六条不变量](#六条不变量) ｜ [三种实现](#三种实现) ｜ [resume-brief](#resume-brief) ｜ [接缝](#接缝) ｜ [验收](#验收)

## 一句话

把「在哪跑」与「怎么算过」分开：executor 只把命令送到执行机、把事件与结果原样回传；
卡、预算、超时、硬门、票决、回执仍归 `aurora.py`。local / ssh / deskfleet 是同一接口的三种实现。

**交付口径**：「提交」指进正本。result.md 的交付段只认两档——「已提交到分支，待 land」与「已提交到正本（landed）」；⛔ 不得把前者写成后者（2026-12-05 用户令，详见 card-fields.md「提交口径」）。

## 四个函数

```
spawn(card, command, cwd, timeout, env) -> handle
read(handle, since) -> [event]      # 增量、可重放、seq 单调无洞
collect(handle) -> result           # exit、artifacts、日志路径、耗时
kill(handle, reason)                # 中止；handle 与日志都留下
```

`card` 只读：executor ⛔ 不改 `allowed_paths`／`protected_paths`／`*_command`／预算／超时。
`env` 只放执行机要用的环境；凭据不出执行机。

## 事件形

```json
{"seq":12,"event_seq":12,"t":"2026-11-30T10:31:02Z","attempt":2,"kind":"test","exit":1,"name":"pytest -q","tail":"…","log":"…","task_id":"task-001","episode_id":3,"run_id":"run-001","launch_id":"launch-012","attempt_id":"attempt-012","decision_id":"decision-012","policy_version":"2026-11-30.1"}
```

- `seq` 由账本自己推，调用方不得自带（撞号就乱序）；`event_seq` 是同一编号的统一别名，必须与 `seq` 相等；`attempt` 指第几轮。
- `task_id／episode_id／run_id／launch_id／attempt_id／decision_id／policy_version／evidence_bundle_hash` 是统一身份坐标；旧账本不 backfill，部分身份保持显式 partial。
- 同 episode 的普通／等待签字续跑均保留逻辑 `run_id／episode_id／started_at`，生成新 `launch_id／attempt_id`；宿主签字绑定逻辑 run，不绑定某次进程 launch。
- `kind` 只认 `start`／`impl`／`fix`／`build`／`test`／`goal`／`review`／`panel`／`feedback`／`exit`，未知值直接拒。
- `tail` ≤4 KiB；完整日志落 `<task>/logs/<seq>-<kind>.log`，事件里只留路径与尾巴。
- ⛔ executor 不解析日志判断「通过没有」——那是硬门，aurora.py 侧判。

## 六条不变量

1. 不改卡：`collect` 时卡指纹必须与 `spawn` 相等（`card_fingerprint` 不计本地状态字段）。
2. 不自判通过：退出码原样回传，⛔ 把失败改写成成功（对应文林箧 F4「谎报」）。
3. 不提交、不 push：executor 里没有 git 写操作。
4. 不复用 worktree：一卡一树；清理只碰自己建的路径。
5. 失败必留 handle：超时／崩溃后仍读得到最后一个 `seq`。
6. 控制面消失不影响本地可读：事件与卡副本落执行机本地（配套判据库 §2.170 判据⑥）。

## 三种实现

| 实现 | spawn | read | 状态 |
|---|---|---|---|
| local | `subprocess`（与 `run_command` 同口径） | 读 `events.jsonl` | **已落**，主循环经 `record_stage_event` 记账 |
| ssh | `ssh <host> 'cd … && …'` | 阻塞后按 `since` 增量 | 未接（远端可用时再上） |
| deskfleet | 会话内起进程 | 订阅会话事件流 | 未接（缺账号/enrollment） |

## resume-brief

`stuck` 时 `write_receipt` 同时写 `<task>/resume-brief.json`，字段固定：
`task_id, attempts, failed_step, failing_test, last_event_seq, diff_path, budget_left, resume_cmd,
event_read_status, bad_event_lines`。
读不到的值留 `null`，⛔ 编一个 1 或 0 冒充。事件账有坏行时 `event_read_status=degraded` 并保留坏行数，
⛔ 不把「部分事件可读」写成「账本完整」，也不让一行坏数据抹掉其余可恢复事件。

### 已定决定栏（2026-12-01 补，外部互证：长程 harness 三篇）

上面那十个字段全是**机械状态**（停在哪、哪个测试红、还剩多少预算）。缺的是另一类东西：
**已经拍过、但不会留在 diff 里的决定**——为什么走这条实现路、哪条路已试过并排除、口径按哪一方定、
哪个坑踩过不许再踩。这类东西在 diff 里看不见，在 `failing_test` 里也看不见，**换一个会话就整批丢失**。

外部机制（三篇同向）：长程任务靠「压缩已有上下文」只保住**连续性**，保不住**决定**——压缩是就地摘要，
摘要会丢「当时为什么这么定」；真正跨会话的是**结构化交接件**，且交接件里必须钉住「已定决定」与
「准确文件路径」，否则新会话只能靠猜，猜错就重做已经做完的判断。

⇒ `resume-brief.json` 增一栏 `settled_decisions`，每条三件：

| 字段 | 填什么 | 反例 |
|---|---|---|
| `what` | 定了什么（一句话，可判） | 「按最佳实践」——不可判 |
| `why` | 凭什么定的（判据编号／实测读数／用户原话） | 「觉得这样好」 |
| `rejected` | 同时被排除的选项与排除理由 | 空着——那等于没排除过，下一轮会重新试 |

**判据**：

1. 一张卡只要发生过「二选一且已拍」，续跑前 `settled_decisions` 必须非空；空数组要能说清「本轮确实没有分叉」。
2. 恢复时**先读这一栏再动手**：已定决定不重新论证，除非新证据推翻它——推翻要在 `why` 里补新读数，
   ⛔ 静默改口（改口不留痕＝下一轮又把旧路试一遍）。
3. 与 `forks.md` 的关系：`forks` 记的是**还没拍**的分叉树与默认臂；本栏记的是**已经拍完**的决定。
   一棵树 `close` 后，选中的臂连同理由落进本栏，⛔ 两处各写一份口径。
4. 本栏是**交接件**，不是裁决：⛔ 不进 `ready` 合取，⛔ 不替代 build／test／review／宿主签字。
   它只防「新会话把已定的重开一遍」，不防「决定本身是错的」——后者归评审席。

外层中断且无正常 receipt 时，恢复只写 `evidence/resume_plan.json`：保留 task／episode／逻辑 run，生成新 launch／attempt，列出可复用的已验证实现与 prior build／test；`must_rerun` 固定为 `build／test／goal／review／host_signature`。恢复计划不是成功 receipt，任何闸门都不得因恢复而豁免。

## resume 最小权限（A·#5，2026-11-28）

恢复一趟卡只做三件最小的事：**接着上次停的地方跑**、`resume-brief.json` 里该读的读回来、把新结果落回同一张卡。
明文写清恢复时⛔ 不做的三件：

1. **不新增彩蛋**——语气层是显示层，恢复不写新句、不改槽位、不提高出现率；
2. **不重问角色**——船员按卡上／全局既有配置走，恢复不是重新选角的借口；
3. **不新建 task_id 掩盖未完成卡**——同一张卡同一个 id 续跑，`attempts`／`loop` 接着记；换个 id 等于把没做完的事藏起来。

`--rework` 是显式丢弃 worktree 重来，与这里的最小恢复分开；⛔ 不拿它当默认续跑。

## 接缝

- 状态机不变（`pending → running → ready_to_commit / stuck`）；executor 只供事件与结果。
- `save_task` 落终态时补一条 `exit` 事件；`run_stage_command` 每跑一段补一条阶段事件。
- 事件账本是**旁路**：写失败只记 `event log failed`，⛔ 顶掉裁决。
- build／test／goal／评审／panel／feedback 命令中的主仓绝对路径统一改指当前 worktree；实现器仍读主仓任务真源，⛔ 把「验主仓旧脚本」冒充「验本轮改动」。

## 评审事实与恢复身份

- `goal_check` 后、任何评审票前生成 `evidence/result.draft.md`，内嵌 `AURORA_MACHINE_FACTS`；最终 `result.md` 仍在评审后落定。
- 评审桥优先读当前机器事实；旧 result／receipt／verdict／votes／宿主签字／ledger 不混入证据，日志只取当前 run。验收条款完整优先，目标互学账全文优先；百万级来源账用带哈希、分区、读取状态、缺项与采纳 ID 的结构摘要，并明确不是逐行正文。
- 评审停因分 `waiting_host_signature`／`reviewer_unavailable`／`review_invalid`／`substantive_fail`；`review_failure` 只保留真实实质 fail，`review_block` 承载全部阻塞事实。只有有效实质 fail 触发修复。
- 证据指纹与提示契约完全一致时，`review` 复用 `acceptance_review` 票；两阶段独立记账，复用票不重复计费。
- 宿主签字绑定 `task_id/run_id/episode`。同 episode 的普通／等待签字 `--resume` 沿用逻辑 run／started_at 并刷新 launch／attempt；只在上一轮实现／build／test 已过且工作树未变时复用实现，build／test／goal／评审／宿主签字仍重跑，不新增实现或修复预算。

## 验收

```bash
python3 scripts/executor.py --self-test     # E1–E11，含改卡必红、超时留 handle
python3 scripts/selftest.py                 # 主流程回归（现 483/483）
```

两臂同卡的做法见 `_素材-20261125-DeskFleet两臂/`：同一张只读卡在 local 与第二实现各跑一次，
比对 `state`／`attempts`／`tests.exit`／`changed_files`；再让 `test_command` 必失败，两臂都须停 `stuck` 且 resume-brief 齐。
