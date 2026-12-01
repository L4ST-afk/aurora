# 成本、超时与适配器 · 方案与 GitHub 先例

> 块②产出（item 11「重写天明渡工程续航」剩余两块之一）。监工（Dice）按本地编码通道的缺口核查 G1–G6 整理成文；GitHub 先例由监工逐条 websearch 核实（2026-11-29），核实方式标注在每条先例后。
> 本卷是**方案与边界声明**，不是已实现承诺；每条缺口标注「现状／方案／先例」三层。⛔ 不替在途会话改代码。

## 一、现状盘点（2026-11-29 现盘代码核查）

已实现且过硬的部分：

- **超时传导**：`timeout_seconds` 有 min 传导（并行器把剩余时间下传给子任务）。
- **逐轮成本闸**：`cost_ceiling` 每轮开始前查 `ledger.json` 累计花费，超了这轮不启动（`blocked_reason=cost_ceiling`）；卡无正数上限并行器拒启（1.24 口径修正，见 gateway.md）。
- **旁证计量**：`meter --log` 从网关日志回填 `cost_observed`，不参与裁决。
- **机器硬闸与票决分离**：`approval_policy` 三档（`legacy_all`／`majority`／`none`）；`blocked_reason` 已区分 `review_quorum_not_reached`／`review_tie`／`review_identity_mismatch`／`review_model_mismatch`（selftest 断言互异）；`goal_check` 是机器闸，缺证据停 `missing_check`，模型票决不可绕过。

## 二、缺口清单（G1–G6）

| # | 缺口 | 方向 | 优先级 |
|---|---|---|---|
| G1 | 实现器自报 `cost: X` 可撒谎，引擎无从核对 | 结构化用量文件＋来源分级（见 §三） | 高 |
| G2 | 无按调用回报用量的适配器 ⇒ cost_ceiling 只能当轮间闸 | 适配器契约 v2（见 §四） | 高 |
| G3 | 成本无「剩余预算」下传（超时有 min 传导，成本没有） | `AURORA_COST_REMAINING` 提示位 | 中 |
| G4 | `gateway_cost()` 正则解析 CLI 文本，脆；读不到时降级偏松 | JSON 出口优先（见 §五） | 中 |
| G5 | docstring 写「四种」停因，实际 5 种 | 归在途 1.32 会话同步，⛔ 本卷不代改 | 低 |
| G6 | `goal_check` 只认退出码（`echo 0` 能过） | 维持现状＋诚实缺口（契约 3 已声明），方案见 §六 | — |

## 三、G1＋G2：适配器契约 v2（方案）

**目标**：把「成本是自报数字」升级为「成本是带来源的结构化记录」。

1. **用量落盘契约**：实现器每轮结束时写 `evidence/usage.json`：
   ```json
   {"round": 3, "prompt_tokens": 14123, "completion_tokens": 892,
    "cost": 0.031, "currency": "USD", "source": "provider-response|estimate|self-report"}
   ```
2. **来源分级**（关键）：引擎只按 `source` 定可信度——
   - `provider-response`：响应头/响应体里的官方用量 → 可进裁决；
   - `estimate`：本地按 tokenizer 估算 → 只警告；
   - `self-report`：命令自己报的数 → 维持现状口径（自报是弱证据，见「本件不替你造隔离」同一类缺口）。
3. **裁决口径**：`cost_ceiling` 判定只用 `provider-response` 累计；其余来源进回执不进闸。⛔ 来源字段缺失时按 `self-report` 处理（宁严勿松——与 `hard_gate_unreadable` 同一取向）。
4. **适配器契约 v2**：给实现命令一个可选的输出位置（`evidence/usage.json`），不强制——没有它引擎保持现在的轮间闸行为；有它则逐调用精确。向后兼容：旧卡不写该文件，行为不变。

## 四、G3：剩余预算下传（方案）

超时已有 min 传导；成本补对称的提示位：

- 并行器启动子任务时设 `AURORA_COST_REMAINING=<美元数>`（父卡 `cost_ceiling − ledger 累计`，保留两位小数）；
- ⛔ 它是**提示位不是闸**：卡上的命令读不读、信不信由它——真闸仍是引擎侧逐轮判。与「本件不替你造隔离」同一哲学：把信息给足，把强制留在引擎。

## 五、G4：JSON 出口优先（方案）

`gateway_cost()` 现在用正则解析 CLI 文本，脆且降级偏松。改法：

1. 优先尝试 `--format json` 类出口（若网关提供），按 JSON 字段取数；
2. 正则解析降为兜底，且**解析失败 ⇒ 记 `unknown`，⛔ 不按 0 处理**（「读不到不补零」是本件一贯口径）；
3. `meter` 的 `--dry-run` 已能预演命中条数，文档补一句「先 dry-run 再真跑」。

## 六、G6：goal_check 恒真防线（边界声明，不改）

`echo 0` 能过 `goal_check` ——这条**维持现状**，理由：

- 本件哲学是「命令恒真防线」：靠全量账本留痕约束，不做语义级拦截（契约 3 已声明）；
- GitHub 先例无一做语义级 goal 校验（都停在次数/预算/超时这类可机判的量上，见 §七）；
- 真要收紧属于「评审语义化」课题，超出本块范围，诚实缺口继续挂着。

## 七、GitHub 先例（逐条核实 2026-11-29，核实方式＝官方仓库源码/文档/issue 检索）

| 先例 | 机制 | 与本件的关系 | 核实 |
|---|---|---|---|
| **MetaGPT CostManager**（FoundationAgents/MetaGPT） | 环境级成本管理器：`get_costs()`/`update_cost()`/按阈值触发回调（预算 90% 提示、100% 拒跑） | G1＋G3 的原型：成本集中记、阈值回调分级（提示≠拦截） | ✅ repo 实存，team.py 内 update_cost 调用可见 |
| **SWE-agent `per_instance_cost_limit`**（princeton-nlp/SWE-agent，`sweagent/agent/models.py`） | 每实例成本上限，API 调用前判，超限拒发 | G2 同构：把上限放进「调用前检查」而不是「轮间检查」 | ✅ 源码字段 `per_instance_cost_limit: float` 确认 |
| **LiteLLM max_budget**（BerriAI/litellm） | 代理级预算：`max_budget`＋`budget_duration`，超预算回 `BudgetExceededError`；跨进程用 Redis 持久花费 | G1 的来源分级反向教材：issue #48398「provider 自报 cost 无校验 ⇒ 100 万倍超收」正是自报撒谎的真实事故 | ✅ 官方 issue #40020/#53812/#36926/#48398 均确认预算语义与坑 |
| **AutoGen RequestUsage**（microsoft/autogen，`autogen_core.models`） | `@dataclass RequestUsage(prompt_tokens, completion_tokens)` 挂在每次 `CreateResult` 上，逐调用结构化用量 | G1 usage.json 契约的直系先例：用量是数据不是散文 | ✅ 官方文档 model-clients 页 `usage=RequestUsage(...)` 确认 |
| **OpenHands max_iterations**（OpenHands/OpenHands） | 迭代次数硬上限，config.toml 配置 | 超时/次数闸先例（本件 `max_attempts` 同构，已实现） | ✅ issue #11427 等确认行为 |
| **LangGraph recursion_limit**（langchain-ai/langchain，`langchain_core.runnables.config`） | `RunnableConfig.recursion_limit`（默认 25），超限 `GRAPH_RECURSION_LIMIT` 错误；图内不截断执行、把错误抛回调用方 | G3 提示位哲学先例：框架给上限，超限抛给人，不在框架内悄悄降级 | ✅ 官方错误文档与 config.py 源码行确认 |

**先例共识**：六个项目无一让「模型票决」触碰硬闸；成本/次数/超时全部是引擎侧机判，模型只能被拦。与本件「机器硬闸不可由模型票决绕过」完全同向。

## 八、落地次第（建议，不在本卷执行）

1. usage.json 契约＋来源分级（G1）——先出 `validate_usage()` 校验器与 selftest；
2. `AURORA_COST_REMAINING` 提示位（G3）——一行传导＋一条 selftest；
3. JSON 出口优先＋unknown 不补零（G4）；
4. 适配器 v2 真实现（G2）——工作量最大，等在途 1.32 收尾后开卡。
