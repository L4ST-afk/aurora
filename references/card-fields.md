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

**角色与执行命令**：默认全部留空，发船时从全局 `crew.json` 继承。⛔ 写卡 agent 不主动把当前模型或全局命令固化进卡；只有用户明确要求本卡使用某角色／模型／命令时才填写。下列字段是**覆盖入口**，不是要求每张卡都手写的必填项：

**执行命令**（外部执行器，本件只看退出码，不假设是哪个模型或供应商）：

| 字段 | 作用 |
|---|---|
| `implement_command` | 第 1 轮跑。默认留空并继承全局水手；全局也没有 ⇒ 记 `adapter_missing` 后停，⛔ 不会输出 PASS |
| `fix_command` | 第 2 轮起接手修错。没配 ⇒ 只有 1 次机会 |
| `build_command` | 硬门，非零退出本轮判红 |
| `test_command` | 硬门，同上 |
| `test_groups` | **可选，与 `test_command` 二选一**：测试组列表，由引擎并行编排（见下「测试编排」）。**给了它就不必再写 `test_command`**——引擎会把它拼成 `test_orchestrator.py --groups` 一条命令去跑 |
| `review_commands` | 评审命令列表，各自退出码都要过（`legacy_all` 下）。默认留空并继承全局船长 |
| `goal_check` | 目标验证，review 之后跑，进 `ready` 合取 |
| `risk` | `high` | `low`＝想试快道（脚本另按改动实据判，不靠嘴说）；其它值/缺省＝全量 |
| `smoke_command` | — | 快道前台跑的测试子集（须和 `risk:low` 同写才生效）；全量 `test_command` 后台补跑落 `evidence/deferred_test.json` |
| `falsifier` | — | 反向用例：非空字符串数组，写「什么情况这张卡应判失败」；只校验形状、⛔ 不进 `ready` 合取，在 `verdict.md` 缺口栏标「卡上判负条件」，旧卡兼容 |
| `auto_commit` | `false` | 显式授权自动签字：须 `risk:low`＋`ready_to_commit`＋改动只在主仓 git 内，`aurora autocommit` 条件全满足才提交，并默认接入正本；⛔ 无 push，失败返回 3；默认 false，签字闸不动 |
| `land` | `true` | 提交后是否把该分支还没等价合入的提交接入正本（cherry-pick 进正本当前分支）；`false`＝只提交不接入。暂存区脏／同文件有人的未提交改动／冲突三种情形不硬来：提交仍成功，但明确报未接入，分支原样保留，可 `aurora land --task <id>` 续；环境变量 `AURORA_NO_LAND=1` 本轮全关，CLI `--no-land` 单次关闭 |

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
| `independence_policy` | `cross_vendor` | `cross_vendor` 不同厂商才算独立票（默认）／`multi_session` 允许同一 (provider, model) 多席，票**有效但打标 `same_vendor`**、且要**全票一致**才放行／`advisory_same_source`（2026-12-03）同源席降为**建议票**：pass 不占 quorum、fail 仍能拦、阈值仍 2/3，回执打 `advisory_mixed`／`single_model_serial` 单模型串行，评审只进回执与 `result.md`、**不参与放行**。⚠️ 四档是四件不同的事，⛔ 不是松紧旋钮 |
| `sailor_model` | — | 实现器的 `{provider, model}`。缺它或 `reviewer_models` ⇒ 身份校验跳过，回执记 `identity_check: skipped_no_model_declared` |
| `resources` | `lanes=1, memory_mb=640, disk_mb=512` | 可选资源预算；缺字段按激进缺省估算，只有实测需求才写更大值。`exclusive` 仍表示独航；成本与超时不冒充资源需求 |
| `depends_on` | — | 真前置硬边：本卡须等列出的卡收航后再跑；认 task id／航次码／`{task, key}`，进拓扑强排、成环即拒。同族弱对照不写这里，正文点名走推断边（见写卡九） |
| `require_model_selfreport` | `false` | 置 `true` 时要求评审产物首行写 `MODEL=<provider/model>`，不符或缺失该票作废。⚠️ **自报是弱证据**（模型自己写的，可以撒谎），只拦「换模型」事故，⛔ 不是强身份证明 |

**角色覆盖纪律（2026-11-29）**：`implement_command`、`fix_command`、`review_commands`、`sailor_model`、`reviewer_models`、`panel_commands`、`crew` 默认都不写。只有用户明确强调「这张卡」的角色配置才写，并记下指定来源；「改全局默认」不是逐卡固化授权。收卡、预检与发船会在内存中补全局角色，⛔ 不把继承值写回卡面。旧卡显式覆盖仍有效。

**几个容易踩的坑**：

1. **`allowed_paths` 指向的目录必须在仓库里真实存在**。git 不跟踪空目录，worktree 里就不会有它，实现器往里写会直接失败（`step=1`，`blocking=tests_fail`）。新建目录时先种一个文件（哪怕是 `.gitkeep`）再提交。
2. **`goal` 不给 `goal_check`** ⇒ 记 `ignored_no_check` 警告，按「没声明」处理（2026-11-23 晚放宽：不再停 `stuck`，⛔ 也不补判通过）。两字段都没有 ⇒ 旧卡兼容路径，照常只按 build/test/review 判，`dry-run` 会打印提示。
3. **`goal_check` 写成 `echo 0` 一样能过**——脚本只认退出码。这条**不防作弊，只把作弊从「无声」变「可审计」**。要求它验用户可见结果（真实接口返回、真实文件产物），⛔ 不验实现内部步骤。
4. **`clean` 遇到脏 worktree 不会删**（2026-11-24 加）。worktree 里有未提交改动时，`clean` 打印文件清单、退出码 **10**、worktree 与分支原样保留。`--force` 单独不够——必须在交互终端里输入 `yes` 才回收；非交互（stdin 不是 tty）一律不动盘。想保住改动就先 `git -C <worktree> stash` 或 commit。这条防的是「早上 clean 一下，昨天的半成品没了」。
5. **`feedback_command` 写成会改代码的脚本＝自伤**。它在 review 之后单独跑，耗 `timeout_seconds`，产物只落 `evidence/feedback.md`；退出码**不计** `ready`、不驱动任何状态转移。跑完立刻做二次 diff 扫描，worktree 内出现任何新写入即记 `feedback_side_effect` ⇒ 阻断 `ready_to_commit`、反馈标 `adopted: false`。
6. **快道（`risk:low`）不是免检牌**（2026-11-29）。脚本按改动实据判：CI/构建/配置/Schema/安全路径（`.github/`、`Dockerfile`、`package.json`、`*schema*`、`*auth*` 等）**永不快道**，改动不在 docs/注释白名单或 >3 文件也升全量。`smoke_command` 红了**照旧判本轮红、照旧重试**——快道只换「测哪些子集」，⛔ 不改判据链；全量 test 后台补跑落 `evidence/deferred_test.json`，回执记 `fast_lane`/`deferred_full_test`。补跑红了不等于白跑：快道结论仍须复核，⛔ 别把 smoke 绿当全量绿。

## 写卡三约定（2026-11-26 补，外部互证 BV12ZWi6kEdF）

不新增字段，只用既有字段把三条纪律写进卡里：

1. **acceptance 底线项前置，一票否决。** 列表前几条先写底线：内容正确、对象完整、时长合规——任一不满足直接判负，⛔ 拿布局好看、节奏漂亮去抵。底线全过之后，其余条目才比布局与节奏。外部教训：只罚溢出的奖励函数会教出「截断内容刷分」的模型，修补后才把 16:9 合规率从四成拉到九成以上；验收卡同构——底线不分层，打磨分就会吃掉完整性。
2. **total_timeout_seconds 先切出全片渲染与集成窗口。** 写卡时从总预算里显式预留末段渲染/导出/联调的时间，再分给各段生成。外部教训：可播放交付失败的轨迹里约四分之三死于局部打磨过度、全片渲染超时——加推理时间只买交付、不买质量。段内打磨再精，末段窗口被挤掉就是零分交付。
3. **闸与组件登记假设，升级时复审。** 卡里每条机判闸（溢出/遮挡/黑帧/静音）都编码了一条「模型自己还干不了」的假设；模型升级或连续多轮全绿时复审一遍，防的失败不再出现的就降级或删。⛔ 把过期组件永远留在链路里。（Anthropic 在 Opus 4.5/4.6 后删阶段切分组件即此例。）

## 写卡四、五约定（2026-11-30 用户令）

### 四、默认朦胧，只在两种情形写死

除以下两种，卡上**只写三件事**：为什么做、做到什么算成、哪些线不能碰。具体改哪几个文件、
分几步、叫什么名字、用什么手法，**留给船员自己定**。

1. **机械修改**：改版本号、重命名、补一行 import、按既定格式搬字——这类写死，朦胧只会让它猜错。
2. **用户明确指令**：用户原话就是「必须这样」，照原话写死；含糊就等于替用户改需求。

为什么留白（用户令原话：增加成员自己的可发挥性）：写得太满，船员只是执行器；留白才有
**无证渔获**——计划外但真有价值的东西（顺手发现的真 bug、更好的做法、该记没记的判据）。
渔获不是免检品，三条边界照旧：① 改动仍须落在 `allowed_paths` 内；② ⛔ 碰 `protected_paths`
与禁忌；③ 证据可核（`evidence/result.md` 单列「计划外所得：做了什么、凭什么算好、没验什么」）。
⛔ 为渔获扩边界、⛔ 把渔获悄悄塞进 acceptance 充数。

**两类渔获，处置不同（2026-12-05）**：

- **a·越界海产**：干超了范围——落在 `allowed_paths` 外，或碰了 `protected_paths` 与禁忌。
  处置＝`quarantine.py` 存档＋回执记 violations＋待签字时点名质量亮点与查看路径。裁决照旧：
  不签、不提交、不进 worktree。⛔ 不自动删、⛔ 不自动采纳。
- **b·超期鱼鲞**：干得对但放久了——卡还活着（或刚判死），可产物所在的代码底座已经往前走了，
  照原样捡回来就是把旧账盖到新账上。处置＝**捡成品、重做过程**：
  ① 成品（新模块、新闸、新文档）逐件验货后拷进正本；
  ② 针对旧底座的改动（清账、措辞改写）⛔ 不搬 diff，在现行底座上重做；
  ③ 原卡记 `cancelled`，result 里写清「成品已搬、过程重做」，⛔ 不假装它跑完了。
  例（2026-12-05）：一张旧 worktree 里躺着一个 651 行的完整模块与一块词表闸，而主库底座
  已换了一层；`--resume` 必撞脏保护，逐件搬＋清账重做才是正解。
  判据：捡之前先问「这份产物针对的底座还在不在」——在，走 a 的存档流程；不在，走 b。

### 五、每条卡带来源与用户元指令，作参考不作裁决

- `source`：这活哪来的。`{"kind": "user|card|incident|reading", "ref": "…", "note": "…"}`，或一行字符串。
- `user_intent`：**用户元指令原文**（新开这张卡时用户说的话）。⛔ 不许改写、润色、摘要成「需求」。
- `lineage`：拆并血缘。拆出的项在被拆卡记 `split_from: ["原卡"]`，原卡记 `split_into: ["新卡"]`；
  `note` 写清哪几条搬走了。⛔ 不重写历史记录。

三件都是显示层自述（`intake` 只校形状，⛔ 不进 `ready` 合取、⛔ 不进裁决）。优先级写死：
**agent 写入的 acceptance 为先**；来源与元指令是船员在要求模糊时回看的原始意图，不是第二套验收。
两者确有出入时，按卡上要求做，并在 `evidence/result.md` 记一行「与元指令的出入」。

## 写卡六：卡不入库，判据上提（2026-12-01 用户令批）

卡是消耗品：卡面不进 git（`cards/` 已排），`.aurora/tasks/<id>/` 也不进 git。**卡里新立的
边界／口径／禁令，收航前必须抄进 `references/` 对应卷**——那是判据正本，也只有它进 git。
没上提的判据等于没落地：卡一旦清理或 supersede，就再没人找得到它。
详见 [card-lifecycle.md](card-lifecycle.md) 第七节。

## 写卡七：反哺研判卡归属三档（2026-12-04）

反哺研判卡（`*-fanbu-*`）对每个被点名的候选双名件，归属必须分三档记账，口径对齐库根
`反哺联动.md` §四「归属三档」。不新增字段，只用既有 `description`／`known_gaps`／
`forbidden`／`allowed_paths`／`protected_paths` 表达：

| 档 | 写法 | 路径处置 |
|---|---|---|
| **已覆盖** | 该件既有卷已收同类，引既有落点（卷／条目），记「同族在既有」，不重复造 | 不进 `allowed_paths`；`protected_paths` 可锁，但正文带既有落点锚点 |
| **未覆盖增量** | 同域、既有卷缺这条：归该件改，或线索移交在途卡（写明哪张 pending 卡持该件路径） | 归改的进 `allowed_paths`；移交的不锁死，留指针 |
| **域不适用** | 跨域不同构，写清「为什么不归它」（职责域不同） | 整件可锁 `protected_paths`，判 0 成立 |

域不适用再分两层：**结构可对照**——内容本体不归它，但逻辑结构／研究方法／判定次序可跨域借鉴（分层、留痕、复测、分面、兜底等），留弱对照指针，不锁死；**纯域不适用**——结构与方法都对不上，整件才可锁路径判 0。⛔ 拿「内容不类似／不同构」当整组否决的理由：跨域研究需求常靠结构相通，不相似的内容也可能互为结构参照。

- ⛔ 把同域候选整组判 0、锁进 `protected_paths`，却既无既有落点锚点、也无增量归属或移交指针——
  那是把增量埋进否决（2026-12-04 航次 61204PA 同类事故）。
- 「该件已收过同类」是**已覆盖**，「该件整体不适用」才是**域不适用**；两者都不是否决整条候选。
- 内容域不适用 ≠ 结构不可借鉴：判 0 前先问一句「它的结构／方法能不能对照着用」，能对照就降级为弱邻接指针，只有结构也对不上才整组判 0。
- 线索归属只是待验证假设，仍走准入四问与既有卷差集裁决；卡面不替实现器定死改哪几行。

## 提交口径：「提交」＝进正本（2026-12-05 用户令明确）

本库语境里用户说的**提交一律指提交到正本**（当前检出分支），不是落在 worktree 分支上就算数。
- 卡面／文案／回执写「已提交」之前，先认正本 `git log` 有没有这笔改动；分支有货正本没有 ⇒ 先 `aurora land`，落地后才许写「已提交」。
- `committed` 状态只表示「提交到分支」，落地与否看 task.json 的 `landed` 字段，两者不许混报。
- 写卡时若卡面写「改动留 worktree 待签字」，其含义是「落地前等宿主核验」，⛔ 不是「提交已完成」。

## 写卡八：偏好先入候选，稳定再升格（2026-12-04）

写卡时识别到的用户定型倾向，⛔ 直接写成硬约定：先入 P1 候选（`.aurora/preferences/`），
跨轮稳定并经宿主确认后再上提为本卷或 `style-deep.md` 的常驻口径。三态、采集、升格降级与
外发脱敏边界见 [card-preferences.md](card-preferences.md)。

## 写卡九：邻接卡检视与运行顺序（2026-12-04）

开卡前可先检视在途卡，找前置依赖、同族与可对照件；检索由机器按关键词／相似度初筛，写卡人
只看高分邻接对，⛔ 不强制通读全量在途卡。检视是可选预检，缺了不拒——推断边会兜底扫正文点名。

关联卡按 tide 三级边落位，不新增字段：

| 关联性质 | 落哪 | 顺序效力 |
|---|---|---|
| **真前置**：不先跑它，本卡缺基础、落点被占或基线被改 | `depends_on` 硬边；须在 `description`／`origin.note` 写一句 why「为什么必须先」 | 进拓扑强排；成环即拒发 |
| **同族／弱对照／可参考** | ⛔ 不进 `depends_on`；正文点名对方航次码／id | 推断边自动收成建议，只影响排序建议，⛔ 不参与强排 |
| 无关系 | 不写 | — |

- ⛔ 把弱对照误写成硬边：建议被锁成强排，错误串行比不排序更伤批次。判不出「必须先跑」就留
  推断边，不写 `depends_on`。
- `skills` 字段是技能卷连锁，不是航卡依赖连锁，别拿它表达运行先后。
- 边的三级口径、排序键与合理性检测见 [tide.md](tide.md)。
### 六、续跑卡先验既有回归，再动新功能（2026-12-01 补，外部互证：长程 harness 篇）

**只管「接着上次改」的卡。** 最常见的破坏不是新功能写错，是**新功能把已经好的东西弄坏了而没人当场发现**：
新会话只看见「还有哪些没做」，没看见「哪些本来是好的」，于是先写新代码，把已有的红叠在里面。

外部机制：① 每段开工先跑最小端到端验，确认上一段没把环境留在坏状态，**已坏先修再开工**；
② 后期「每加一个功能就弄坏一块旧功能」，治法是**持续集成＋更严的回归强制**。

⇒ 续跑卡 `test_command`／`test_groups` 必须含**既有全套回归**，⛔ 只写「验本次新增那几条」：
跑全套且新增项作为其中一组＝✅；只写新增项定点测试、旧功能靠「没改它」默认安全＝⛔（这正是「每加一个就弄坏一个」的写法）；
快道只跑 `smoke_command`＝✅ 但全量仍须后台补跑落 `evidence/deferred_test.json`（坑 6）。

**判据**：① 续跑卡红了先判红的是旧功能还是新功能，旧功能红 ⇒ 本轮不许加新功能，先回绿（或按 `baseline` 把登记过的红标 KNOWN）；
② ⛔ 靠改测试／放宽断言／删用例把旧功能弄绿——那是把「弄坏了」改写成「本来就这样」，本件既有闸（`frozen-after-review`、`ready-conjunction`）**拦不住这一条**；
③ 与「写卡四·默认朦胧」不冲突：朦胧管**怎么做**，本条管**验收必须覆盖旧面**，验收面写窄不是留白；④ 本条只约卡面写法，不改裁决逻辑。

## 发船前预检：会拒什么、会警告什么（2026-11-27 索引）

`preflight_refusals` 在**建 worktree、跑实现器之前**过一遍卡。拒＝exit 4、卡停 `stuck(preflight_refused)`，一分钱不花；警告只落日志与回执，不拦。每条拒都带一句 `fix:`，照着补就行。

| 码 | 类别 | 一句话 |
|---|---|---|
| `adapter_missing` | 拒 | 卡与全局默认都没有 `implement_command`，也没声明 `implementer: "host"` |
| `acceptance_commands_missing` | 拒 | 缺 `build_command`，或 `test_command` 与 `test_groups` 都没有 |
| `reviews_never_pass` | 拒 | 卡与全局默认都没有 `review_commands` ⇒ `ready` 合取永不成立（真要免评审写 `approval_policy: "none"`） |
| `review_quorum_invalid` | 拒 | `majority` 档要 2–3 条互不相同、且与 `reviewer_ids` 一一对应的评审命令 |
| `reviewer_capability_missing` | 拒 | 评审命令被放进明确没有工具的档位（如 ask 模式），它会说「看不到不能判」而退出码 0 被读成通过 |
| `cost_ceiling_unset` | 拒 | 没写正的 `cost_ceiling`——那是「成本闸一直开着」，不是「不花钱」 |
| `card_command_syntax_error` | 拒 | 卡内 `python -c` 的代码编不过（1.30.40 加）。**红的是语法，但失败正文全是命令原文，读起来像实现坏了**；只编译不执行，取不出代码形态的命令一律跳过（heredoc 管不了，写在脸上） |
| `goal_without_check` | 警告 | 声明了 `goal` 却没 `goal_check` ⇒ 按 `ignored_no_check` 处理 |
| `slow_brain_timeout` | 警告 | 外部慢脑配 `timeout_seconds < 3600`，大概率钱花了零落盘 |
| `attempts_without_fix` | 警告 | `max_attempts>1` 但没 `fix_command`，实际只跑一次 |
| `reviews_ignored` | 警告 | `approval_policy: "none"`，卡上的 `review_commands` 不会被执行 |
| `shell_var_multibyte` | 拒 | `implement_command` 里 `$VAR` **后面紧跟中文**是必炸项：`/bin/sh -c` 会咬掉字符头几个字节，剩下的成孤立代理码位，CLI 抛 `surrogates not allowed`、实现器秒挂零落盘（2026-12-03 定位到字节层，实测 `读$VAR的卡` → `读\udc9a\udc84卡`）。fix 给 `${VAR}` 写法与 `aurora.py normalize`。命中即拒，⛔ 不降级成警告 |
| `implement_command_shell_var` | 警告 | 命令里有 `$` 但没贴中文：这次不炸；变量后一旦紧跟中文就会崩，建议直接写 `${VAR}` |
| `command_first_word_unresolved` | 警告 | 命令首词 `shutil.which` 解析不到 ⇒ 发船会以 **127** 直接退出、白跑一轮（2026-12-03 真事故：GUI 拉起的引擎 PATH 无 `/opt/homebrew/bin`，评审 CLI 找不到）。只查首词，复合命令不猜 |
| `doubao_gui_needs_home` / `doubao_no_local_computer` | 警告 | 豆包两席的起手前提与「只回规划不落盘」，见 [doubao-mode.md](doubao-mode.md) |
| `allowed_paths_outside_repo` | 警告 | 卡上 `allowed_paths` 有绝对路径落在 `--repo` 之外（改的是另一个仓）⇒ 那些改动永不进 worktree，**「只改了允许路径」与「被测指纹」两类证据对它全瞎**。不拦：`build`/`test`/`goal_check` 读绝对路径照样真验，但卡上要写清本卡由谁裁决 |
| `acceptance_outside_allowlist` | 警告 | acceptance 里点名的落点不在本卡 `allowed_paths` 内 ⇒ 改到那儿会判 `outside_allowlist`，或这卡管了别人家的事（拆/并卡后最常见的残留）。只报不改：路径也可能写在命令里，机器判不准 |
| `lineage_card_missing` / `lineage_card_not_pending` | 警告 | `lineage.split_from`／`split_into` 点的卡读不到，或已不是 `pending`（committed 的卡拆不动：验收项搬过去没人执行） |
| `card_command_capture_output` | **拒**（2026-12-04 由警告升档） | `build_command`／`test_command`／`goal_check` 里**仍含** `capture_output=True`：「在拼命跑」与「卡死」在父进程侧完全同形，静默看门狗只能判死。升级器已删掉的不重复拦（看的是字段里现在还有没有） |
| `card_command_timeout_at_watchdog` | 警告 | `timeout=600` 与静默看门狗阈值撞在同一秒，分不清是「测试超时」还是「被掐死」 |
| `card_command_serial_multiroot` | 警告 | 一条命令串扫多个根：总耗时是各组之和，任何一根慢就把整张卡拖死 |
| `card_command_fault` | **拒**（2026-12-04 加） | 发船前试跑：`build_command`／`goal_check` 各真跑一次（仓根、超时 ≤120s）起不来；或 `test_command`／`test_groups` 浅检（shell 语法＋首个可执行文件）过不去。回执写明**字段名与报错尾行**。⛔ 不建 worktree、⛔ 不跑实现器 |
| `card_command_preflight_off` | 警告 | `AURORA_CARD_COMMAND_PREFLIGHT=0` 时留一行说明：试跑、提示升阻断、测试自炸分诊都已关闭，按旧行为发船 |

**为什么这两条是 1.30.40 加的**：同一张卡连着撞上。先是自带的测试命令括号配不上，跑到测试阶段必红；修好之后跑通了，回执却写「改动 0 个文件」——因为卡改的是仓外另一个目录。两条都不属于「实现难不难」，都属于「这卡能不能被监督」，所以都该在花钱之前说话。

---

## 测试编排（`test_groups`，2026-11-27）

**起因（用户令）**：「如果有其他用户也遇到这种浮龟超长阻塞情况，天明渡就这么干等着？有没有优化方案」

现场（航次 61127LC）：卡上 `test_command` 是一整串内联 `python3 -c "..."`，
用 `capture_output=True` 串跑四个项目的 `unittest discover`。vudgio 单独 **545s**，
四个串起来 10 分钟起；且 vudgio 内部进 `take_shots`（真浏览器）后 **9 分 04 秒零输出**，
看门狗（600s）判死发 SIGTERM，日志记 `test=-15`——**不是测试失败，是闸把心跳饿死了**。

⛔ 这不是「某张卡写得不好」，是引擎缺一条约定：每个写卡的人都要自己重想一遍
「怎么并行、怎么分档、怎么保心跳」。`test_groups` 把它变成引擎能力。

### 写法

```json
"test_groups": [
  {"name": "rassarpa", "cmd": ["python3","-m","unittest","discover","-s","tests","-q"],
   "cwd": "~/gitty/rassarpa", "tier": "fast"},
  {"name": "vudgio-slow", "cmd": ["python3","-m","unittest","-q","test_take_shots"],
   "cwd": "~/gitty/vudgio/tests", "tier": "slow"}
]
```

与 `test_command` **二选一**。给了 `test_groups` 就走编排器（`scripts/test_orchestrator.py`）。

### 三条编排规则

| 规则 | 说明 |
| :--- | :--- |
| **同档并行** | 同 `tier` 的组同时起，总耗时＝最慢那个，不是各组之和。实测 3×2s 组 → **2.07s**（串行 6s） |
| **快档先跑** | `fast` 全过才跑 `slow`；快档红就收工，⛔ 不为一条慢测试陪跑 |
| **段内心跳** | 每组逐行转发输出；超过 `heartbeat_s`（默认 120s）没新行，自己打一行「仍在跑」 |

### 两条实测踩到的坑（写卡必看）

1. **`python3 -m unittest test_xxx` 必须在 `tests/` 下跑**。模块名按 cwd 解析，
   在仓库根跑会 `ModuleNotFoundError`，**0 秒就红，看起来像测试失败**。
   ⇒ `cwd` 要指到 `tests/`，不是仓库根。
2. **⛔ 不要用 `capture_output=True` 跑慢测试**。它让「在拼命跑」与「卡死」在父进程侧
   完全同形，看门狗只能判死。编排器已经不用它了，但卡上内联命令仍可能踩。

### 判据

- 任一组 `rc≠0` 即整体 `rc=1`。⛔ 不做「多数通过」——测试是合取，不是投票。
- 快档必须**秒级**。若某个「快档」组要跑几分钟，它就不是快档，该挪到 `slow`。
- 慢档里若单组仍可能超过看门狗阈值（600s），把 `heartbeat_s` 压到 120s 以下。

### 引擎真的会跑它（2026-12-02 补）

⛔ 这条以前是假的：文档写「与 `test_command` 二选一」，但引擎**从来没读过** `test_groups`——
它只在 `_engine_stamp` 里被记一笔，`run_stage_command` 拿的永远是 `task["test_command"]`，
而预检又要求 `test_command` 必填。于是「文档里的好写法」在引擎里等于不存在，
写卡 agent 只能退回内联 `python3 -c` 串扫多根——**那正是阻塞写法的来源**。

现在两处都改了：

| 位置 | 行为 |
|---|---|
| `preflight_refusals` | `test_command` **或** `test_groups` 有其一即过（`acceptance_commands_missing` 不再误杀） |
| `run_task` | 没有 `test_command` 时用 `test_groups_command(task)` 拼成编排器命令去跑 |

拼出来的形态（`shlex.quote` 过，JSON 里的引号不会把 shell 弄坏）：

```
<python> <skill>/scripts/test_orchestrator.py --groups '[{"name":"a","cmd":[...],"tier":"fast"}]'
```

### 三条阻塞写法（`capture_output` 已升为阻断，其余两条仍只警告）

下面三种写法在 83 张有 `test_command` 的卡里分别命中 27／22／31 张。
文档早就写着「必看」，但**从来没人检查**——写卡 agent 每张卡都要自己重想一遍，
想到了写对、没想到就埋一颗雷，炸的时候看起来像「测试失败」。

| 码 | 写法 | 为什么它会把卡跑死 | 怎么改 |
|---|---|---|---|
| `card_command_capture_output` | `capture_output=True` | 子进程输出全被吞在内存里，「在拼命跑」与「卡死」在父进程侧**完全同形**，静默看门狗只能判死（61127LC 实测：9 分 04 秒零输出 → SIGTERM → 日志记 `test=-15`） | 去掉它，改逐行转发；多根／慢测试直接写 `test_groups` |
| `card_command_timeout_at_watchdog` | `timeout=600` | 与静默看门狗阈值（`SILENCE_KILL=600s`）**撞在同一秒**，日志里分不清是「测试自己超时」还是「被看门狗掐死」 | 降到 300 以下，或改 `test_groups` 用 `heartbeat_s` 保心跳 |
| `card_command_serial_multiroot` | 一条命令串扫多个根 | 总耗时是各组之和，任何一根慢就把整张卡拖死（实测 7 根扫 434s，其中一根占 428s） | 改 `test_groups`：每组一个根、标 `tier`，同档并行、快档先跑 |

**2026-12-04 提示分档**：`capture_output=True` 从警告升成**阻断**——它是「会让命令跑不起来」
那一族，不再只是打一行字；升级器已删掉的不重复拦。`timeout=600` 与串多根照旧只警告：
它们命令起得来，只是代价高，预检不替人判「你这测试快不快」。

## 发船前试跑与测试自炸分诊（2026-12-04）

**起因（实况）**：写卡的人在 `build_command`／`test_command`／`goal_check` 里手写 shell 或 Python，
**没有任何执行反馈**，要等开船后跑了才知道对不对。2026-12-04 宿主连写三版 `test_command` 都错
（指向不存在的路径／忘了 `capture_output`／加了又被升级器删掉），两轮 attempt 全烧在卡面自己的 bug 上。

### 三件事

| 事 | 判据 | 动作 |
|---|---|---|
| **发船前试跑** | `build_command` 与 `goal_check` 各**真跑一次**（仓根、超时 ≤120s） | 起不来（可执行文件不存在／shell 语法错／Python 抛异常／rc=127／126）⇒ 阻断，码 `card_command_fault`，回执写明字段名与报错尾行；⛔ 不建 worktree、⛔ 不跑实现器 |
| **浅检** | `test_command`／`test_groups` 只查 shell 语法（`sh -n`）与首个可执行文件在不在 | 过不去 ⇒ 阻断。⛔ **不在发船前跑完整测试**（全量自检 8 分钟，会拖慢每张卡） |
| **测试自炸分诊** | 测试阶段 `test_command` 自己炸（Traceback／command not found／rc=127／126） | 回执记 `card_command_fault`，`attempts` **不加一**、⛔ 不进 `fix` 阶段 |

### 什么不算「起不来」

- `rc=1` 不算：命令起来了，只是判据没过。
- 试跑**超时**不算：它已经起来了，只是慢。
- `goal_check` 在发船前跑时实现席的改动还不存在，它大概率会红——试跑只看「起没起得来」。
- 「活还没干完」那一族异常（`FileNotFoundError`／`AssertionError`／`CalledProcessError`／`SystemExit`…
  见下方分诊边界）不算起不来：产物由实现席产出，此刻还不存在，读它必然红。
  拦下这种卡等于逼写卡的人把判据改写成退码形态才准发船——那是卡面在替实现席背锅。
  其余异常（如 `TypeError`）照旧阻断：那是命令自己写错了。
- 浅检认不出的命令（首词是变量／取不出）一律放行，⛔ 不猜。

### 分诊的边界（⛔ 不许把实现席的失败算成卡面错）

`test_command_fault` 只在下列之一成立时才认卡面错：

1. 退出码 126／127；
2. 输出里有 shell 自己报的起手错（行首是 shell 前缀）；
3. Python Traceback 的**每一帧**都指向内联代码（`<string>`）或本机不存在的路径，
   **且**异常不属于「活还没干完」那一族（`AssertionError`／`FileNotFoundError`／
   `CalledProcessError`／`SystemExit`／`PermissionError`／`IsADirectoryError`／`NotADirectoryError`）。

只要有一帧指向**真实存在**的文件，就可能是实现席改坏的 ⇒ 照旧记 `tests_fail`。

### 开关

`AURORA_CARD_COMMAND_PREFLIGHT=0`（或 `off`／`false`／`no`）关闭试跑：阻断与分诊一并退回旧行为，
回执里留一行 `card_command_preflight_off` 说明。默认开。

只读的调用点（`init`／`intake`）显式不试跑：那条命令刚从外部文件读进来，
在正本仓根真跑它等于替一张未审的卡执行副作用。试跑发生在 `preflight` 与 `run` 里。

## 航卡自动升级（`card_schema`，2026-12-02）

天明渡自己迭代快，写卡规范跟着变。规范一变，库里几十张老卡就落后了。
但**开航时只关心这一张**——遍历全库改卡是拿开航的时间还历史债，而且会撞上
「已入港卡改卡面无效」的规矩，白改。

⇒ **只升级当前要开的那张卡**。其余卡等它自己被开航时再升。每张卡一生只升一次。

### 版本号

当前规范版本是 `scripts/card_upgrade.py` 的 `CARD_SCHEMA_VERSION`。
改任何**会影响卡能不能跑**的约定时 +1（新增可选字段不算，改必填／改口径算）。

卡上升级后写 `"card_schema": <版本>`。开航时比对：

| 卡上状态 | 动作 |
|---|---|
| 没有 `card_schema` | 老卡，跑一次升级 |
| `card_schema` < 当前版本 | 规范变过，跑一次升级 |
| `card_schema` == 当前版本 | 跳过（零成本快路） |
| `state: committed` | 不动（改卡面无效，要开 `-p2`） |

### 三档处置

| 档 | 判据 | 动作 |
|---|---|---|
| **安全** | 纯机械改写，语义不变 | 直接改，记 `auto_upgraded` |
| **提示** | 需人判断 | 只警告，不改 |
| **阻断** | 改不了又跑不了 | 交给 `preflight_refusals` 原有阻断 |

安全档目前四条（都在 `card_upgrade.py` 里，各有自检钉住）：

1. **旧名换现名**：历史卡里的旧称谓统一换成现行名（映射表随正本维护，镜像不列）
   （路径形态换全名，散文形态换简称）
2. **去掉 `capture_output=True`**：只影响输出去哪，判 rc 不受影响
3. **`timeout=600` → 300**：与看门狗阈值错开
4. **串多根扫 → `test_groups`**：只认 `roots=[...]` 字面量，认不出就原样留着并警告

⛔ **不改** `acceptance`／`description`／`goal`／`name`——那是卡的意图，机器不该替人重写。
⛔ **不改** 已入港的卡。

### 开关

| 环境变量 | 行为 |
|---|---|
| 不设（默认） | 开航时自动升级并落盘 |
| `AURORA_CARD_AUTOUPGRADE=0` | 完全关闭 |
| `AURORA_CARD_AUTOUPGRADE=dry` | 只报不改（不写戳） |

### 落盘

升级结果同时写两处，只写一处会让两边不一致（`run_task` 开头从盘上补字段，
盘上旧值会把刚升好的盖回去）：

- `.aurora/tasks.json`（索引，声明入口）
- `.aurora/tasks/<id>/task.json`（盘上副本，推进类字段的真源）

⛔ 只写升级碰过的字段 + `card_schema` 戳，不整张重写（那会把别人并发改的字段冲掉）。

### 升级失败不拦开航

`card_upgrade` 抛异常时只记一条 `card_upgrade_failed` 警告，**不阻断**。
它是优化，不是闸——闸是 `preflight_refusals`。
