# 通道故障（channel_fault）：实现器没进场 ≠ 实现失败

> 2026-12-02 立。起因：`mutual-learning-cognition-p1`（61128VA）第一轮 implement 跑满 2652 秒后 exit 1，
> 回执记成「attempt 1/2 实现失败」，紧接着第二轮也用掉，判 `attempts_exhausted`；
> 而日志原文是 `"error": "Your session needs a refresh. Sign in again to continue."`——
> 插座没电，账却记在代码头上。同日外部评审通道报 `Roost fair-use limit reached`、
> 通用 CLI 宿主报 `credential_missing`（缺 `CLI_HOST_GO_API_KEY`），同属这一类。

## 判据（两条必须同时成立，缺一不算）

1. **零改动**：本轮实现结束后 `worktree_fingerprint(worktree_path)` 与本轮开跑前记录的指纹一致。
   「本轮」= 这一次 implement/fix 调用，不是整张卡。前一轮改过、这轮没改，照样算零改动。
2. **命中签名**：命令输出（`raw_output`／`output`）的原文里含下表任一条签名（大小写不敏感）。

命中 ⇒ 回执 `reason: channel_fault`、`resume_kind: awaiting_channel`、
`attempts[]` 追加一条 `budget_consumed: false`，**不消耗 max_attempts**，同 attempt 号重跑。

**有实际改动 ⇒ 一律判实现失败并消耗 attempt**，哪怕输出里同时出现签名——
会写文件的实现器说明通道通了，报错只是它自己的失败，不能拿报错文本当逃逸通道。

## 签名表

| 签名（小写子串匹配） | 典型出处 |
| --- | --- |
| `your session needs a refresh` | 宿主 IDE 桥会话过期 |
| `sign in again to continue` | 同上，登录态失效 |
| `fair-use limit reached` | 外部评审通道免费档用量封顶 |
| `free usage limit reached` | 外部实现通道 `*-free` 档 429 |
| `retryafterms` | 429 响应体，带下次可重试时间 |
| `usage limit reached` | 通用额度封顶文案 |
| `quota exceeded` | 配额耗尽 |
| `rate limit exceeded` | 速率限制 |
| `credential_missing` | CLI 宿主缺 API key（如 `CLI_HOST_GO_API_KEY`） |
| `401 unauthorized` | 未授权 |
| `invalid api key` | key 无效 |
| `token expired` | 令牌过期 |
| `no available channel` | 通道全坏（与 `_no_channel` 并存时以停因为准） |
| `isn't available right now` ／ `pick another model` | 模型档下线／不可用（2026-12-05 已入表） |
| `cdp is unavailable` | 浏览器自动化后端没起（2026-12-05 补，现场：deleg 卡实现席；⛔ 不收裸 `cdp launch`——会误伤「cdp launch 成功了」这类正常句） |

**CDP 类修法**：`doubao-cli --platform doubao cdp launch --yes`（要求豆包客户端先退干净，退不干净手动退再拉），端口通了 `run --resume`。

新增签名必须同时加一条 selftest 用例（识得出 / 认得不误伤），否则签名表就成了许愿池。

## 上限与清零

- **连续 3 次**（`CHANNEL_FAULT_STREAK_LIMIT = 3`）⇒ 停 `channel_fault_persistent`，
  退出码非 0（`EXIT_NEEDS_HUMAN`），不再空转。streak 落 `ledger.json` 的 `channel_fault_streak`。
- 任何一次真实推进（实现器跑通 `step.ok`，或本轮真有文件改动）⇒ streak 清零，从头记。
- 通道恢复后 `run --resume` 接着跑：`max_attempts` 没减、`attempts[]` 都在、预算没花。

## 人该做什么（⛔ 别去改代码）

1. 看 `evidence/result.md` 里的「命中的报错签名」；对照上表判断是登录失效、额度封顶还是缺 key。
2. 登录失效：重开宿主登录；额度封顶：等配额或换模型档；缺 key：补 `~/.secrets/*.key` 或环境变量。
3. 换一条能出声的通道：`aurora crew assign --say "sailor 用 <另一个模型>"`。
4. 通道活了 `aurora run --task <id> --resume`。

## 三处身份一致

`evidence/receipt.json` 的 `reason`、`evidence/result.md` 的 `Blocked`、
`aurora status` 打印的停因，三处必须同为 `channel_fault`／`channel_fault_persistent`，
且文案与 `step_fail`（「去看实现席通道／改实现」）**不得雷同**——同一个词说两件事，
人就分不清该改代码还是插电源。

## falsifier（怎么证明这套判据是死的）

1. 造一张 `max_attempts: 1` 的卡，注入一次 `sign in again to continue` + 零改动，
   必须停 `channel_fault` 而不是 `attempts_exhausted`。
2. 同样的报错文本，但这一轮真改了文件 ⇒ 必须判实现失败、`budget_consumed` 为真。
3. 零改动 + 报错文本不含任何签名 ⇒ 走原路（step_fail），不得被这条新判据吞掉。
4. 连续 3 次故障 ⇒ 停 `channel_fault_persistent` 且退出码非 0；第 4 次不再自动重跑。
5. 故障 2 次后一次真实推进 ⇒ `channel_fault_streak` 归零，后面再故障也只从 1 数起。
