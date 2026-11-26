# 任务卡字段速查

本页是 `SKILL.md`「任务卡格式」的展开：全部字段、默认值、五个容易踩的坑。

**什么时候读它**：写一张新卡、或卡被 `validate_task` 拒了要看缺什么。
跑一张已经写好的卡不需要它。

⛔ 字段的**行为**由 `scripts/aurora.py` 决定，本页只是速查；两者不一致时以代码为准并修本页。

### 任务卡字段速查

**必填**（缺一个 `validate_task` 直接拒）：

| 字段 | 作用 |
|---|---|
| `id` | 卡名，`run --task <id>` 用它 |
| `description` | 这件事是什么 |
| `acceptance` | 验收条目（**必须是列表**，字符串会被拒） |
| `allowed_paths` | 白名单，改到外面就判 `outside_allowlist` |
| `protected_paths` | 保护路径，碰了就判 `protected_path` |
| `max_attempts` | 最多试几轮，L0 循环的上限 |
| `timeout_seconds` | 单条命令的超时 |
| `cost_ceiling` | 成本上限 |

**执行命令**（外部执行器，本件只看退出码，不假设是哪个模型或供应商）：

| 字段 | 作用 |
|---|---|
| `implement_command` | 第 1 轮跑。没配 ⇒ 记 `adapter_missing` 后停，⛔ 不会输出 PASS |
| `fix_command` | 第 2 轮起接手修错。没配 ⇒ 只有 1 次机会 |
| `build_command` | 硬门，非零退出本轮判红 |
| `test_command` | 硬门，同上 |
| `review_commands` | 评审命令列表，各自退出码都要过（`legacy_all` 下） |
| `goal_check` | 目标验证，review 之后跑，进 `ready` 合取 |

**可选调参**：

| 字段 | 默认 | 作用 |
|---|---|---|
| `approval_policy` | `legacy_all` | `legacy_all` 全部评审都要过／`majority` 2–3 席票决／`none` **显式豁免**（不需要独立评审，退化为单模型连续尝试；回执记 `review_waived: true`，commit 仍要人工签字） |
| `goal` | — | 只作人可读的终局描述，⛔ 不进裁决 |
| `panel_commands` | — | 分歧闸升级后跑的评审席，**最多 3 席，超了直接拒** |
| `flip_threshold` | `2` | ≥1，同一证据翻转多少次算 flaky |
| `panel_budget` | — | ≥1 秒，评审席整组墙钟预算，超了记 `panel_incomplete` |
| `feedback_command` | — | 只收建议，见下 |
| `total_timeout_seconds` | — | 整卡总时限，跨轮次累计 |
| `model_group` | — | 只作为 `$AURORA_MODEL_GROUP` 传给命令，本件不解释其含义（给网关/路由层的接口位） |
| `forbidden` | — | 「这活不许做的事」（列表），一条一行注入 `$AURORA_FORBIDDEN`；⛔ 本件不解析、不进裁决，由实现器与评审命令自己遵守／自己判 |
| `sources` | — | 长期卡的「来源清单」：`[{"name": "slack-eng", "cursor": null}]`。**游标答「读到哪」**，与 `state`（跑到哪）是两本账；当前值以 JSON 注入 `$AURORA_SOURCES`，⛔ 本件不替命令读、不解释游标格式 |
| `reviewer_ids` | — | 评审身份声明，与 `review_commands` 一一对应，配合 `majority` 用 |
| `reviewer_models` | — | 每席的 `{provider, model}` 二元组，与 `reviewer_ids` 一一对应。默认档下与 `sailor_model` 完全相同的那票**作废**（同源自评不算独立评审）；放宽档见 `independence_policy` |
| `independence_policy` | `cross_vendor` | `cross_vendor` 不同厂商才算独立票（默认）／`multi_session` 允许同一 (provider, model) 多席，票**有效但打标 `same_vendor`**、且要**全票一致**才放行／`single_model_serial` 单模型串行，评审只进回执与 `result.md`、**不参与放行**。⚠️ 三档是三种不同的事，⛔ 不是松紧旋钮 |
| `sailor_model` | — | 实现器的 `{provider, model}`。缺它或 `reviewer_models` ⇒ 身份校验跳过，回执记 `identity_check: skipped_no_model_declared` |
| `require_model_selfreport` | `false` | 置 `true` 时要求评审产物首行写 `MODEL=<provider/model>`，不符或缺失该票作废。⚠️ **自报是弱证据**（模型自己写的，可以撒谎），只拦「换模型」事故，⛔ 不是强身份证明 |

**四个容易踩的坑**：

1. **`allowed_paths` 指向的目录必须在仓库里真实存在**。git 不跟踪空目录，worktree 里就不会有它，实现器往里写会直接失败（`step=1`，`blocking=tests_fail`）。新建目录时先种一个文件（哪怕是 `.gitkeep`）再提交。
2. **`goal` 不给 `goal_check`** ⇒ 记 `ignored_no_check` 警告，按「没声明」处理（2026-11-23 晚放宽：不再停 `stuck`，⛔ 也不补判通过）。两字段都没有 ⇒ 旧卡兼容路径，照常只按 build/test/review 判，`dry-run` 会打印提示。
3. **`goal_check` 写成 `echo 0` 一样能过**——脚本只认退出码。这条**不防作弊，只把作弊从「无声」变「可审计」**。要求它验用户可见结果（真实接口返回、真实文件产物），⛔ 不验实现内部步骤。
4. **`clean` 遇到脏 worktree 不会删**（2026-11-24 加）。worktree 里有未提交改动时，`clean` 打印文件清单、退出码 **10**、worktree 与分支原样保留。`--force` 单独不够——必须在交互终端里输入 `yes` 才回收；非交互（stdin 不是 tty）一律不动盘。想保住改动就先 `git -C <worktree> stash` 或 commit。这条防的是「早上 clean 一下，昨天的半成品没了」。
5. **`feedback_command` 写成会改代码的脚本＝自伤**。它在 review 之后单独跑，耗 `timeout_seconds`，产物只落 `evidence/feedback.md`；退出码**不计** `ready`、不驱动任何状态转移。跑完立刻做二次 diff 扫描，worktree 内出现任何新写入即记 `feedback_side_effect` ⇒ 阻断 `ready_to_commit`、反馈标 `adopted: false`。

## 写卡三约定（2026-11-26 补，外部互证 BV12ZWi6kEdF）

不新增字段，只用既有字段把三条纪律写进卡里：

1. **acceptance 底线项前置，一票否决。** 列表前几条先写底线：内容正确、对象完整、时长合规——任一不满足直接判负，⛔ 拿布局好看、节奏漂亮去抵。底线全过之后，其余条目才比布局与节奏。外部教训：只罚溢出的奖励函数会教出「截断内容刷分」的模型，修补后才把 16:9 合规率从四成拉到九成以上；验收卡同构——底线不分层，打磨分就会吃掉完整性。
2. **total_timeout_seconds 先切出全片渲染与集成窗口。** 写卡时从总预算里显式预留末段渲染/导出/联调的时间，再分给各段生成。外部教训：可播放交付失败的轨迹里约四分之三死于局部打磨过度、全片渲染超时——加推理时间只买交付、不买质量。段内打磨再精，末段窗口被挤掉就是零分交付。
3. **闸与组件登记假设，升级时复审。** 卡里每条机判闸（溢出/遮挡/黑帧/静音）都编码了一条「模型自己还干不了」的假设；模型升级或连续多轮全绿时复审一遍，防的失败不再出现的就降级或删。⛔ 把过期组件永远留在链路里。（Anthropic 在 Opus 4.5/4.6 后删阶段切分组件即此例。）
