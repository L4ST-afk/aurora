# executor 层 · 契约与落点（2026-11-25）

**目录**：[一句话](#一句话) ｜ [四个函数](#四个函数) ｜ [事件形](#事件形) ｜ [六条不变量](#六条不变量) ｜ [三种实现](#三种实现) ｜ [resume-brief](#resume-brief) ｜ [接缝](#接缝) ｜ [验收](#验收)

## 一句话

把「在哪跑」与「怎么算过」分开：executor 只把命令送到执行机、把事件与结果原样回传；
卡、预算、超时、硬门、票决、回执仍归 `aurora.py`。local / ssh / deskfleet 是同一接口的三种实现。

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
{"seq":12,"t":"2026-11-25T10:31:02+08:00","attempt":2,"kind":"test","exit":1,"name":"pytest -q","tail":"…","log":"…"}
```

- `seq` 由账本自己推，调用方不得自带（撞号就乱序）；`attempt` 指第几轮。
- `kind` 只认 `start`／`impl`／`build`／`test`／`goal`／`review`／`exit`，未知值直接拒。
- `tail` ≤4 KiB；完整日志落 `<task>/logs/<seq>-<kind>.log`，事件里只留路径与尾巴。
- ⛔ executor 不解析日志判断「通过没有」——那是硬门，aurora.py 侧判。

## 六条不变量

1. 不改卡：`collect` 时卡指纹必须与 `spawn` 相等（`card_fingerprint` 不计本地状态字段）。
2. 不自判通过：退出码原样回传，⛔ 把失败改写成成功（对应文林箧 F4「谎报」）。
3. 不提交、不 push：executor 里没有 git 写操作。
4. 不复用 worktree：一卡一树；清理只碰自己建的路径。
5. 失败必留 handle：超时／崩溃后仍读得到最后一个 `seq`。
6. 控制面消失不影响本地可读：事件与卡副本落执行机本地（禅院塔 §2.170 判据⑥）。

## 三种实现

| 实现 | spawn | read | 状态 |
|---|---|---|---|
| local | `subprocess`（与 `run_command` 同口径） | 读 `events.jsonl` | **已落**，主循环经 `record_stage_event` 记账 |
| ssh | `ssh <host> 'cd … && …'` | 阻塞后按 `since` 增量 | 未接（远端可用时再上） |
| deskfleet | 会话内起进程 | 订阅会话事件流 | 未接（缺账号/enrollment） |

## resume-brief

`stuck` 时 `write_receipt` 同时写 `<task>/resume-brief.json`，字段固定：
`task_id, attempts, failed_step, failing_test, last_event_seq, diff_path, budget_left, resume_cmd`。
读不到的值留 `null`，⛔ 编一个 1 或 0 冒充。

## 接缝

- 状态机不变（`pending → running → ready_to_commit / stuck`）；executor 只供事件与结果。
- `save_task` 落终态时补一条 `exit` 事件；`run_stage_command` 每跑一段补一条阶段事件。
- 事件账本是**旁路**：写失败只记 `event log failed`，⛔ 顶掉裁决。

## 验收

```bash
python3 scripts/executor.py --self-test     # E1–E8，含改卡必红、超时留 handle
python3 scripts/selftest.py                 # 主流程回归（现 133/133）
```

两臂同卡的做法见 `_素材-20261125-DeskFleet两臂/`：同一张只读卡在 local 与第二实现各跑一次，
比对 `state`／`attempts`／`tests.exit`／`changed_files`；再让 `test_command` 必失败，两臂都须停 `stuck` 且 resume-brief 齐。
