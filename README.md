# 天明渡Aurora

> 🔴 **beta 版｜1.35.4-beta 之后仍在未发版累积｜有已知缺陷，勿当稳定版用。**
> 这一版把「开航纪律」补进引擎，先在自用机器上打标验证：主链（建 worktree → 实现 → 构建测试 → 双评审 → 停 `ready_to_commit`）可跑，
> 但边界情形仍有未收敛的 bug——尤其稀疏检出、并发多趟夜航时的抢占判定，以及**评审通道会整条不可用**（额度耗尽／403 付费墙）：
> 通道坏了表现为 `review_quorum_not_reached` 而活其实早干完了，处置是换席或等重置，⛔ 不是产物不合格。
> 用在你的真实仓之前：先在临时仓跑一趟 `aurora status` → `aurora run --task` 全链，确认签字门与回执符合预期。
> 踩到问题欢迎开 issue；我们宁可慢一点公开，也不假装它是稳定的。

<img src="assets/cover.jpg" alt="天明渡 Aurora — 铜版航海版画：星云涡卷的夜空里悬着一弯红月与金色星芒，白漆客轮「民主」号挂着红旗驶在墨蓝海面，水下透出巨型 AURORA 与「天明渡」字样，右下四行题诗" width="720">

> 午发麻行，夜入溟沧；
> 雾深迷向，塔影为航；
> 俟彼曙光，乃泊津梁。

> 三百一十六里夜航，雾里难丈量。
> 独以船线・舱界・账本维纲。
> 汽笛三响，长夜相将；
> 天明十六铺，东海已渡港。

**一句话定位**：受控工程任务的可恢复长程执行工位——夜里跨会话继续实现、测试、修复和审查，每趟停在 `ready_to_commit` 等你签字。约束来自你写在卡上的验收命令与人工 commit 门，而不是模型自觉。签字后默认提交并接入本地正本；⛔ 不自动提交、不 push、不远端 merge。

> **「提交」＝进正本**：`committed` 只说明提交到了任务分支；落地看 `landed: true`。
> 判据只有一个——正本 `git log` 里能看到。暂存区脏／同文件有他人未提交改动／冲突三种
> 情形下提交仍成功但**不接入**，分支原样保留，可 `aurora land --task <id>` 续
> （详见 [card-fields.md](references/card-fields.md)「提交口径」）。

**三句话看懂它**：

1. **一张卡＝一件活。** 你写清楚「做什么、改哪些文件、怎么算做完」，它去干。
2. **干在临时 worktree 里，不碰你的工作区。** 跑通了停在 `ready_to_commit` 等你签字。
3. **没跑通就停在 `stuck`，但代码不丢。** `--resume` 接着跑，只复用已验证的实现；build／test／goal／独立评审／宿主签字始终重跑。

**命名**：中文「天明渡」，拉丁 *Aurora*（黎明意象，只作检索锚）；合写 `天明渡Aurora`，机器名 `aurora`。傍晚启航、夜里越过 worktree／分支／模型轮次与失败修复，天明只交一份可核验的产物。

## 航线缘起

旧时浙东沿海，“民主”号客轮午后自温州麻行码头起锚，出瓯江口，穿舟山群岛近海与夜雾，三百一十六海里、约二十二小时，次日天明靠泊上海十六铺。

长程 AI 编码亦如一场夜航：夜幕下的模型有深不可测的算力，也潜藏着随时失控的幻觉与深海暗流。**天明渡（Aurora）** 不依赖模型的“自觉”或自我表白，而是靠**舱界约束、路径白名单、退出码硬证据与人工靠岸门**，在黑夜里跨会话推进实现、测试、修复与盲审；每轮停下来，等你在黎明验收入港。

## 航行法则

### 1. 船线与舱界（约定与确定性）

- **独立舱室**：每个任务卡在独立的 `git worktree` 与临时分支中运行，按约定不碰主工作区（舱界是约定层约束，不是强制边界）。
- **确定状态机**：严格单向流转，只有 `pending` 能进入 `run`，坚持**单卡单写者**（`.aurora/tasks/<id>/.lock` 上 `flock`，拿不到即退、不改状态）；异卡可经 `aurora_parallel.py` 并行，同卡永远串行写。
- **路径领海**：只在你明确会签的白名单路径内修改文件，受保护路径一律禁入。
- **硬性熔断**：严格执行单命令超时、总运行时限、最大重试轮次（`max_attempts`）与成本预算上限。

### 2. 账本与铁证（拒绝幻觉）

- **证据只认退出码**：build 与 test 必须留下真实进程退出码，评审席留下明确 `verdict`，不认任何“我觉得已经改好了”的文本宣称；另支持可选的目标证据（`goal_check`）与反馈说明（`feedback_command`）。
- **前置预检（花钱前拒）**：`implement`/`build`/`test` 缺失、`review_commands` 为空这类“永远不可能 ready”的残缺卡，在**创建 worktree 与启动实现器之前**即拒收（`preflight_refused`），每条 refusal 必带一句 `fix:` 出路。`goal` 无 `goal_check` 不拒，只记 `goal_without_check` 警告；`approval_policy: "none"` 为显式豁免。
- **不可篡改账本**：每条命令落盘 `evidence/ledger.jsonl`（`source: live`＋`counts_toward_ready`）；`receipt.fingerprint` 基于 worktree 实际改动与未跟踪文件内容算 sha256 前缀，是被测内容指纹，而非容易伪造的 commit hash。
- **天明人工门**：最终 `commit` 必须在交互式终端确认（非交互环境须显式声明 `AURORA_MANUAL_COMMIT=1`）；确认后默认提交并本地接入正本，不推送（push）、不远端合并（merge）。`--no-land` 才只留在任务分支。
- **用量账（每次调用一条账）**：每次模型调用向 `evidence/usage.jsonl` 追加一行——用途（implement／fix／review／organize／probe）、模型、输入与输出 token 分开记、费用写入时固化，缺价记**未定价**而不猜成 `0`。`scripts/usage_ledger.py` 原子写（临时文件 + rename，不留半条）且可合账；故意丢一笔账，合账必须不符。口径正本见 `references/usage-ledger.md`。*（依据 aurora-cost-proof-p1）*
- **确定性假模型**：`scripts/fake_model.py` 的输出只由 `sha256(prompt, model)` 派生——同一输入给同一输出与同一工具调用序列，不读时钟、不读随机源。每份回执双写 `fake: true` 与 `model.fake`，**不得**进真实卡产物或证据冒充真读数；真 git、子进程与文件系统操作照旧真跑。*（依据 aurora-cost-proof-p1）*

### 3. 船员编制与双层闸门（L0 & L1）

系统中的角色**是具体执行的外部命令（Command），而非单纯的模型名称**。阶段身份通过环境变量 `AURORA_STAGE` 与 `AURORA_MODEL_GROUP` 透传给底层网关（如 magpie 等接口位）：

| 船员角色 | 配置字段 | 职责与权限 |
| :--- | :--- | :--- |
| **水手（执行）** | `implement_command` / `fix_command` | 第 1 轮实现；第 2 轮起带报错现场修复。默认留空并继承全局，用户明确点名本卡角色才覆盖 |
| **船长（主评审）** | `review_commands` | 常规航次的代码与结果审查，拥有通过权 |
| **大副 / 二副（分歧席）** | `panel_commands`（≤3 席） | **无通过权**，仅在触发分歧闸时介入复核 |

四个角色都是**外部命令**，不是模型名：引擎只负责把它们派出去、读回执里的落档。
角色与命令的默认值来自**全局船员配置** `~/.config/aurora/crew.json`（全局共用一份，
⛔ 不跟着仓走），卡上同名字段只是**覆盖入口**——写卡时默认留空，用户明确点名本卡用
某角色才填。改配置走 `aurora crew assign`（支持「船长用 X、大副随便」这类随口说法），
落盘前自动探活；`aurora crew probe` 单独复核四席是否都活着。

评审席可以是**宿主**本人：`--captain-host` / `--mate-host` / `--second-mate-host` 让该席
跑 `host_seat.py`，它不替人判、只看 `evidence/host-verdict.json` 有没有当前宿主的签字，
没签就 abstain（等，不阻塞修复）。评审席⛔ 不能设成「什么都不跑」——那样 `reviews_pass`
恒 False，`ready` 永不成立。评审席 ≥2 席同为宿主时 CLI 会软提醒一句：机制上合法，但
独立互核被折叠成单点人工，分歧信号被稀释（只报不拦）。

**探活只核「通道在、落档对」，不核额度。** 桥类通道报 403 时仍会打落档行，所以
`probe_model` 在判可用之前先扫一遍正文有没有通道级硬错（403／额度／模型下线）；
命中就报不可用。⛔ 别把 `crew probe` 的绿勾读成「这张卡发上去一定能跑」——真跑仍可能
撞额度，那不是实现失败，换席或等重置。

- **L0 · 卡内自迭代**：`max_attempts` 是真实闭环，评审与目标也在循环里。首轮跑 `implement_command`，其后每轮交 `fix_command`；每轮先 build＋test，都过了才跑评审与 `goal_check`（测试就红时评审没意义，先省钱），逐轮记入 `attempts[]`。没配 `fix_command` 就只有 1 次机会，不拿同一份代码空转。
- **L1 · 分歧闸（Split Gate）**：仅当出现三种可计算的矛盾信号时升级评审席：
  1. `flaky_evidence`：同一代码指纹下，同一命令先过后败；
  2. `review_contradicts_tests`：测试全过，但船长评审未过；
  3. `goal_contradicts_tests`：`goal_check` 与测试结论相悖。

  评审席**串行开启、环境盲评、两席一致即停**，由 `panel_budget` 锁定整组墙钟。它只产出 `verdict: pass|fail|split`，**有分歧检测权、没有通过权**：不写 `state`、不进 `ready` 合取；`split` 不额外阻断（卡本来就因评审没过而 stuck），只把诊断落 `evidence/escalation.json` 供人定夺，⛔ 不是通过。

### 3.1 独立性为什么值得单列：三席 2/3 的统计前提

「三席里两票通过」听起来很稳，但它**默默假设了三票近似独立**。这条假设不成立时，阈值只是装饰。

设每席判对的概率为 $p$，席间相关系数为 $\rho$。Condorcet 陪审团定理说的是：独立（$\rho=0$）且 $p>1/2$ 时，多数票的错误率随席位数指数下降；一旦 $\rho>0$，有效样本量退化成

$$
n_{\text{eff}} \approx \frac{n}{1+(n-1)\rho}
$$

三席、$\rho=0.8$ ⇒ $n_{\text{eff}}\approx 1.07$：名义三席，实际约一席。这时「2/3 通过」就是同一个模型把同一套偏好说了两遍，错误率接近单席，而且两票同错还会互相印证，比单席更自信。

相关性从哪来：同一个 `(provider, model)` 共享权重、分词器、对齐偏好与上下文窗口，也共享同一批失效模式——同一类漏洞看不见，同一种幻觉照抄。换进程、换会话、换 CLI 入口，买到的是**上下文隔离**，不是**判断独立**。

代价还不对称：**假放行**（坏改动进正本）不可逆，**假拦住**（多修一轮、多问一个人）可逆。所以同源席的正确用法不是「也算一票」，而是**保留否决权、取消投票权**——能拦，不能放。

| 档位 | 同源席 | 计票口径 | 阈值 | 用在什么时候 |
| :--- | :--- | :--- | :--- | :--- |
| `cross_vendor`（默认） | 不允许 | 全部计入 | `ceil(2n/3)` | 要真独立评审：一席同源即 `review_identity_mismatch` |
| `multi_session` | 允许 | 全部计入 | **全票一致** | 同一模型多会话：相关性高时唯一安全的收紧方向是一致 |
| `advisory_same_source` | 允许 | 同源席**不计 quorum** | 仍 `ceil(2·n_quorum/3)` | 模型不够、又要机械评审兜底 |
| `single_model_serial` | 全同源 | 仅建议 | 无 | 单人船：放行靠人签字 |

`advisory_same_source` 的四条边界，每条都对着一个具体失效模式：

- **同源 pass 不计票**：它提供的是「再想一遍」，不是「第二个独立样本」。
- **同源 fail 仍然拦**：否决权保留。假拦住的代价可逆，假放行的代价不可逆——不对称代价下，宁可信其有。
- **零 quorum 即拒**（`review_no_quorum_seat`）：$n_{\text{eff}}=0$ 时任何阈值都无意义，「没人反对」直接退化成假绿灯（2026-11-25 事故同型）。
- **阈值不跟着降**：把分母缩到一席还保留 2/3，等于一票通过——那不是放宽门槛，是取消门槛。

判定用的代理指标是 `(provider, model)` 二元组**精确相等**。它是保守的近似，而且保守得不均匀：同一个模型走两个网关会被算成「跨源」，也就是**同源检出是「至少」而非「至多」**——它抓得到明显的伪独立，抓不到「同权重、不同壳」的隐性相关。所以这一档不吹「独立评审」：回执打 `independence_strength: advisory_mixed`，`verdict.md` 与 `receipt.reviews.note` 写明「含 N 席同源建议席，本次不含跨厂商独立票」，GUI 挂「独立性不足」标签。

旧三档的判据与输出形状逐字段不变（`tests/fixtures/review_verdict/old-tier-regression.json`：3 档 × 4 场景，golden 由改动前的 HEAD 生成），这条不变性本身也是自检项——放宽一档，⛔ 不许顺手改动旧档的阈值或 `blocked_reason`。

## 状态流转（一张卡怎么走完一夜）

```
 pending
    │  init --file <卡集.json>
    ▼
 planning ──── 预检不过 ────► stuck
    │                          reason: preflight_refused / adapter_missing
    │                                  / acceptance_commands_missing
    ▼
 ┌─ L0 卡内自迭代（最多 max_attempts 轮）─────────────────────────────┐
 │   第 1 轮 implement_command                                        │
 │   第 2 轮起 fix_command        ← 没配 fix_command 就只有 1 次机会  │
 │        ▼                                                           │
 │   build ──► test              硬门：任一非零退出 ⇒ 本轮判红        │
 │        │  都过了才往下（测试就红时评审没意义，先省钱）              │
 │        ▼                                                           │
 │   review 票决 ──► goal_check                                       │
 │        ▼                                                           │
 │   本轮全绿？                                                       │
 │     ├─ 是 ──────────────────────────────► 跳出循环                │
 │     └─ 否 ──► 还有剩余轮次？                                       │
 │                ├─ 是 ──► 下一轮（回到顶部）                        │
 │                └─ 否 ──► stuck（attempts_exhausted）              │
 └──────────────────────────────────────────────────────────────────┘
    ▼
 ready_to_commit ──► committed
    ▲                  ▲
    │                  │ commit --task <id> --yes（交互终端；
    │                  │   非交互须 AURORA_MANUAL_COMMIT=1）
   │                  │ 默认提交并接入本地正本；--no-land 才只留分支
   │                  │ ⛔ 无 push／远端 merge
    └── stuck ──► run --resume（复用已验证实现；五道闸重跑）
                  ├─ 验收标准改过 ⇒ 自动丢旧 worktree、按新标准重来
                  ├─ --rework ⇒ 标准没变也强制丢弃旧 worktree 重来
                  └─ 人给了答复 ⇒ 注入 $AURORA_REPLY
```

停 `stuck` 不等于失败：回执带 `resume_kind`（`fix_card`／`awaiting_budget`／`awaiting_channel`／`awaiting_lane`／`awaiting_host`／`awaiting_panel`／`awaiting_agent`／`rework`／`unknown`）与 `waiting_on`（在等谁做什么）。`cancelled` 可从任意状态进入。

`awaiting_channel` 是**通道故障，不是实现失败**：本轮 worktree 零改动＋报错命中通道故障签名表（403／额度／模型下线／CDP 没起），实现器根本没进场——这类停因记 `budget_consumed: false`、⛔ 不消耗 attempt。修法是修通道（重新登录／换模型档／`crew assign` 换一席）再 `run --resume`，**别去改代码**；连续 3 次零改动＋签名命中会升级成 `channel_fault_persistent` 停船，不再空转。

## 起航接入

### 1. 交互式向导（推荐首次使用）

首次进入目标仓库，先跑首航向导（体检 → 采集 → 探测 → 落地 → 给出可跑通的演示卡）：

```bash
python3 scripts/setup.py --repo <repository>
# 或使用主入口：
python3 scripts/aurora.py setup --repo <repository>
```

首屏会提示执行权限选择：可信仓库里建议开放 YOLO／自动批准以减少长航次的批准阻滞；是否开放由你决定，向导不改权限，测试／评审／提交／推送闸不受影响。每次 `run` 会分别打印可点击的本机与局域网 GUI 地址，固定 `.local` 名可得时也单列。

按船员角色交互式装配：

```bash
python3 scripts/setup.py --repo <repository> --interview
# 支持全参数无交互传入：
# --sailor / --sailor-fix / --captain / --mate / --second-mate / --goal-check
```

> **⚠️ 船长验真警告**：
> 向导会生成 `.aurora/first-sail.json` 草卡，并当场标出尚未补全的 `build / test / acceptance` TODO 项（未补全前直接 `init` 会被前置预检拦截）。
> 填好船长命令后，**务必拿一个必然失败的实现试跑一次**，确认其能返回非 `0` 退出码。一条恒返回 `0` 的船长命令会让评审形同虚设。完整问话逻辑与边界见 `references/首航问话.md`。（`--yes` 或非 TTY 环境下若缺必填项，向导直接打印缺失参数名并退出，绝不生成残缺半卡。）

### 2. 手动调度与续跑

```bash
# 1. 初始化任务卡集并演练
python3 scripts/aurora.py --repo <repository> init --file tasks.example.json
python3 scripts/aurora.py --repo <repository> dry-run
# 2. 执行单次航程与查看账本状态
python3 scripts/aurora.py --repo <repository> run --task <id>
# 长航次用独立发船：启动器退出或外层任务超时不会带走引擎
python3 scripts/aurora.py --repo <repository> run --task <id> --detach
python3 scripts/aurora.py --repo <repository> status --task <id>
# 主会话挂状态监听：状态变化、待签字、停滞、引擎中断都会输出事件
python3 scripts/aurora.py --repo <repository> watch --task <id> --follow
# 3. 晨间验收靠岸（交互式人工确认）
python3 scripts/aurora.py --repo <repository> commit --task <id> --yes
```

多张互不干扰的任务卡可并行（仅在 `ready_to_commit` 之前并行，靠岸 `commit` 仍须逐卡人工确认）：

```bash
python3 scripts/aurora_parallel.py --repo <repository> --jobs 2
# 全天候自适应：每批后重采样，自动续发；不看白天／夜晚
python3 scripts/aurora_parallel.py --repo <repository> --watch
# 内置轻巡狩：默认只读；--execute 安全拓宽航道
python3 scripts/aurora.py --repo <repository> patrol --execute
# 独立协调页：/coordination；默认首页仍是现有航海日志
# 常驻 GUI：启动器退出后继续存活；检阅完显式关闭
python3 scripts/aurora.py --repo <repository> view --task <id>
python3 scripts/aurora.py --repo <repository> view --stop
# 公开航务板
python3 scripts/aurora.py --repo <repository> board --json
```

自适应调度按实时负载、可用内存、磁盘、任务声明的 `resources.memory_mb/disk_mb` 与真实冲突计算并发。未声明资源按 640 MB 内存／512 MB 盘估算；升档立即跟随当前资源，资源变紧或检测到用户活动时立即降档；活动读不出记 `unknown`，不谎称无人使用。成本上限和超时时长不再强制独航；改执行器、显式 `exclusive`、同坞与资源组仍串行。磁盘按 `st_blocks` 真实块占用，Docker.raw 等稀疏文件不按逻辑上限虚算；平台无此字段时回退逻辑大小并标注。轻巡狩报告陈旧占位、疑似无进度与资源瓶颈；安全执行只清确死占位、回收终态且干净的 worktree、唤醒已满足依赖，**不杀进程、不碰脏树、不删 evidence、不卸载服务、不改系统设置**。每卡有版本化 `plan.json` 与重规划触发器；公开航务板只协调不裁决，`depends_on` 未满足时等待、满足后自动唤醒。

航程因分歧或耗尽重试进入 `stuck` 后，用 `--resume` 复用原 `worktree` 与已有代码继续推进：

```bash
python3 scripts/aurora.py --repo <repository> run --task <id> --resume
```

⛔ **切忌用 `init` 重跑搁浅任务**：`init` 重置整个卡集并丢失原有 `worktree` 绑定记录，再次 `run` 会报 `worktree already exists`。`--resume` 启动时比对验收标准指纹：验收条款改过就自动丢弃旧 worktree、按新验收重来；仅路径／命令／席次／尝试上限改变时保留 worktree、新起预算段。`--rework` 用于强制丢弃旧舱重来。

上一轮实现/build/test 已过、工作树指纹未变，或宿主交接单有效且本轮不跑实现器时，`--resume` 走**收尾直通**：不占实现器排队航道，日志记 `lane_skipped`；build/test/goal、独立评审、越界检查与船长签字照常。需要实现器参与时仍走原容量闸。航道不足只叠加 `lane_unavailable` 停因，保留上一轮 attempts、指纹与闸门证据。

### 长航次的主动播报与断点恢复

- `run --detach` 用新 session 启动引擎和监视器，stdio 写入日志；启动器被杀后引擎继续运行。`evidence/launch.json` 保存 PID、命令、日志和起始 mtime，登记锁＋真实 PID／run 锁双重查重，终态也不覆盖仍存活的 watcher。健康核对只认本轮新写入；JSON 真源原子替换。需要续跑时使用 `run --resume --detach`。
- 每次状态变化都追加 `.aurora/notifications.jsonl`；阻塞、终态、待签字、停滞和中断才发强提醒。`watch --follow` 输出同一事件流，可由主会话持续监听；默认 1800 秒无阶段心跳报 `stage_stalled`，可用 `AURORA_STALL_NOTIFY_SECONDS` 调整。监听只报告，不改状态或裁决。
- 在命令前设置 `AURORA_DESKTOP_NOTIFY=0` 可关闭本次本机弹窗，保留通知账、取件单和已配置的 `AURORA_NOTIFY_CMD`。分离启动的引擎与监视器继承此设置。详见 [通知与取件](references/notify.md)。
- 宿主首次进入待签字时，引擎立即把 build/test/goal、改动清单、现有票、缺口和签字／续跑／提交命令写入 `evidence/waiting.md`，同时输出到 stderr；`run --json` 的 stdout 仍是纯 JSON。
- 外层杀掉引擎且尚无回执时，`--resume` 只从成功实现或修复、其后的成功 build/test 活账恢复：命令必须一致，build/test 的测试前后指纹都必须等于当前工作树，且无漂移。恢复件记 `evidence/resume_plan.json`，保留 task／episode／逻辑 run 并生成新 launch／attempt，只免重跑实现器，build/test/goal/评审/宿主签字仍重跑；证据不足或工作树被改过就重跑实现器。⛔ 不凭静默或退出码猜测成功，也不伪造成功 receipt。

## 自检与验证

```bash
python3 scripts/selftest.py    # 期望全绿 PASS（用例数以 SUMMARY 输出为准，⛔ 不在文档里写死）
python3 scripts/aurora.py --repo . status --portable   # 换机器／换 agent 前查绝对路径
python3 scripts/aurora.py --repo . sources --task <id>          # 各来源读到哪（游标账）
python3 scripts/aurora.py --help
```

## 已知限制与工程边界

以下每条都是设计选择，不是待修的缺陷；使用前逐条知悉，⛔ 别把本件的承诺读到这些边界之外：

1. **无内置模型耦合**：不内置任何特定供应商或模型适配器；未配置实现命令时仅返回 `adapter_missing`，绝不伪装成功。
2. **本地接入有边界**：`commit` 默认把任务分支上未等价合入的提交 cherry-pick 到 `--repo` 当前检出的正本；不 push、不做远端 merge。`--no-land` 可只留任务分支。
3. **命令恒真防线**：`goal_check` 与 `feedback_command` 仅校验退出码与产物路径是否存在，无法从语义上阻止用户把脚本写成 `exit 0`（恒真）；本系统靠全量账本留痕约束，而非魔法拦截。
4. **评审席非投票制**：分歧判定为“多席结论不一致或任一席位给出 `split` ⇒ 整体判定为 `split`”，并非少数服从多数。评审席只有检测权、没有通过权，`split` 不额外阻断卡的状态，诊断留给人定夺；深度为 1 的双路分叉探索（L2）尚未实现。
5. **抖动归因局限**：`flaky_evidence` 仅比对同一命令在同一代码指纹下的 pass/fail 翻转记录，无法区分“代码本身不稳定”与“外部网络/资源抖动”；误判的代价仅为多触发一次评审席复核，不会导致错误放行。
6. **缓存未启用**：缓存机制（T1）尚未实现，账本 `source` 字段恒为 `live`（`cached` 为预留字段），重复执行相同命令不会跳过耗时。
7. **环境盲评边界**：串行评审席的“盲评”依赖本系统不向后席传递前席 `verdict`；但若卡上配置的外部命令自行读取工作区内临时日志文件，仍存在被前序结果干扰的可能。
8. **大文件指纹截断**：被测指纹仅计算 ≤512 KB 未跟踪文件的完整正文哈希，超出该体积的文件只记录文件名。
9. **续跑标准一致性**：`run --resume` 复用旧 `worktree`；启动时比对 `acceptance_fingerprint`，验收标准（acceptance／goal／goal_check）改过即自动丢弃旧 worktree 按新标准重来，`--rework` 用于标准没变仍强制重来。
10. **并行预算与资源组**：并行器的 `--budget` 仅为各卡预算上限之和的静态预检，不做实时 token 计量（真实开销需通过 `aurora.py meter --log <网关用量日志>` 回填 `cost_observed`，且该数值不参与状态裁决）；`resource_group` 漏标不会主动报错，其互斥串行仅在同一个并行器进程内有效——`run` 会探 `.lock` 把「同组已有人在跑」说出来，但只警告、不拒跑。
11. **全局副作用零观测**：白名单只管 worktree 内的路径。`pip install --user`、往 `~/` 下再下一份浏览器、改宿主解释器、写 `/usr/local` 这类动作既不触发 `outside_allowlist`、也不进指纹——它们看不见。要隔离只能由卡上的命令自己做（venv／容器／`PYTHONNOUSERSITE`）。
12. **游标与投递只是账，不是裁决**：`sources.json` 记的是「各来源读到哪」，`evidence/delivery.json` 记的是「外部动作发出去没有」；两者都只进状态显示与回执，⛔ 不进 `ready` 合取。游标写成什么（时间戳／行号／sha）由卡上的命令自己解释，本件不设重叠窗口；`deliver` 也不校验你报的状态真假——它把「记错」变成「留痕可查」。
13. **用户规则读不到就停，可选字段仍宽容**：`allowed_paths`／`protected_paths` 必须是「非空字符串列表」；卡内副本 `task.json` 存在却解析不了 ⇒ `run` 停 `hard_gate_unreadable`（退出码 8），⛔ 不退回默认值继续跑。但 `goal` 缺 `goal_check` 仍只是警告——**只对用户规则硬停，不对可选字段硬停**。
14. **任务状态可搬，但认领制不做**：`.aurora/` 全在仓库内、走相对路径（`status --portable` 可查），换 agent／换机器读 `status --json` 即可接手；但「先查有没有同类任务、有则认领」属于调度器，本件是单机 `flock` 执行器，不引入跨机注册表与租约。
15. **独立性只做得到「代理判定」，做不到「真独立」**：四档见 [3.1 独立性为什么值得单列](#31-独立性为什么值得单列三席-23-的统计前提)。默认 `cross_vendor` 按 `(provider, model)` 精确相等判同源，抓得到显性的伪独立，抓不到「同权重、不同壳」的隐性相关；`multi_session` 允许同源席但升级为全票一致，票打标 `same_vendor`，回执写明「本卡放行不含跨厂商证据」；`advisory_same_source` 把同源席降为建议票（pass/abstain 不计 quorum、fail 仍拦、零 quorum 即拒、阈值仍 2/3）；`single_model_serial` 只作建议、放行靠人签字。四档买到的都是「相关性被如实记账」，买不到「判断独立」。
16. **`status` 的航海日志是显示层**：只加不换，事实行与 `--json` 不变；`--plain` 可关。
17. **克苏鲁彩蛋是确定性显示层**：航程中途约 4%、搁浅约 22% 的卡会多一行「异象」；seed 由 `task_id＋state＋停因` 哈希，同一状态永远同一句（⛔ 不是真随机，⛔ 不进裁决、`--json`／`--plain`／回执里都没有）。`AURORA_CTHULHU=always|never` 可强制。

## 许可

Apache License 2.0。详情见 `LICENSE.txt` 与 `NOTICE`。
