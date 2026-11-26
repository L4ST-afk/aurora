# 变更记录

## 1.29.4 — 2026-11-26（abstain 不算通过票；改标准自动重开预算）

**1.29.4 补记（评审桥）**：`acceptance_of` 原先只在「传进来的仓库」里找 `.aurora/tasks.json`；
卡在 worktree 里评审时那里是空的，评审席四轮都收到「验收条款整节为空」→ 全 abstain。
现用 `git rev-parse --git-common-dir` 反查主工作树再读卡集（⛔ 不猜层级）。


两件「读数骗人」的事，都出自 `lescio-band-p1` 这张卡：

1. **`legacy_all` 只认退出码** ⇒ 评审席明明写了 `{"verdict":"abstain","reason":"diff 截断"}`，
   结算还是 `review=pass`。于是出现过「两席全 abstain，卡却记 pass、判 attempts_exhausted」的假通过。
   现在按票面判：`fail` ⇒ 不通过；`abstain` ⇒ **不是通过票**（停因 `reviews_vote`，等换席或补证据，别去改代码）；
   `pass` / 取不到票面 ⇒ 记通过（保留旧行为，`print('review pass')` 的脚本照样能用）。
   回执新增 `review_votes`，`pass` 是有票的 `pass`。
2. **「改标准会重来」是句空话**：`acceptance_fingerprint` 只含验收/goal，人把 `allowed_paths` 补上再 resume，
   指纹没变 ⇒ 预算不换段、仍判「已达上限」。现在加 `standard_fingerprint`（验收＋路径边界＋命令＋席次＋实现席＋max_attempts），
   逐段记在账本 `episodes[].standard_fp`。标准变了就**新起一段预算**（`reason=standard_changed`），
   ⛔ 但**不丢 worktree**：放宽路径不是「旧代码作废」。验收真变了才走原来的 `acceptance_changed`（会重来）。

**踩到的坑（写进代码注释了）**：「预算用尽」那条回执会被下一次 resume 重写成**当前**标准，
拿它当「上一份标准」会把证据自己抹掉——所以对比正本是账本里的 `episodes[].standard_fp`，不是回执。

**自检**：`selftest` 243/243（新增两条：全 abstain 必须停在 `reviews_vote`＋票面留痕；标准变更必须重开预算且不出现「已达上限」）。
## 1.29.3 — 2026-11-26（评审桥：让评审席真看见改动）

**事故**：`lescio-band-p1` 一张卡连触两次「两席 abstain」——perch 说「第三次同一处截断，四个代码文件原文全缺」，
loomy 回 504/429。人是照着提示改了实现、跑了闸门，票却白花：**不是活没干，是证据没递到**。
逐条查下去是四件事：

1. **整段切**（1.29.1 遗留）：perch 走 CLI 传参，超过上限只能截；早先拼好一整段再 `[:14000]`，
   diff 排在证据之后，次次切在同一个字 ⇒ 三连「原文全缺」。改**分段配额**：头部/验收/改动清单/证据/diff/文件正文
   各有一份预算，谁超谁自己截并留标记。
2. **平分又白给**：13 个文件平分 5.5K，每个 200 字符，评审席看到 13 个「本文件截断」。改**验收条点名的文件优先**，
   点名的 6 个给足，其余只列首行。
3. **证据瘦身**：账本同一行常打两遍，全塞进去等于把预算烧在重复行上；改为只留能判条款的行
   （读数/闸门结论/降级/JSON），且 `evidence/` 下**所有**小文本文件都带上——宿主手跑的 live 产物
   （如 `c-degrade.txt`）早先因「只认四个固定文件名」被漏，评审席自然判「无 live 证据」。
4. **通道情绪**：perch 的 `ok=false + error=…busy…` 和 loomy 的 429/5xx 早先一律记 abstain，
   看着像评审席不表态。改为**退避重试**（perch 45/90s、HTTP 30/60s），仍失败才 abstain 并写明状态码；
   `--ref <sha>` 新增，供已 commit 的卡评「该提交相对父提交」——早先 commit 后工作区是干净的，
   一张票连 diff 都没有。

**教训**：评审 abstain 先查桥（卡在哪、切在哪、缺哪段），别先怀疑实现。
## 1.29.2 — 2026-11-26（rework 不许静默吃掉未提交改动）

**事故**：`lescio-corpus-p0` 第一轮 test 挂在「路径写错」这种小事上，按提示 `run --rework` 重来——
`git worktree remove --force` 把整棵 worktree 删了，而 `implementer: host` 下宿主刚写的四个新文件
（抽取脚本、语料 JSON/MD、覆盖闸）**还没 commit**，一起没了。代价：全部重写一遍。

**改法**：删 worktree 之前先看 `git status --porcelain`；有未提交改动就整棵拷到
`<task>/evidence/rework-backup-<时间戳>/`（跳过 `.git`），并在日志里点名「⛔ 将删除 N 处未提交改动，已备份到 …」。
备份失败也不拦人（rework 是人明确要的），但日志记 `!` 一行，让人知道东西会丢。

**教训（对卡）**：`test_command` 在**仓库根**跑，不是 skill 目录——写闸门串必须自带
`cd skills/<skill> && …`，否则第一步就 `can't open file`，白烧一次 attempt。

## 1.29.1 — 2026-11-26（评审桥：找得到卡、看得见改动、读得懂回包）

**起因**：`lescio-cfallback-p0` 首轮两席都 abstain，理由三条都不是「活没干」，是桥没喂到：
验收条款段为空、四个脚本「零 diff」、perch 回包被当成「没有合规末行」。逐条查证后修五处。

- `task_dir()`：评审命令的 cwd 是**卡的 worktree**，`.aurora/tasks/` 却在主仓 ⇒ 原先只认 `AURORA_REPO`，
  找不到卡就没有验收条款、没有 evidence。改为从 work/repo 各上溯 5 层找 `.aurora/tasks/<id>`。
- `acceptance_of()`：主仓 `.aurora/tasks.json` 读不到时回落读 `<task>/task.json` 里的 `acceptance`。
- diff 改**逐文件**：原先 `git diff HEAD` 一刀切截 24000 字，排在后面的脚本整段被切掉，
  评审因此判「零 diff」。现在每文件各给一份预算，未跟踪的新文件点名并附正文（`git diff HEAD` 看不见新文件）。
- perch 回包键：正文在 `assistantText`，不是 `text/content/output`。取不到就回落成整个信封 ⇒
  末行永远不是 JSON ⇒ 无条件 abstain。
- perch 提示词截断后再**接回末行要求**（原先 `prompt[:14000]` 把末尾「末行只输出 JSON」砍掉，
  模型给了大段分析也白判）。排障加 `AUR_BRIDGE_DUMP=<路径>`（只在显式给 env 时落模型原话）。

**验证**：同卡用修好的桥复跑 perch：由「模型未给出合规末行」变为给出实质意见——
「L8 判据已见 diff 且三型红成立，但 selftest 负例零 diff、四脚本仍无 live 实跑」→ 仍 abstain。
⛔ 这条 abstain 是**真意见**，不是通道故障：卡上 test 只登记了 `selftest.py` 一条命令，
其余闸是我在宿主侧实跑、写进交接单的「自述」。下一张卡要把多闸串进 `test_command`，账本才有 live 行。

## 1.29.0 — 2026-11-26（宿主实现模式 + 评审桥加固 + 超时漏杀修正）

**用户令**：「全批。并针对本次天明渡的运行情况，对天明渡做出优化。」

**起因（真事故，两次零落盘）**：`lescio-metrics-p0` 派给水手席（Loomy `loomy156/spark-x2.6` 脑 ＋ `opencode` 手）。
① 无 TTY、无 `--auto`：11 分钟 `no_assistant_text`，worktree 零改动；② 伪 TTY ＋ `--auto`（32 号档配方，先在
`/tmp/oc-test` 冒烟确认能写盘）：跑满 `timeout_seconds=1800` 被 `exit -9`，worktree **仍零改动**。原因是每回合
约 2 分钟，30 分钟走不到「写文件」那一步 ⇒ 它只能当脑，不能当手。

- 新增实现席第二态 `implementer: "host"`（`aurora.py`）：预检不再要求 `implement_command`（`adapter_missing`
  只对非 host 卡生效）；实现阶段 ⛔ 不跑命令、不写假 `step`，等 `evidence/implement.done.json`
  （`files_changed`／`gates`／`why_host`）到场后 `run --resume` 续 build/test/评审；没有交接单就停在 `implementing`、
  退出码 3、`result.md` 写明缺什么。新停因 `host_implement_required`／`host_handoff_invalid`。
- 新警告 `slow_brain_timeout`：实现器是外部模型且 `timeout_seconds < 3600` 时提示「慢脑配短超时＝钱白花」——
  把这次事故固化成卡面提醒（⛔ 不拦，慢脑也可能只是在等网络）。
- `review_bridge.py` 加固：`--evidence auto` 自动拼 `.aurora/tasks/<id>/evidence/` 四件（`result.md`／
  `ledger.jsonl`／`implement.done.json`／`verdicts.json`）。`perch` provider 自动加「禁工具跑命令」前缀并把
  `stdin` 置 `DEVNULL`（不置就挂死在「等待标准输入」），提示词截 14000 字（超了它在非交互下直接超时）。
- `crew.py` 修一处误杀：`probe_review_capability` 曾把 `review_bridge.py --provider perch …` 里的 `perch`
  当执行器，判「没写 `--mode`」拒卡。现在先认桥（桥自己读 diff／证据，能力在桥这侧），perch 裸跑仍要 `--mode agents`。
- `run_command` 修一处真漏杀（**这条正是自 1.28.0 起一直挂着的 `timeout terminates descendants`**）：旧逻辑只在
  「父进程还活着」时才补 `SIGKILL`；实测 macOS ＋ Python 3.14 下父被 `SIGTERM` 收掉后**孙进程仍留在同组继续跑**
  （孙 1.5s 就落盘，5s 宽限足够它写完）。改为：`TERM` → 宽限 0.6s → **无条件对整组补 `SIGKILL`** → 收尾 2s。
- 船员正本 `.aurora/crew.json`：水手席定位改 `writer_only`（长文／改写／批量文本），新增 `implementers`
  段写明 host 契约与慢脑教训；备份 `.bak-20261126-pre-hostmode`。
- 自检 ＋5（host 卡过预检／无交接单停 exit 3／桥不被误判／裸 perch 仍拒／超时漏杀）⇒ **241/241 全绿**
  （长期挂项已修，非豁免）。卡集新增 `lescio-cfallback-p0`（P0-2，host 实现）。

## 1.28.0 — 2026-11-26（豆包模式：一席一会话，档位可核）

**用户令**：「可以把这种使用豆包相关模型的经验，内化成天明渡的豆包模式。」「全批。」

**起因**：本轮换船员时把「CLI 只有一个全局档」误当成「豆包只有一档」。用户指正：豆包 App 的
GUI 能并行开会话、各选各档。于是限制从「豆包的能力」退回「CLI 的参数边界」，设计要改。

- 新增 harness `doubao_gui`（`crew.py`）：命令带 `AUR_GUI=1 AUR_SEAT=… AUR_TIER=…` 即认；
  命令本体仍是 `cli-anything-doubao ask` ⇒ 浅探活查 exe、界面卡死时还能降级 CLI。
- 落档改由「会话头部模型标签」核：读回文件末行 `__AUR_LANDING__{"provider":"doubao","model":"<标签>"}`
  ⇒ `_landing_from_output("doubao_gui", …)` 真读到模型名，⛔ 不拿下发的 `tier` 顶替。
- 探活新增第四态 `needs_gui_probe`：子进程核不到档位时**不假 ok、不判死**，交由宿主读界面补核；
  `needs_reassign` 把它归入警告（与 `landing_unverifiable` 同档处置）。
- 文档：新增 `references/doubao-mode.md`（两通道对比、GUI 派活七步、三态表、串台／焦点抢占／档位被改／
  CDP 未开四种失败处置、降级链、当日实测证据），`SKILL.md` 船员段加指向。
- 自检 ＋4 条（GUI 与 CLI 分流／标签落档／拒造假并交宿主／待核放行不拦），**236/237**
  （唯一挂项仍是既有 `timeout terminates descendants`，macOS 无 `timeout` 命令，与本批无关）。

## 1.27.2 — 2026-11-26（参数来源标明＋公式归塔，清掉第二真值源）

**起因**：反哺判到一半，`禅院塔 §2.197` ④ 反过来纠了我一处——「手上没有返工率数据就明说缺这一项」。
`advise` 里 `p` 的来源写了（「历史样本不足，按 0.5 先假定」），但返工倍数 2.0 只以数字活在算式里，
读者会把假定当实测。

- `forks advise` 现输出 `返工倍数 N 来源：…`，三态：`未实测，按 2.0 假定`／`命令行给定`／
  `命令行给定（闸能抓住，压到 1）`；`--rework` 缺省改为 `None`（由函数判「假定」，不再由 argparse 冒充真值）。
  自检 ＋3 条（假定被标／命令行被标／闸压到 1 被标），**232/233**。
- **公式与临界值搬回正本**：算形态成 `禅院塔 §2.197` 判据⑤，本件 `forks.md` 与 `SKILL.md` 只引编号，
  ⛔ 不再复写（同一编号两个正本＝迟早漂）。同轮反哺落 `禅院塔 §2.394`（前提不成立时结论必须被覆盖）。

## 1.27.1 — 2026-11-26（会算账的种树：费效比＋预判＋隔期对账）

**用户令**：「参照 禅院塔／教院塔 找一个费效比甜蜜点。（比如试着判断用户倾向于做哪个选择之类？）」

**新增 `forks advise`（值不值得分）**——判据照两张真卷，不复写判据句：

- `禅院塔 §2.141`（探测按信息增益÷代价排序，拿到证据就停）→ 分叉是探另一条路，不是「能跑就都跑」；
- `禅院塔 §2.197`（比价比做完一件事的总开销、含返工，⛔ 不比单价）→ 算式：单臂 `1+p×返工`，分叉 `2+簿记`；
  临界 `p*=(1+簿记)/返工`。三档实测：闸能抓住的错 p*=1.15（几乎永不分）、静默错返工 2 倍 p*=0.57、
  静默错且口径进成品（返工 3）p*=0.38（该分）。
- **预算不够两臂时算式作废**，只报「不分」，⛔ 不许与「⇒ 分」同屏并存（旧版真出现过，已修）。

**新增 `forks predict`（猜用户会往哪边改）**——只当过闸臂之间的 tie-break：

- `split --ta/--tb` 给两臂打标签（如 `贴口径,保守`／`最小改动`）；每条用户改判落 `.aurora/forks.json`，
  记默认臂、所选项、两侧标签与当时预判。
- 先验＝标签历史计数＋拉普拉斯平滑，**分母取该标签在两臂上出现过的次数**。
  旧版只数默认臂，`贴口径` 命中率被算成 2.5（>1）——真 bug，已修；实测修正后 0.83／0.83／0.17。
- 红臂永不被预判；无历史时直接拒绝（「没有历史标签，⛔ 不硬猜」），退出码 1。

**新增 `forks audit`（隔期对账）**——教院塔口径：预测＝预登记，先落纸再兑现，事后⛔ 不许改口。
统计改判率与预判命中率，**样本 <3 次不报率**。

自检 221/222 → **229/230**（＋8 条：advise 三档／预算强制不分／split 记标签／predict 无历史拒绝／
predict 只挑过闸臂／audit 记改判／audit 先验恒 ≤1）。唯一挂项是既有的 `timeout terminates descendants…`，与本批无关。

**体量**：SKILL.md 曾顶到 500 行硬限，已把上限表从正文删掉（机制卷 §二 已有同表，属重复），现 **494 行**；
下一次加内容仍须先下沉。

## 1.27.0 — 2026-11-26（有限二叉树：口径未定时自己往下走）

**用户令**：「天明渡 应该有一个现成有限二叉树机制，在这类口径出现而用户没有决策的情况下，
自行继续下去有限的分叉任务，最后都一并交由用户选择。」

**新增** `scripts/forks.py` ＋ `aurora forks` 七个子动作（plan／split／set／list／status／choose／close）：

- 上限写死在代码里：二叉、深 2（≤4 叶）、每卡 3 棵树、每臂 2 轮尝试；越界一律退出码 3 并给 fix。
- 默认臂按 `score_leaf`（过闸 > 告警 > 红，再比尝试／成本／深度）自动挑，`decision.by=crew-default`；
  **两臂都没过闸就不挑**——那题本身没解，交回用户。
- `close` 必打整棵树＋一张选择题，⛔ 收束不等于定案；改判要 `--redo --reason`，留痕不覆盖。
- 树住 `.aurora/tasks/<id>/forks/`，⛔ 不渗进卡账本；动作写 `loop.log`。

**同时**：SKILL.md 首次接入／来源游标两节下沉到 `references/first-run.md`、`references/sources-and-delivery.md`
（原文照录，只留摘要），因新节使行数逼近 500 硬限；现 496 行。

**实测抓的 bug**：深度闸原用 `count(".")` 判层，`"1.1"` 只有一个点被算成第 1 层，第三层照样放行——
已改按段数，并加自检用例。自检 221/222（唯一挂的是既有 `timeout terminates descendants`）。


## 1.26.2 — 2026-11-26（镜像默认开：看不见的日志等于没写）

**用户令**：「把这个航海日志实时打印的特性默认打开。」

**改法**：`1.26.1` 的 stdout 镜像原本要显式 `--log-stdout` 才开——而在豆包这类 GUI harness 里
stderr 是被整条丢掉的，**默认关就等于默认真看不见**，等于什么都没改。现在把默认翻过来：
`mirror = 默认 True`，关法三条 `--no-log-stdout`／`AURORA_LOG_STDOUT=0`／`--quiet`；
`--json` 时仍无条件关（stdout 留给机器读）。`--log-stdout` 这个开关保留，只为兼容既有脚本。

**验证**：真跑 `set_echo(True, True)` 一行日志 → stdout 与 stderr 各出现一次；关镜像后只剩 stderr。
`--version` 1.26.2。


## 1.26.1 — 2026-11-26（豆包当船员通道：接上 harness ＋ 给 GUI 会话补航海日志的出口）

**背景**：这一轮真派了一张卡（爱学伴工作台 P1，假斜体＋死令牌），四席全压在豆包上跑。暴露出两个坑，
都不是代码写错，而是**豆包这两个字没被认出来**。

**① harness 不认识豆包。** `crew assign` 四席全部报「不认识的 harness，无法构造探活命令」——
`_harness_of()` 只认 perch／relay(:8994)／opencode／mcode。补三处：`_harness_of` 认出
`cli-anything-doubao`（包装脚本名必须字面带这个词，探活按命令首个词认人）；`_build_probe_command`
发最小问；`_landing_from_output` 认豆包回执（只有正文＋「· 用时／后端 applescript」，无 provider/model）
⇒ `("doubao","",has_text)`，`probe_model` 放它走 `landing_unverifiable`（记账放行，不当不可用废席位）。

**② 航海日志在 GUI 会话里看不见。** 根因与 1.25.1 不同：那回是 `run` 没调 `nautical_block()`；
这回是 `log()` 明明每行都打到 stderr（`flush=True`），可**豆包会话只把 stdout 当回执**，
stderr 整条流被丢掉——日志写进了 loop.log、屏幕上一条也没有。修法两条腿：
`--log-stdout`（环境变量 `AURORA_LOG_STDOUT=1` 可常开）让每行镜像一份进 stdout，`--json` 时强制关；
新增 `aurora logs --task <id> --tail N [--since …] [--json]`，只读 `loop.log`／`task.json`，
头部给 `船位／阶段`（stage 三级兜底：task.json → receipt.json → `loop.log` 里 `blocking=` 的收尾行）。
理由：GUI 的 exec 面板天生拿到完整输出才回，**「实时滚动」在这个载体上不可能**，能给的只有「随时能查」。

**验证**：`aurora logs --task wb-typo-p1` 在镜像仓实测输出「船位 stuck · 阶段 blocked:reviews_vote ＋ 末 3 行」，
`--json` 同源；`--version` 1.26.1；selftest 208/209（唯一挂的是既有那条
`timeout terminates descendants in the command process group`，与本轮无关）。

**落地代价（诚实记一笔）**：豆包 CLI 无 `--model`，四席模型只能在 App 的模型档里逐会话手点；
三席评审（Kimi K3.1 Pro 54.34＋15.66／DeepSeek V4.1 Flash／Qwen 4 Max 127.55，平台计数口径）全部 pass，
票面证据链比先前云主机那轮扎实得多——它们真读到了本机 worktree。


## 1.26.0 — 2026-11-25（新增通用 skill 体检入口 verify-skill）

**问题**：天明渡已有 `verify-lite` 校验判据层快照，但手上更多是普通 skill 目录——
外发、打包、交给别人之前要体检的那套八项交付面，判据正本在太玉洞 `delivery_check.py`，
却没有一个统一入口。用户得自己记那串路径，或绕去灯盏糕。

**修法**：新增薄壳 `scripts/check_skill.py`，把 `aurora verify-skill --repo <skill目录>`
转给太玉洞体检器，判据一行不复制（写代码的不批自己）。复用现成的 `PASSTHROUGH`
机制与 `--repo` 约定，注册 `verify-skill`。体检器定位沿用灯盏糕的 `SKILL_AUDIT`
约定：默认找同级太玉洞，显式指空不回落、找不到硬失败退出 2（fail-closed）。
支持 `--report <回执.json>` 与 `--internal`（本机型档，P7/P8/P10 降为按设计不外发）。

**验证**：selftest 加 H 批 5 条（注册／指空 fail-closed／默认定位／非 skill 目录退 3／
透传退出码原样），209/209 全过；端到端 `aurora verify-skill --repo 对鸟外发版` 八项全绿。

## 1.25.1 — 2026-11-25（航海日志终于接到 run：靠岸也有船位／星位／天光）

**问题**：用户反复报「航海日志没显示」。前几轮一直在修 `log()` 的实时回显（探活缓存、心跳语气、
大字段刷屏）——那些都改对了，但都不是根因。根因是：系统里有**两个**都叫「航海日志」的东西，
用户要的是 `nautical_block()` 那块船位／星位／天光语气块，而它**只挂在 `status` 上**（1513 行），
`run` 路径从来没调用过。run 跑完只有「靠岸说明」，没有航海日志块。

**修法**：给 `nautical_block()` 加 `label` 参数（默认 status，run 传 run），标题随之变成
「—— 航海日志 [run] ——」。在 `run_task` 靠岸报告之后、`--json` 分支之前接上同一块：
`save_task` 刚把最终 state/evidence 写回 task.json，读回来喂给 nautical_block，来源账与投递账照 status 取法。
⛔ `--json` 不打（stdout 留给机器）；`--voice plain` 时返回空列表；读不到不报废靠岸。

**验证**：真跑 `run --task hello-aurora --rework`，stdout 在靠岸说明后确实出现完整
「—— 航海日志 [run] ——」（船位/星位/天光/呼号），rc=0。selftest 加 H 批 3 条锁住 label 切换、
plain 返回空、run_task 源码接入点。自检 201 → 204。

## 1.25.0 — 2026-11-25（天明渡补上判据层的验证侧：verify-lite）

**问题**：禅院塔·籁是判据层快照，按它自己的 AGENTS.md ⛔ 不放运行层代码——于是它**没有也不该有**
自检脚本。可它恰恰最需要机判：113 条四段式条目、17 卷计数、中英 README 同步、脱敏边界，
任何一处漂移都是「快照说一套、文件是另一套」。用户点出「验证侧还不够强」，属实。

**新增 `scripts/check_lite.py`（七道机判闸）**：
1. 结构闸：每条必须有「问题/机制/证据/判据/脱敏说明」五段；
2. 编号闸：每条必须有「原编号 §N · 脱敏风险 低/中/高」注释（合并条 §N·§M 亦认）；
3. 计数闸：每卷卷首「本卷 N 条」== 实际条目数；
4. 总量闸：各卷条目之和 == 中英 README 声明总数；
5. 目录闸：中英 README 目录表逐卷条数 == 实际；
6. 脱敏闸：判据正文命中内部项目名/路径/模型名/日期指纹即报（定名卷豁免）；
7. 同步闸：中英 README 声明总数与目录卷集合一致。

**接入**：`aurora.py` 的 PASSTHROUGH 加 `verify-lite`，透传给 check_lite，`--repo` 指向被校验仓。
用法：`python3 scripts/aurora.py --repo <籁仓库> verify-lite`。⛔ 只报不改。

**验证器自身可证伪**：selftest 加 G 批 8 条——干净快照全绿，逐闸注入漂移（删段/非法风险值/
卷首计数不符/内部路径/README 内部项目名/中英总数不一致）确认每道闸真会红，并确认 README 里
合法的快照日期不误报。防止它自己变成「恒 0 的检查器」（籁 §02b 明令禁止的形态）。自检 193 → 201，全绿。

**首跑即抓到真泄露**：验证闸上线第一次跑外发体检就拦下 2 处硬拦——README 中英两版把另一座
未开源内部项目名写进了定名段（`Quojuta`）。已泛化为「同族的另一座塔」，保留「共尾取音」的判据逻辑。
这正是「验证侧不够强」的实证：这条泄露在快照里躺了很久，此前无人机判。

**顺带补数据**：籁里 §2.103、§2.266 两条原有条目缺「脱敏说明」，就地补齐（脱敏风险低、读数通用）。

## 1.24.0 — 2026-11-25（航海日志看得见：探活复用缓存 + 等待也有船在动）

**问题**：换船员后每次 `run` 开头要真跑四个模型探活，实测花 76 秒，屏幕全是
「还在跑，已等 Ns」心跳——用户报「航海日志没有显示」。日志其实在写，只是被探活噪音淹没。

**一、探活结果缓存。** `run` 前的船员闸改用 `probe_cached()`：给四席 command+model 算指纹，
配置没变且 15 分钟内探过就复用，跳过真跑。⛔ 配置一变指纹立刻变，缓存自动失效，
不会拿旧体检结果骗人。实测：第一次 run 真跑写缓存，第三次 run 256 ms 完成（原 76 s）。
缓存写进 `.aurora/crew.json` 的 `probe_cache`（运行时文件，不进版本库）。

**二、等待时也有船在动。** 探活心跳文案从「还在跑，已等 Ns」改成「测深中，已等 Ns（船未搁浅）」——
⛔ 只写船此刻的样子与已等多久，不猜结果、不报裁决。

自检 190 → 193（指纹稳定/变更、缓存命中复用、配置变更失效）。

## 1.23.0 — 2026-11-25（三席换 harness；探活认各自回执；落档不可自证要记不要拦）

**一、三席换人（用户令）。** 大副改 `mcode` 的 M3、二副改 `perch-deepseek-v4.1-flash`、
水手改 `oc-loomy-spark`。实测三席都能跑，但落档姿势各不相同：
- 大副 M3：`mcode exec` 本身 401 派不动（本地AI通道 43 号档 §七），唯一可跑姿势是经
  `:8994` relay 直发 Anthropic Messages。命令用 `AUR_PROMPT` 传 prompt、`python3 -c` 内联调用。
- 二副：perch `--model deepseek-v4.1-flash`，落档 `openrouter/deepseek/deepseek-v4.1-flash`。
- 水手：opencode `--model loomy156/spark-x2.6`。

**二、`probe_model` 按 harness 分派。** 旧版只认 perch 的 `contextSnapshot`——mcode relay 和
opencode 的回执形状完全不同，会判假阳性或假阴性。新增 `_harness_of()` 按命令内容识别
perch／relay／opencode／mcode 四路，各自构造探活命令、各自读落档字段（§2.389「答案在哪个字段」）：
- relay：评审命令 print 裸正文（票能被 `extract_assistant_text` 抽到），探活时加 `AUR_PROBE=1`
  多打一行 `__AUR_LANDING__{...}` 供落档核验。
- opencode：实测 `--format json` 的流**不带任何模型身份字段** ⇒ 跑通也只标 `landing_unverifiable`，
  ⛔ 不把「命令里写了 --model」当成核过（§2.384）。
- mcode CLI：探活直说 401 不可用并指向 relay 配方，不真跑。

**三、`landing_unverifiable` 放行但记账。** `needs_reassign` 旧版把所有 `ok:False` 都当「不可用」拦
run。落档不可自证不是不可用——是「跑通了、有正文，但该 harness 不报身份」。现在单列这类：
放行 run、把「不可自证」记进原因列表供上层警告；真不可用（找不到可执行文件等）仍拦。
⛔ 两件事不能混：混了要么废掉能用的席位，要么中假阳性。

**四、`_first_token` 与 relay 探活命令的引号坑。** `_first_token` 旧版 `cmd.split()` 会把
`AUR_PROMPT="含 $PWD 的长串"` 拆碎、把 `$PWD` 当首词 ⇒ 判「找不到可执行文件」。改为先用
`_top_level_quoted_spans` 抠掉引号串再取词。`_build_probe_command` 的 relay 分支同理：正则的
非贪婪匹配会在 prompt 里转义的 `\"`（评审票 JSON）处提前闭合，留下半截垃圾 ⇒ shell 语法错；
改用引号跨度定位 `AUR_PROMPT` 的值，只换它、不动 `python3 -c` 的代码。

自检 184 → 190（新增 6 条：harness 识别、relay 落档标记、opencode 不可自证、mcode 401、
转义引号不截断、不可自证放行/真不可用拦）。`crew probe` 三席落档核实，全链通。

## 1.22.0 — 2026-11-25（跑的时候看得见；票面优先于退出码；静默期也有日志）

**一、`run_command` 重写：流式回显，不再阻塞。** 1.21.0 让 `log()` 回显了，但那只覆盖 aurora
自己说的话。**子进程的输出仍然被 `communicate()` 吞住**——进程跑多久，屏幕就静多久。
2026-11-25 实测：评审席跑 300 秒，屏幕上 300 秒一个字都没有，人以为卡死了；而 `loop.log`
事后看内容完整。**「日志写进文件」不等于「看得见」**。现在起读线程逐行读 stdout，
每行立刻打到 stderr 并 flush，只留尾部 8000 字进缓冲区；回显带阶段前缀（`│review ...`），
长滚动里分得清谁在说。⛔ 不用 `select`（Windows 上不能用于管道）。`AURORA_ECHO=0` 可关。

**二、评审阶段有自己的时间预算。** 同一次实跑里，实现 102 秒过，评审 300 秒被杀 ⇒ 记成
`review=fail`。这不是「评审不合格」，是「评审没跑完」。新增 `review_timeout_seconds`，
缺省取 `timeout_seconds` 的 **3 倍**；`review`／`acceptance_review`／`panel` 三个阶段都走它。
⛔ 「慢」与「不合格」是两件事，混在一起就会把好产物判死。

**三、角色名模糊解析（`crew_resolve.py`）。** 用户不必记 `provider/model` 全名，也不必拼命令。
`aurora crew assign --say "船长用 gemini" --say "大副随便"` 就行。内化自本地AI通道 38／45 号档三条判据：
①**在册 ≠ 可调**（清单里有名字不代表现在能派，真落档只认回执 `contextSnapshot`）；
②**旧 id 漂移**（`longcat-2.5-preview-free` 已改名 `longcat-2.5-free`，给提示不判死）；
③**静默回退**（有的桥对不可用模型回 `ok:true` 但落档不是你要的，所以必须比对 provider/modelId）。
`--dry-run` 只把「我读成了什么」摆出来，不落盘不探活。

**四、harness 检测与模型推荐（`crew_harness.py`）。** 用户通常只装一个 harness，他说的模型名
是那个 harness 里的。新增 `aurora crew models [--role captain]`：认当前 harness（PATH + 环境变量）、
现取该 harness 的模型清单（perch 对未知模型名会把整张表吐在报错里——不需要额外命令、不需要登录态）、
按角色给推荐（评审席偏强推理档，实现器偏快档）。⛔ 只给候选，不判可用；**清单外的名字照样能填**。
交互选角也改了：先报「你手上有什么」，模型那一栏可以填编号、填名字、说「随便」，或直接回车自己拼命令。

**五、`_build_probe_command` 修引号截断。** 旧版只找第一个 `"` 再找配对，任务串里若含 JSON 示例
（`{"verdict":"pass|fail"}`），配对会在内嵌引号处提前断开，替换出一段被截断的命令 ⇒ 探活回
「无输出」⇒ 好模型被判死。现在扫出所有**顶层**引号串，取最长的那个当任务串。

**六、票面优先于退出码（第五层假阳性，也是第一层假阴性）。** 旧版只在退出码 0 时才去读评审票。
但 `perch run` 的退出码是它自己的约定（2 = 有工具调用失败或被拦），跟「评审席判了什么」无关。
2026-11-25 实测：gemini 船长逐条核了 7 项 acceptance、跑了夹具、末行明确 `{"verdict":"pass"}`，
而 perch 退 2 ⇒ 票被丢掉 ⇒ 记成 `review=fail` ⇒ **好产物被判死**。
前四层都是「没跑被读成通过」，这一层反过来是「跑了且通过被读成没通过」。
现在无条件读票；退出码只在没读到票时区分三种情形：`reviewer_timeout`（没跑完，不是不同意）、
`no_matching_vote`（跑完了但没说票）、`command_failed`（真起不来）。

**七、长输出头尾都留（`smart_keep`）。** `perch run --json` 的输出顺序是「正文在前、
contextSnapshot 在后」，而旧版 `output[-8000:]` 只留尾部 ⇒ 评审席说了什么被 token 统计整段挤掉，
账本里只剩 `"inputTokens": 18401` 这类数字。**评审的理由比它的 token 数重要得多。**
现在头留 60%、尾留 40%，中间插一行说明截了多少字。

**八、静默期也有日志（用户令）。** 光流式回显不够——子进程自己也可能几十秒不吐一个字（模型在想）。
新增心跳线程：静默超过 `SILENCE_TICK`（默认 45 秒，`AURORA_SILENCE_TICK` 可调）就吐一条。
内容两类：① 沿途风景（复用 ATMOSPHERE 池）；② **阻塞本身变成日志**——迷雾打转、海带缠桨、
锚链卡住、搁浅等潮。⛔ 这一层只写「船此刻的样子」，不写「任务失败」「判据不过」——
那是裁决层的事，日志层抢着下结论就会变成假信号（§2.385 同族）。

**九、自检 164 → 184。** 新增 20 例：随口说解析、随便给候选、旧 id 漂移提示、生成命令无裸引号、
探活替换抗内嵌引号、harness 检测、长命令边跑边回显、评审单独预算、长输出头尾都留、
静默期吐日志、阻塞日志不抢裁决层的活、正文从 JSON 信封里取出、无正文时报 error、
普通输出不被当信封拆、抽取先于截断。

**十、正文抽取（第六层，2026-11-25 实跑抓到）。** `perch run --json` 的顶层字段是
`{ok, status, prompt, cwd, threadId, runId, durationMs, assistantText, events, segments,
contextSnapshot, error}`——**模型说的话在 `assistantText`**，而 `contextSnapshot` 一个字段
就占整个 JSON 的 **96%**（实测 200,714 字里 147,897 字）。前五层一直在修「怎么截这段
JSON」，可**根本没打开装答案的那个字段**：头尾都留，留下的全是 lane 清单和 token 账，
评审正文一个字也进不了账本。新增 `extract_assistant_text()`：整段是 JSON 就取
`assistantText`；没有正文就把 `error` 捞出来（⛔ 不让人对着空账本猜）；不是 JSON 就原样
返回（⛔ 不把普通命令输出当信封拆）。原始 JSON 另存 `raw_output`，事后可核。
**教训：先确认答案在哪个字段，再谈怎么截。截断策略救不了没读对的字段。**

**十一、孤儿态可续跑（真 bug）。** 进程被外部 kill（Ctrl-C、`pkill`、机器休眠）后，卡会停在
`fixing`／`implementing`／`reviewing`／`testing`／`building` 这类「正在跑」的中间态，
而 `--resume` 只认 `stuck` ⇒ **这张卡永久卡死**：`run` 说「只有 pending 可进」，`resume` 说
「不是 stuck」，人只能去改 `task.json`——那正是本件明令禁止的绕过。现在 `--resume` 接受
中间态并明说「上一轮在 X 被中断，不是 stuck」。另：`--rework` 可越过 `ready_to_commit`
（它的语义就是「丢掉旧 worktree 重来」，⛔ 不该被「你还没签字」拦住；裸 `--resume` 仍拒）。

**十二、心跳取状态的路径写错过。** `_record_getter()` 原读 `.aurora/state.json`，实际状态在
`.aurora/tasks/<id>/task.json` ⇒ 心跳永远拿不到 state，`blocked_line()` 恒返回 None，
**日志层静默失效且不报错**。现在按 `AURORA_TASK_DIR/task.json` → `.aurora/state.json` 顺序找。

**十三、第七层：抽取必须发生在截断之前。** 第六层加了 `extract_assistant_text()`，但接在
`run_command` 的 `smart_keep()` **之后**——信封已经被截成残片，`json.loads` 必然失败，
正文永远抽不出来。两层修复互相抵消。新增 `finish_output()`：先按字段抽正文，再决定落账
截多长；原始信封另存 `raw_output`。

**十四、第八层：滚动缓冲从头部丢行，信封开头不在手里。** `run_command` 的缓冲上限原是
`keep*2 = 16,000` 字，超了就 `buf.pop(0)` 从头部丢。200 KB 的 JSON 信封进来后，开头
`{"ok": ...` 早被扔掉，日志从 `"contentPreview"` 起头——**抽取函数再正确也没用**。
现在上限按真实信封量级设 8 MB，真超了才丢头并把字数记进 `dropped_head_chars`（⛔ 不静默丢）。
**教训：查这类问题先看输入的首字节，再看函数。**

**十五、第九层：额度耗尽不是评审不同意。** 八层修完后再发船，评审日志从 6,128 字节的
token 账变成 138 字节的一句话：`error: Manual model weekly limit reached. It resets in
about 4d 15h.`——**评审席根本没启动**，产物从头到尾没被审过。旧代码把它记成
`review=fail`，`escalation` 报 `review_contradicts_tests`，把人引向「改代码」而不是
「换席／等重置」。新增 `_is_reviewer_unavailable()`：额度／鉴权／模型忙／模型不存在
单独记 `reviewer_unavailable`，⛔ 不复用 `command_failed`。**信号没错，标签错了；
标签错了比信号丢了更坏——丢了人会去查，错了人会照着改。**

**实测处置**：`aurora crew probe` 三席里只有 captain（`gemini-4-hydrogen`）不可用，
报 `Manual model weekly limit reached. It resets in about 4d 15h.`；sailor
（`deepseek-v4.1-flash`）与 mate（`Qwen3.6-35B-A3B`）均 ✓。⛔ 船长是用户指定的角色，
不擅自换席——正确处置是等重置或由用户改派，而不是改产品代码。

### 十六、第十层：日志在打，但被上下文刷屏埋了

用户说「看不到航海日志」——日志其实在打、也在对的流里，`resume`／`attempt`／`result` 全在文件里，只是每条之间夹着 `│implement "content": "…226,296 字…"`、`│fix "description": "…几百字…"` 这类上下文快照字段，几十条连着刷，进度行被推到几十屏外。前一轮折叠规则只认 `content`／`contentPreview`，漏了 skill 清单的 `description`——同一个坑换个字段名又踩一次。

- `_JSON_BULK_CONTENT_KEYS` 扩到全部实际变体：`content`／`contentPreview`／`description`／`body`／`text`／`value`／`source`／`snippet`／`prompt`／`assistantText`／`contextSnapshot`／`segments`／`events`／`messages`。
- 折叠按「是喂给模型的上下文，还是判定者说的话」分类，⛔ 不按长度猜；裁决键 `verdict`／`reason`／`status`／`ok`／`error`／`exit` 照显。
- 折叠打「已略 N 行」计数，⛔ 不静默吞。
- 自检加 h19 断言（bulk 折叠、verdict/reason 照显）→ 182/182。

**实测处置**：船长换 `perch-auto`（`--model auto`，Roost 自动路由，实跑落档 wandb/Qwen3.6-35B-A3B）。卡集源 `.aurora/tasks.json` 与单卡状态文件的 `review_commands`／`reviewer_ids` 都从 `captain-gemini` 改成 `captain-auto`——之前只改了后者，`--rework` 从卡集源读命令，所以第一轮仍用限额的 gemini。三席探活全 ✓；重跑船 `review=pass goal=pass`、`state=ready_to_commit`，评审票 `captain-auto` 给了 7 项 acceptance 逐条实测的实质理由，不是限额也不是空票。货在 worktree，未 commit。


### 十七、靠岸说明：证据齐了还得有人讲成人话

用户令：货到岸时不能只问「要不要交」——那样人一定会回头再问「天明渡干了什么、现在这版什么情况」。回执 `receipt.json` 里其实什么都有（任务描述、4 个改动文件、build/test/review/goal 全 PASS、评审票原文、检视命令），只是没人把它们聚成一段能读的话。

- 新增 `arrival_report(receipt, task)`：`ready_to_commit` 时自动打四件事——这趟做什么、改了哪些文件（逐条列）、各闸结果＋评审票原文、可直接敲的 `diff/status/commit` 检视命令。
- 报告同时落盘 `evidence/arrival.md`，⛔ 不只在终端一闪而过；⛔ 只读回执、不替人签字。
- 长描述截首句、全文指向 result.md——⛔ 别把 400 字判据基准砸到靠岸屏上（第十层的刷屏坑）。
- 自检加 h20（2 例）→ 184/184。

**第九层补漏（legacy_all 分支）**：`_is_reviewer_unavailable()` 此前只在 majority 分支生效；本卡是 `legacy_all`，额度耗尽仍被 `all(result.ok)` 记成普通 `review=fail`，消耗预算、触发仲裁假象。现在 legacy_all 也识别，写进回执 `review_unavailable`，`status` 在 stuck 时直说「评审席没跑，去换席或等重置，⛔ 别改代码」，靠岸报告也标注不可用席。

禅院塔 §2.393 落盘（证据齐了不等于交付了），全库 393 条，五闸全绿。


## 1.21.0 — 2026-11-25（看得见它在跑；评审席必须能读能跑；文档回到 500 行内）

**一、运行期实时航海日志。** 以前 `run` 一张卡全程静默，只有跑完才吐一行摘要——人坐在那儿
不知道它在干什么、是不是卡死了、卡在哪一步。日志写进 `loop.log` 不等于「看得见」。
现在 `log()` 每行同时打到 **stderr**（`flush=True`），终端里就是一条滚动的航海日志；
收尾的 `result <state>` 另打一份到 **stdout**（那是命令的返回值，不是过程噪音，CI 与 `| tail` 只收 stdout）。
`--json` 自动关回显（stdout 要留给 JSON），`--quiet` 显式关。`section()` 加 `flush`，
否则段头与日志两个流各自缓冲，会出现「日志先滚完、段头最后才冒出来」的错序（实测踩到）。

**二、评审席必须能读能跑（第三层假阳性）。** `--mode ask` 的评审席没有读文件与跑命令的工具，
它只能说「我看不到，不能判」——但进程退出码是 0，`legacy_all` 把「进程退出了」读成「评审通过了」。
2026-11-25 实测：gemini 船长在 ask 模式下明确判 `fail`（「Ask mode 无读取与执行工具」），
天明渡却记 `review=pass`。现在 `probe_review_capability()` 拦三种情况：`--mode ask` ⇒ 拒；
没写 `--mode` ⇒ 拒（默认档未必带工具）；`--mode agents`／`plan` ⇒ 过。
`probe_role()` 把角色名传进 slot 副本，只有 `captain`／`mate`／`second_mate` 走这条闸。
改完船长重跑：逐条核了 7 项 acceptance、自己跑夹具、末行给 `verdict: pass`——这才是真票。

**三、P7 闸补内容扫描。** 第一版只查文件名（`mcp.json`／`.perch`），漏了「内容里的宿主残留」。
外发件里出现本机绝对路径或宿主配置根，等于把写作者的机器布局带出去——对读者无用，对作者是泄露。
新增 `scan_host_leaks()`：扫解包后的文本文件，抓 `/Users/<名>/`、`/home/<名>/`、`C:\Users\<名>`、
`~/.{orca,dsh,copilot,codex,claude,config/opencode}/`。判据是「泄露了写作者的机器布局」而不是
「出现了斜杠路径」，所以 `/Users/someone/`（测试反例占位符）、`<配置根>`（通用示例）不算；
`scripts/hooks/install.py`（用法示例）与本闸自身（正则字面量，自指）进白名单。
首跑抓出 4 处，其中 `CHANGELOG.md` 的 `~/dia-skills/...` 与 `triggers-and-hooks.md` 的五条宿主配置根是真泄露，已改。

**四、文档口径与代码对齐（六条，全部核过正本）。**
- `SKILL.md` 规则 13 与自检清单还写「裸 `--resume` 会被 `acceptance_changed` 拒」，
  但 `aurora.py` 早已改成「自动按新标准重来」。三处统一。
- 规则 11 的「缺证据等同失败（含声明了 `goal` 却没给 `goal_check`）」与 L365／L499 自相矛盾。
  改成：必需证据（build／test／review）缺 ⇒ 失败；可选证据（`goal_check`）缺 ⇒ 记警告、不停 `stuck`。
- 展示层三处比喻盖住了账本语义：`伤处`→`停点`、`测深 … 没有一处读数异常`→`来源账 … 0 个待重试`、
  `信旗`→`投递账`（并写明「调用者报告，未独立核实」）。

**五、SKILL.md 627 → 494 行。** 超 500 硬上限且五类本质一条都没有，立不了 BULK-EXCEPTION，
只能拆。三块下沉到 `references/`：`voice.md`（语气层与彩蛋细则，41 行）、`dx.md`（DX 档坑表）、
`card-fields.md`（全部字段、默认值、五个坑）。SKILL.md 留指针＋热路径要点。
ASCII 状态图 49 行压成 25 行（语义不丢），日常命令清单压掉逐行注释。

**六、README 自检数 158/158 → 161/161。** 自检实跑 161 例。

## 1.20.0 — 2026-11-25（浙南口气：一半的卡带乡音）

新增 `references/浙南沿海用语.md`：温州（兼及浙南沿海）常用、别的中文使用者也能读懂的一小套词——
天时（`天光`／`日昼`／`黄昏`／`接力`／`明朝`／`旧年`）、海与岸（`岙`／`涂`／`埠头`／`山头`／`水口`）、
干活（`候潮`／`涨水`／`退水`／`平潮`／`起流头`／`讨海`／`船老大`／`老轨`／`引水`／`缆`／`索`）、
老话（`初一十五两头潮`／`潮涨吃鲜潮落点咸`／`行船不等爸`／`驶船全靠四边风`）、物产与口气，附示例与出处。

接线：`LOCAL_VOICE_CHANCE = 500`，`local_voice(record, evidence)` 按 `task_id` 确定性掷骰，
**一半的卡**在中文提示词里多拿到一段词表；另一半不带。尺度写死：一句里这类词不超过两个、不整段方言化、
不注音、不写「用温州话讲就是」这类注解；`LOCAL_BAN`（`娒`／`老安`／`恁`／`箇`／`渠`／方言注音）在写入端拒。
英文版（`--lang en`）不要求这一层。
本版同时落地的还有船员选角与探活（`crew assign`／`crew reset`，见 `首航问话.md`），两批同记 1.20.0。

自检 151 → 158：半数的卡拿到浙南口气且英文版从不出现；拿到的那一半提示词里带词表与两条尺度；
方言记音被拒、正经的浙南口气能过。示例五句过 `fluensand check --no-learn`。

## 1.19.1 — 2026-11-25（他船：记录员的反应与「不许当专家」）

「遇见的船」这一格改了写法，三层池（常规他船、异代船、未来器物）全部重写：

- **写形状，不点船型名**。记录员不是船史专家：先写几道桅、帆怎么挂、底平不平、吃水多深、有没有烟囱、
  船头有没有画眼睛，再犹豫地猜一句「像是……」「不知道该叫什么」。校验端新增 `SHIP_NAME_BAN`
  （福船／沙船／广船／鸟船／飞剪船／盖伦／卡拉维尔／克拉克帆船），写出来会被拒并给出改法。
- **带记录员自己的反应**。惊讶、发愣、迷惑、看久了发晕、不确定那是不是船，全部用一个手上小动作带出来：
  揉了揉眼睛、笔停在半空、写完又划掉、数了两遍没数清、合上本子又打开。⛔ 不堆感叹号（`!`／`！` 入 `SLOT_BAN`）。
- **未来器物连「是不是船」都不许断定**：写「我不确定那算不算船」「不知道该记在天气还是船」。
- 中英提示词同步改写（英文版同样禁 junk／clipper／galleon 直接点名，改成读形状再猜）。
- 自检 148 → 151：三层池每句都带反应且无船型名；点名船型被拒并给改法、写形状＋迟疑的能过、
  感叹号被拒；两版提示词都交代了「你不是船史专家」。

## 1.19.0 — 2026-11-25（时代带、跨文明他船、朔门古港）

**① 时代带。** 本船从「蒸汽时代及以后」改成漂在 **1912–1999** 的四段（民国早年／民国后期／战后／末年），
船型、动力、助航设备随段走；`era` 可由卡指定，不给就按 `task_id` 确定性抽。**单任务内强制自洽**，换卡才换船。
`天光` 行与 `船位` 锚点带 `era=`；自检确认同卡稳定、卡上指定优先。

**② 他船跨文明（时空交错彩蛋）。** 「遇见的船」允许跨整个海洋文明史，以中国近海能出现的为多：
福船、沙船、广船、飞剪船、盖伦、招商局与日清汽船；每千次另有约 140 次异代船、约 20 次未来器物
（贴水滑行、无桅无烟、形状不合流体力学）。只写「看见」：不靠近、不回应、不给读数、不改航向。
提示词把这条边界写死了。

**③ 朔门古港层。** 内化温州朔门古港与温州港史（8 座宋代码头、宋代福船沉船与水密隔舱、数十吨龙泉窑瓷片、
瓷片填路、木石组合锚、江心屿双塔航标；1877 开埠、瓯海关、康吉号、1884 招商局浮码头），
落成 8 句固定池，每千次约 **150**（彩蛋里给得最足的一路）。⛔ 不解释年代、不写伤亡与打捞。
底本与来源见 `references/朔门古港.md`，全部句子过 `fluensand check --no-learn`。

自检 146 → **148/148**（时代带稳定与指定优先、朔门出现率与提示词覆盖）。

## 1.18.0 — 2026-11-25（英文版与威妥玛）

风物彩蛋加 `--lang en`：提示词、校验、落盘全走英文，地名一律**威妥玛式／当时通行写法**
（Wenchow、Chekiang、Tungt'ou、T'aichou、Chusan、Sheng-ssu、Hangchow Bay、the Yangtze、Woosung、the Whangpoo），
拼音写法（Wenzhou／Zhejiang／Zhoushan……）在写入端直接拒，并给出正字。英文句进 `evidence/atmosphere.en.txt`，
显示为 `旁白 … [atmosphere.en]`；中文句优先，没中文才显示英文。英文另有 120 字上限与一套英文禁词。

## 1.17.0 — 2026-11-25（开放式彩蛋批）

**① 风物彩蛋（可现场写）。** 航海日志加一行「旁白」，写这条航线上真有的东西：风景／他船／天气／海物。
新增 `atmosphere` 子命令：`--task` 打印填好船位／季节／昼夜／状态的提示词，`--set` 写一句，`--clear` 撤，
`--slot anomaly` 写异象。存 `evidence/atmosphere.txt`／`anomaly.txt`；没有或没过校验就回落固定池（风物 16 句、异象 8 句）。
写入端校验 `SLOT_BAN`：不写故障、不写天气危害、不写怪物、不报状态名；拒了给禁词与 fix。
异象另加一条：必须含「读数／记录／笔迹／钟／海图／回波／日志」之一——只许换词，不许升级成怪物。

**② 触发仍是确定性掷骰。** 风物：中途约 12%、靠泊约 8%、搁浅不放；`AURORA_ATMOSPHERE=always|never` 强制开关。
同一张卡同一状态永远同一结果（现场写的除外——那句是人写的，写了就一直显示）。

**③ 文档。** 新增 `references/彩蛋提示词.md`：身份、四方向素材（含这条线上真有的鱼贝海兽与同时代船只）、
硬规矩、异象层分工的理由、接口说明。

自检 140 → **144/144**（提示词成形、现场写可入可拒、只在显示层且认开关、异象必须落在对不上的记录）。

## 1.16.0 — 2026-11-25（真值锚点与段头推广批）

**① 每行加真值锚点。** 航海日志的每一行结尾挂方括号，放的就是正经行里的那个字段：`船位 31.2°N 靠泊上海港 [state=committed]`、
`星位 北极星约 31° 高 [lat=31.2]`、`天光 … [day|night]`、`触礁 … [reason=attempts_exhausted]`、`伤处 tests_fail [stage=tests_fail]`、
`异象 … [anomaly]`、`测深 … [sources=N stale=M]`、`信旗 … [confirmed=N maybe=M not_sent=K]`。
看不懂隐喻的人照锚点就能对上状态；⛔ 锚点不许携带正经行里没有的值，⛔ `--json`／`--plain` 里不出现。

**② 「—— 航海日志 ——」这块留下，还推广到别的环节。** 新段头：`发船 [run]`、`货单 [diff]`、`入港 [commit]`（顺带给 commit 补一句人话）、
`来源账 [sources]`、`信旗 [deliver]`；`deliver` 的状态行也带 `[confirmed|maybe|not_sent]`。总览从「N 张卡」改成段头＋一句航段描述，不再重复计数。

自检 137 → **140/140**（锚点存在、锚点不泄进 `--plain`／`--json`、其他环节段头且 plain 时不加）。

## 1.15.0 — 2026-11-25（彩蛋与语气改写批）

语气层照 `浮沙言` 过了一遍：表头不再解释自己（「真航段，隐喻只借形态」这类注释删掉），
句子改到 no-套话 的读法，全部 35 句过 `fluensand check` 一条没拦。
另外给航路埋了克苏鲁彩蛋。自检 133 → **137/137**。

**① 改写。** 状态与呼号重排：`pending` 瓯江口外等潮、`implementing` 洞头洋到台州湾主机全速、
`testing` 台州湾外过测深线、`reviewing` 舟山渔场瞭望报灯、`ready_to_commit` 吴淞口外等引航、
`committed` 靠泊、`stuck` 航道中途抛锚待援；风险条目同步换掉口号式的写法。

**② 克苏鲁彩蛋。** 航程中途 4%、搁浅与各类失败 22% 会多一行「异象」。写法按洛夫克拉夫特：
不写「怪物长什么样」，只给对不上的读数、没记过的笔迹、只有值班员听见的叩击——不可名状的是**记录本身出了偏差**。

**③ 确定性。** seed ＝ `task_id＋state＋停因` 的哈希，同一张卡同一状态永远同一句，⛔ 不用随机数。
只在显示层：`--json`／`--plain`／回执／`result.md` 里一个字没有。`AURORA_CTHULHU=always|never` 强制开关。

**④ 验收加四条**：表头不再自带说明／同卡两次异象一致／`always` 必有而 `never` 必无／不泄进 `--json` 与 `--plain`。

## 1.14.0 — 2026-11-25（executor 契约批）

把「在哪跑」和「怎么算过」分成两层：新增 `scripts/executor.py`，只做四件事——`spawn`／`read`／`collect`／`kill`；
卡、预算、超时、硬门、票决、回执仍归 `aurora.py`。local 实现先落地，主循环行为不变（自检 133/133）。

**① 事件账本。** 每跑一段落一条 JSONL 事件（`seq` 账本自推、`kind` 只认七种、`tail` ≤4 KiB、完整日志落 `<task>/logs/`）。
它是旁路：写失败只记一行 `event log failed`，⛔ 顶掉裁决。

**② resume-brief。** `stuck` 时随回执写 `<task>/resume-brief.json`，八字段固定；读不到的留 `null`，⛔ 编数。

**③ 不变量靠测试守。** `executor.py --self-test` E1–E8：seq 无洞、tail 有界、未知 kind 拒、卡指纹只认卡本身、
改卡后 `collect` 必报 `card_changed`、超时仍留 handle、brief 字段齐。

**④ 缺口。** ssh／deskfleet 两种实现未接（远端与账号还不具备）；`SKILL.md` 564 行已硬超限，
本轮未再加行，下沉留到下一批。

## 1.13.0 — 2026-11-25（独立性与语气批）

起因是用户的一个真实问题：只有一两个模型的人，能不能靠「不断开无上下文的子会话」拿到评审独立性？
结论写死进代码：**能拿到隔离，拿不到独立**。默认档一个字没改，新增的两档各自把话说在前面。自检 126 → **133/133**。

**① `independence_policy` 三档。**
`cross_vendor`（默认，原行为不变：同源票作废 `same_source_as_sailor`）；
`multi_session`（同厂商票有效但打标 `same_vendor`，放行判据改成**全票一致** `review_not_unanimous_same_vendor`——同厂商一致性会虚高，2/3 太松）；
`single_model_serial`（单模型串行，票只进回执与 `result.md`、⛔ 不进裁决，不设 `blocked_reason`）。
形状闸：声明后两档却不给 `reviewer_models` 或 `sailor_model` ⇒ `init` 直接拒，⛔ 不许「声明放宽、实际不校验」。

**② 回执与 `result.md` 必须把边界说在人看得见的地方。**
回执新增 `independence: {policy, level, same_vendor_seats, advisory}`；`result.md` 按档位写三种声明
（`same_vendor` / `advisory_single_model` / `undeclared`），其中 `same_vendor` 明写「本卡放行不含跨厂商证据」。
票面与 `ledger.review_votes` 每票带 `independence`，⛔ 不靠记忆里那句「应该没问题」。

**③ `status` 的航海日志（显示层）。**
借温州→上海真航段讲进度：瓯江口候潮 → 洞头洋／台州湾 → 台州湾外过测深线 → 舟山渔场瞭望 → 吴淞口等引航 → 靠泊；
纬度 `28.0°N—31.2°N` 就是航程。⛔ 只加不换：状态名、数字、下一步命令原样成行，`--json` 不受影响，`--plain` 关掉。

**④ 验收加七条机械断言**：默认档回归保护／`multi_session` 全票一致才放行且票与回执打标／有分歧即拦／
回执写明不是独立评审／`single_model_serial` 只作建议／不给模型二元组 init 即拒／`--plain` 只去掉语气块。

## 1.12.0 — 2026-11-25（记账批）

起因是一段外部判读（B 站 `BV1PX1wzyE7P`，Anthropic《Building effective agent automations》的正片讲解＋博客原文）：定时／长程 agent 出错很少是「模型不会做」，多半是三件记账事故——用固定时间窗代替「上次读到哪」、外部动作没确认就记成完成、用户规则读不到就退回默认值。本批把这三条做成机械件，**⛔ 不加新裁决**：三样都只是账，不进 `ready` 合取。自检 117 → **126/126**，原 117 条一条没删。

**① 来源游标 `sources` ＋ `sources` 子命令。**
卡可声明 `sources: [{name, cursor?}]`；运行态游标落 `.aurora/tasks/<id>/sources.json`（与卡集声明按名字合并，名字以卡集为准）。`sources --ok NAME=CURSOR` 推进并清 `last_fail`，`sources --fail NAME` **只记 `last_fail`、游标不动**——「没读到」不许被记成「今天没有新内容」。`run` 开跑前把读不到的来源点名到 stderr 与 `loop.log`。游标同时以 JSON 注入 `$AURORA_SOURCES`，由卡上的命令自己解释格式；⛔ 本件不替它读、不设重叠窗口。

**② 投递三态 `deliver`。**
`deliver --status confirmed|maybe|not_sent --key <幂等键>` 落 `evidence/delivery.json`：`confirmed` 幂等（同 key 第二次不重复记），`maybe` 表示结果不明、进度既不前进也不回退，`not_sent` 留在运行记录里等人处理。`status --task` 打计数并点名待核项，回执里多 `delivery_pending`。⛔ 不改 `state`、⛔ 不进裁决。

**③ 用户规则读不到就停（范围限定版）。**
`allowed_paths`／`protected_paths` 必须是「非空字符串列表」（空串会让 `is_within` 静默全拦）；卡内副本 `task.json` 存在却解析不了 ⇒ `run` 停 `hard_gate_unreadable`（退出码 8），⛔ 不退回默认值。同时明确二分：**用户规则硬停、可选字段宽容**（`goal` 缺 `goal_check` 仍只是警告）。⚠️ 不采纳原方案里「任何偏好读不到就全停」——那会让夜间批次大量报废。

**④ 验收加六条机械断言**：`--fail` 不动游标／`--ok` 推进并清 `last_fail`／未声明来源被拒且不落盘／游标真的进 `$AURORA_SOURCES`／`maybe` 进「待核」且 `confirmed` 幂等／卡内副本坏掉即停。

> ⚠️ 本批同时把 2026-11-24 的 `d5da0ea0`「四件正本回植」误伤修回来：那次回植把 1.11.0 的交接批整段覆盖成更旧的镜像版（`--portable`／`$AURORA_FORBIDDEN`／同组活卡／陈旧读数全丢，自检掉回 109）。已按 `5c8d4ec8` 恢复 1.11.0 再叠加本批；`.github/workflows/selftest.yml`、`.gitignore`、`docs/cover.jpg` 这些回植带来的新增件保留。

## 1.11.0 — 2026-11-24（交接批）

起因是一段外部判读（B 站 `BV1BJyDzqEdX`，云八云《Hermes Agent 为何不再适合我？》＋其 60 条评论）：**该成长的是你的系统，不是某个 agent**——他给的四件套是「程序／手册／规则／任务状态」，换 agent 时能接着干的只有第四件。本件本来就是那一件，所以这一批不加新裁决，只补「状态真的可搬、可看、不撞车」的四条。自检 109 → **117/117**，原 109 条一条没删。

**A1 · 可移植性从「说法」变成可查的数。**
新增 `aurora status --portable`：扫 `.aurora/tasks.json` 与每张卡的 `task.json`，把卡里的绝对路径与 `~/` 点名（同一条禁忌路径在卡集与卡副本里重复出现只报一次）。只有 `worktree`／`branch` 这类**机器本地状态**豁免——worktree 本来就在本机盘上，换机器失效是正常的。⛔ 审计不是门禁：`run` 不会因它拒跑，老仓库照常能用。
`status --task <id>` 末尾加一行「交接」：卡在 `.aurora/tasks/<id>/`、跟着仓库走、换 agent 先读 `status --json`。

**A2 · 同组活卡跨进程也能被说出来。**
`resource_group` 的串行原本只在**同一个并行器进程内**有效（SKILL 里自认过：两个并行器同开各持自己的锁）。现在 `run` 在花钱前、建 worktree 前探一次 `.lock`：同组里活着的卡（在跑或锁被别的进程持有）打一行 stderr 警告并记 `loop.log`。⛔ 只警告不拒——两卡可能只是共享一个本地库，并非同一份资源。`status` 也列出 `resource_group` 有多卡的组（只读状态，不探锁、不创建锁文件）。

**A3 · `forbidden`：把「方向不许擅自决定」递到手边。**
卡加可选字段 `forbidden`（非空字符串列表），一条一行原样注入 `$AURORA_FORBIDDEN` 给 implement／fix／build／test／review／goal 全部阶段。它回答的是「换目录／加依赖／换域名／换字体」那一类**选择**——本件不检测、不解析、不进裁决，写卡的人把禁令写在卡上，评审命令自己判。校验只验形状（非空列表、每条非空字符串）。

**A4 · 陈旧卡与存储体积有读数。**
`status`（不给 `--task` 时）对 `ready_to_commit`／`stuck` 且 `updated_at` 超过 `--stale-days`（默认 7，`0` 关掉）的卡加「陈旧 N 天没动」标记，并打印 `.aurora` 目录占用。⛔ 两件都只显示：不改 `state`、不改 `updated_at`、不进裁决。

**D6 · 能力边界补一条「全局副作用」。**
白名单是 worktree 路径层，`pip install --user`、往 `~/` 再下一份浏览器、改宿主解释器、写 `/usr/local` 都**不在这一层**：不触发 `outside_allowlist`、不改指纹、零观测。SKILL.md 的能力边界里写明，并指出对策只能写在卡上（venv／容器／`PYTHONNOUSERSITE`），本件不替你拦。

## 1.10.0 — 2026-11-24（闸门与身份批）

四条真缺口，全部带判据。自检 91 → **109/109**（新增 18 条，原 91 条一条没删）。

**D1 · 成本闸从「入口查一次」改成「逐轮判」。**
此前 `cost_ceiling` 只在 `run_task` 入口查一次，且并行器一律传 `--cost 0`——等于成本闸一直开着。现在：每轮开始前查账本累计花费，超了**这一轮不启动**（`blocked_reason=cost_ceiling`，账本记 `skipped_reason`，退出码 2）；累计花费记在 `.aurora/tasks/<id>/ledger.json`，跨进程有效；并行器不再传 `--cost 0`（那等于把未知写成 0），改为按卡自身上限挡，卡没写正数上限直接拒启（`cost_ceiling_unset`，exit 4）。
**残留缺口**：花费来自实现器自报，可以撒谎——所以它是预算闸，不是审计。

**D2 · 尝试次数跨进程记账。**
此前 `attempts = []` 是进程内变量，每次 `--resume` 从零数，`max_attempts` 只管得住第一次那一轮。现在账本记 `episodes` 与累计 attempts，`--resume` 接着数；用尽则拒（`skipped_reason=max_attempts`，exit 5）。
**换段只有三种来由**：换卡集重开、人改了验收标准、人明确 `--rework`——每种都写进 `ledger.episodes` 并打日志；**裸 `--resume` 不换段**。累计花费不随换段清零（上限是这张卡的）。账本写入走临时文件 + `os.replace` 原子换名，SIGKILL 中途仍留合法 JSON。

**D3 · `clean` 遇到脏 worktree 不删。**
此前 `git worktree remove` 不带 `--force`，git 自己会拒删，但只抛 stderr，不给人文件清单和选项。现在：打印未提交文件清单、退出码 **10**、worktree 与分支原样保留，并给出两条出路（先 stash/commit，或 `--force` 交互确认丢弃）。`--force` 单独不够——必须在交互终端输入 `yes`；非交互（stdin 不是 tty）一律不动盘。干净 worktree 照常回收。

**D5 · 评审票的身份机械校验。**
此前「评审席与实现器是否真由不同模型执行」只靠卡片配置约定，无机械验身份。现在四件：
1. **`MODEL=` 首行自证**（借自「九山书会Sodalitas」第 5 次事故：`--model X` 实测会被静默忽略，不报错、内容正常、实际换了档）。卡片置 `require_model_selfreport: true` 时要求评审产物首行写 `MODEL=<provider/model>`，不符或缺失该票作废。⚠️ **自报是弱证据**（模型自己写的，可以撒谎），只拦「换模型」事故，⛔ 不是强身份证明——这条口径写在代码注释里。
2. **provider + model 二元组同源检测**：`reviewer_models` 与 `sailor_model` 完全相同的那票作废（同源自评不算独立评审）。缺字段 ⇒ 跳过校验（旧卡兼容），回执记 `identity_check: skipped_no_model_declared`。
3. **放行判据写死 ≥2/3 有效通过票**：`valid_total` 必须等于注册席位数（缺票不算有效票），`pass_count * 3 >= valid_total * 2` 才放行。
4. **票落账本**：每票写 `ledger.json` 的 `review_votes`，含 `reviewer_id`/`verdict`/`valid`/`reason`/`provider`/`model`/`selfreported_model`/`at`。

**四个 `blocked_reason` 各不相同**（同一句原因盖住四种情形＝分支没写全）：`review_quorum_not_reached`（缺票）／`review_tie`（平票）／`review_identity_mismatch`（同源）／`review_model_mismatch`（自报不符）。selftest 有一条专门断言这四个值互不相同。

**文档同步**：SKILL.md 两处「并行时 cost 一律传 0，成本闸等于开着」的旧口径已标为修正（177 行、465 行）；字段速查表补 `reviewer_models`／`sailor_model`／`require_model_selfreport`；坑清单加第 4 条（clean 脏保护）。


## 1.9.2 — 2026-11-24（口径与交付面批）

文档面批：修正本件的能力措辞、明确定位，并记录交付面脚本。⛔ 本条只记文档面；代码侧改动由同批其他工作流完成。

**1. D4 文档口径修正：清掉「隔离」类措辞，加能力边界声明。**

此前 SKILL.md 与 README 多处写「worktree 隔离」，暗示本件具备文件系统隔离能力——它没有：worktree 白名单只是约定层约束，只限定命令的起始工作目录，不能阻止被执行的命令访问、修改或删除 worktree 之外的文件。本轮：

- 清掉所有描述本件能力的「隔离」类措辞：SKILL.md 的自检覆盖清单、「放宽档」与「DX 档」两处「没动的」清单、README 的「舱界隔离」与「隔离与确定性」、README.en 的「isolated worktrees」等，均改为「约束／约定」类中性表述；
- SKILL.md 新增**能力边界声明**：worktree 白名单是约定层约束，不是 OS 级沙箱；本 skill 不宣称具备文件系统隔离能力；需要隔离请使用 VM / 容器 / 系统级沙箱；
- 串行席的「盲」是诚实缺口条目：保留原意，措辞改为「本件只做到不把前席 verdict 拼进后席的 env／文件」，不再用「环境隔离」这一说法。

**2. 新增「立意边界」一节。**

SKILL.md 在「成本与不可逆动作」之后新增「立意边界」：天明渡Aurora 是受控工程任务的可恢复长程执行工位，不是自主编码代理；执行可无人值守，放行须有可审计的多方判据——默认不合并、默认不推送、不自行扩大权限或预算；预算、尝试数、票数三项任一越线即停在原地等人，而不是自行降级绕过。

**3. 新增交付面脚本（此处记录，实现属同批代码侧工作流）。**

- `scripts/pack.py`：交付打包，剔除 `.perch/`、`__pycache__/`、`*.pyc`、`.DS_Store`；
- `scripts/check_delivery.py`：体量／交付面／引用／P7／禁用词五件闸。

**4. 代码侧改动（同批，其他工作流完成）。**

D1 预算硬停、D2 尝试数跨进程持久、D3 clean 脏保护、D5 多票身份校验，均由同批代码侧改动完成；本条不展开实现细节。

自检用例数此处不写死（代码侧仍在改动），见 `python3 scripts/selftest.py` 的 `SUMMARY` 输出。

## 1.9.1 — 2026-11-24（文档可读性批）

只改文档，⛔ 不动代码逻辑。两条都是「第一次读的人会卡在哪」。

**1. 状态流转补图。** 原来只有四行箭头，看不出 L0 自迭代是个循环、看不出卡在哪一环会停在
`stuck`。现在有一张完整的 ASCII 图：`pending → planning →` 预检不过直接 `stuck`；L0 循环框
里画出「第 1 轮 implement／第 2 轮起 fix → build → test 硬门 → review → goal_check → 本轮
全绿？」以及「否 → 还有轮次？」的两条出路；`stuck` 的三个续跑入口（验收标准改过自动重来／
`--rework` 强制重来／人给了答复注入 `$AURORA_REPLY`）也画进去了。L1 分歧闸单独一段说明：
它是旁路诊断，有检测权没有通过权。

**2. 字段收拢成速查表。** 原来 `approval_policy`、`model_group`、`fix_command`、
`panel_commands`、`flip_threshold`、`panel_budget`、`goal`／`goal_check`、`feedback_command`
散成六七段密集文字，夹在 JSON 示例后面。现在收成三张表：必填／执行命令／可选调参，每个字段
一行「默认值 + 作用」。原来那些段落里的信息一条没丢，只是重新组织了。

**3. 开篇加三句话心智模型。** 一上来就是箭头链，读者不知道「卡」是什么、「stuck」意味着什么。
现在先给三句：一张卡＝一件活／干在临时 worktree 里不碰你的工作区／没跑通停在 `stuck` 但代码
不丢。然后才是箭头链，并指向状态图和字段速查。

**4. JSON 示例精简。** 原来 18 个字段全塞在示例里，读者分不清哪些必填。现在只留八条必填 +
四条核心命令，跑得起来；可选字段指向速查表。

**顺手发现一个真坑并写进文档**：`allowed_paths` 指向的目录必须在仓库里真实存在。git 不跟踪
空目录，worktree 里就不会有它，实现器往里写直接失败（`step=1`，`blocking=tests_fail`）。
这是写文档一致性自检时实测撞出来的——我第一版自检就栽在这。

自检 87 → 91 例，新增四条守住文档：SKILL.md 里有最小卡示例、示例带全部必填字段、示例真能
跑到 `ready_to_commit`、状态图里提到的状态名在代码里都存在。后两条是防「文档与代码脱节」——
以后改字段忘了同步文档，自检会红。

正本与镜像同步。

## 1.9.0 — 2026-11-24（借鉴批）

前两批修「撞不撞墙」和「敲得累不累」，这一批修**花钱和看不见**。三条都从同类工具
（Temporal／Dagster 的阶段续跑、Aider 的 diff、结构化日志）借来，⛔ 不动裁决。

**1. 按阶段续跑：续跑不再重复付实现费。**
以前 resume 一律 `attempts` 归零 → `attempt=1` → 无条件重跑实现器。哪怕代码早写好了、
测试也过了、只是评审挂了，续跑还是把模型再烧一遍。半夜评审挂一次，早上 `--resume`
又付一遍实现费。

现在 `can_skip_implement()` 判四个条件，全满足才跳，⛔ 少一条就老实重跑：
1. 上一轮实现器成功（`step == 0`）——否则代码可能是半成品。
2. 上一轮 build 和 test 都过（`build == 0 and test == 0`）——证明这份代码是好的。
3. 上一轮卡在评审或目标，不是卡在测试——测试红说明代码有问题，得让实现器修。
4. worktree 指纹与上一轮一致——人可能手工改过文件，改过就不认旧结论。

**只跳实现器，不跳 build/test**：实现器是模型调用，一次几毛到几块；build/test 是
shell 命令，几秒。所以「重跑 build/test 复核」几乎免费，「重跑实现器」是真花钱。
跳过的这一轮回执记 `implementation.skipped = true`，⛔ 不悄悄跳；日志明说原因。

配套：stuck 回执补 `fingerprint`（以前只有成功路径写，停卡路径没有，续跑时无从对账）。

**2. `diff` 子命令：commit 前看得见改动。**
以前得自己 `cd .aurora/worktrees/<id>` 再 `git diff`——而 `commit_task` 里明明已经算过
`changed_paths` 和 `worktree_fingerprint`，数据都在手上，就是没给入口。
现在 `diff --task <id>` 给每个文件的增删行数，`--patch` 给完整 diff，`--json` 给机器可读。
新增文件（untracked）单独列，因为 `git diff` 看不到它们。⛔ 只读，不动 worktree。

**3. 结构化日志：`loop.jsonl` 与 `loop.log` 双写。**
以前 `log()` 只写「时间戳 中文消息」，「这张卡在 build 上花了多久、重试几轮、每轮卡在哪」
只能靠 grep 中文。Aurora 的卖点是可核验，日志却是最不可核验的部分。

现在双写：`loop.log` **格式一字未变**（人半夜起来第一眼该看到中文），同时往
`loop.jsonl` 追加一条 JSON。关键事件带结构化字段：`attempt` 事件有 `elapsed`
（step/build/test 各阶段秒数）、`ok`、`skipped_implement`；`stop` 事件有 `blocking_stage`；
`result` 事件有 `state` 和 `fingerprint`。⛔ 21 个老调用点一行都没改——`log()` 的
`**fields` 是可选参数。

自检 77 → 87 例，新增十条：首轮跑一次实现器并卡在评审、resume 跳过实现器、
回执记 skipped、worktree 被改过就不跳（反例）、diff 列改动、diff --patch 出真 patch、
diff 打错 id 给出路、jsonl 每行合法 JSON、attempt 事件带耗时、loop.log 人读格式没被带跑。
正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。

## 1.8.8 — 2026-11-24（Mac/Linux 体验批）

上一批修「第一次用会不会撞墙」，这一批修「在 Mac/Linux 上敲起来累不累」。
四条都是实测出来的日常摩擦，⛔ 不动裁决。

**1. 每次都得敲一长串路径。** `python3 <技能目录>/scripts/aurora.py --repo . status`
——手打一次就想放弃。新增 `scripts/aurora` 转发脚本 + `scripts/install-cli.sh`，
链到 `~/.local/bin/aurora`（不需要 sudo，XDG 标准位置）。之后就是 `aurora status`。
转发脚本只做 `exec python3 scripts/aurora.py "$@"`，⛔ 不复制逻辑，改脚本立刻生效；
`--uninstall` 移除，`AURORA_BIN_DIR`／`AURORA_SKILL_DIR` 可覆盖。
装完会打印该往 `.zshrc`／`.bashrc` 加哪一行，⛔ 不擅自改你的 shell 配置。

**2. 没有 `--version`。** 人没法确认自己装的是哪版、是不是改过的那份。现在 `aurora --version`。

**3. `status` 必须给 `--task`。** 想知道「我这儿有几张卡、各跑到哪了」得先 `ls` 目录再一张张查。
现在不给 `--task` 就列全部，一行一张，stuck 的带上停因与卡在哪一环。

**4. 入口脚本没有可执行位。** `scripts/aurora.py` 是 `-rw-r--r--`，`./aurora.py` 跑不了。
`install-cli.sh` 会 `chmod +x`，自检里也断言了入口脚本可执行。

自检 73 → 77 例，新增四条：`--version`、`status` 列表、入口脚本存在且可执行、入口脚本真能转发参数与退出码。
正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。

## 1.8.7 — 2026-11-24（DX 批）

修上手体验：上一批解决「能不能跑完」，这一批解决「第一次用会不会撞墙」。
七条全是对着实测出来的新手坑改的，⛔ 不动任何裁决逻辑。

**1. 示例卡以前是坏的。** `tasks.example.json` 里 `implement_command`／`build_command`／
`test_command` 全是 `null`，照抄的人第一次跑就被预检拒（`adapter_missing,
acceptance_commands_missing`）。新手的第一个动作就是抄示例，结果第一次就被拒。
现在换成能直接跑到 `ready_to_commit` 的演示卡，卡里写明「这是演示，换成你自己的」。

**2. `fcntl` 硬依赖，Windows 上连 `--help` 都跑不出来。** `aurora.py` 与 `selftest.py` 都裸
`import fcntl`，CI 矩阵只能把 Windows 排除在外——把已知缺口写进 CI 而不是修掉。
新增 `scripts/filelock.py`：POSIX 走 `fcntl.flock`，Windows 走 `msvcrt.locking`，
零第三方依赖。语义差异在文件头写清了（Windows 锁字节区间、同进程不可重入），
本件「一进程一把锁」的用法不依赖可重入。

**3. `status` 以前吐原始 JSON。** 就是把 `task.json` 原样 dump，几十行字段，人想知道的三件事
一件都没回答。现在默认输出人读摘要：跑到哪了、卡在哪一环、下一步敲什么命令。
`--json` 才吐原始记录。

**4. 没有 `--json`，没法进 CI。** 全仓零命中，退出码只有 0/2/3。现在：
- 全局 `--json` 与子命令 `--json` 都认（写前写后都行，argparse 同名 dest 覆盖问题已修）
- 退出码细分：`4` 预检拒／`5` 重试用尽／`6` 越界／`7` 并发冲突／`8` 状态门拒／
  `9` 验收标准变更（保留 `2` 通用失败、`3` 需人工签字）

**5. 报错不给出路。** 以前 `task not found` 就四个字。现在新增 `AuroraError`，错误自带 `fix`：
打错 id 会列出卡集里现有的 id；没 `init` 会指向 `init`；状态门会按当前状态给出对应命令。

**6. `--resume`／`--rework` 组合反直觉。** 以前标准改过就拒跑，要人再补一个 `--rework`。
但「标准改了」机器自己看得见，没理由让人记住两个开关的组合。现在 `--resume` 自己判断：
标准变了自动按新标准重来并在日志里说明；`--rework` 降级为「标准没变但我想强制重来」。
`--rework` 单独给也当 resume 处理。

**7. `setup.py` 20 个参数平铺。** 航海隐喻（`--sailor`／`--captain`／`--mate`）和真名
（`--implement`／`--reviewer-a`）混在一起。现在分三组：常用／进阶／三个角色，
`--implement` 等真名做主名、航海名做别名，epilog 给「最小可用」一行命令和概念分层说明。
顺手修掉两处写死的「离线 50 例」（实际早已 64 例）。

自检 64 → 73 例，新增九条全部对着上面这些坑。正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、
`pending` 状态门、commit 必须交互终端、无 push/merge/部署入口、指纹对账。
实现器非零退出仍判红。

## 1.8.6 — 2026-11-23（晚）

放宽判断体验：让「挂机过夜跑个小活」真能跑完，而不可逆边界一点不动。

**根因**：`escalation` 从未进 `ready` 合取，所以「`split` 让夜间报废」是文档口径错误。真正的夜间杀手是
**评审与 `goal_check` 只在尝试循环之外跑一次**——build/test 一过就跳出循环，评审挂一次直接 `stuck`，
`max_attempts` 一次都没用上。等于「稍有不顺就报废」，正是「重装装甲车买菜」的体感来源。

- **评审与目标进循环**：每轮跑完 build＋test，过了才跑评审与 `goal_check`（测试就红时评审没意义，先省钱），
  再判这轮是否全绿；不全绿且还有次数就进下一轮跑 `fix_command`。`attempts[]` 每轮多记 `review`／`goal`。
  ⛔ 没松：`step` 非零退出仍判这轮红，实现器挂了不算过。
- **停卡也出诊断**：分歧闸抽成 `evaluate_escalation`，`attempts_exhausted` 那条早退路径也会跑一次，
  `evidence/escalation.json` 一定落盘；回执新增 `blocking_stage`（`tests_fail`／`reviews_vote`／
  `acceptance_vote`／`goal`／`violations`），人一眼看出是卡在哪一环。
- **`goal` 缺 `goal_check` 不再拒整卡**：从预检阻断降为警告，按 `ignored_no_check` 处理（goal 本来就不进裁决）。
  ⛔ 不补判通过。
- **`approval_policy: "none"`**：显式豁免独立评审，退化为单模型连续尝试。回执记 `review_waived: true`；
  卡上若仍写了 `review_commands` 记 `reviews_ignored` 警告且不执行。commit 仍要人工签字。
- **resume 补验收标准对账**（补 1.8.5 遗留缺口）：新增 `acceptance_fingerprint`（acceptance＋goal＋goal_check
  的 sha256 前缀），落 `receipt.acceptance_fingerprint`。`run --resume` 发现标准被改过就拒跑并提示；
  新增 `--rework` 明确丢弃旧 worktree 与分支、按新标准从头实现。这一条是**收紧**，不是放宽。
- 自检 60 → 64 例（评审挂掉能在卡内自愈／`approval_policy=none` 记豁免／resume 遇验收变更拒跑／`--rework` 重来）。
- 文档：SKILL.md 新增「放宽档」对照表，并修正「`split` 夜间报废」这条错误口径。

## 1.8.5 — 2026-11-23

外部素材（一次公开视频，Always-On AI Agent 的系统设计）落地两条判据，顺带修掉自检里的几个真 bug：

- **拒绝要给修法**：`preflight_refusals` 的每条阻断项都带 `fix` 字段（该补哪个字段、怎么补），`receipt.refusals[]` 与 `result.md` 逐条打印 `- fix：…`。「不合格」不再是终点，拒绝本身就是一张待办。
  另修：`save_task` 落 evidence 时，enrich 判定要求 `payload.state == "stuck"`，而 evidence 摘要自身不带 state，于是 `resume_kind`／`waiting_on` 从来没落进 `task.json`。现在由调用方把这张卡的状态传进去。
- **停因分级＋人的答复有位置**：新增 `STUCK_META`（`fix_card`／`awaiting_budget`／`rework`／`awaiting_panel`／`unknown`）与 `waiting_on` 一句话。新增 `reply` 子命令：答复落 `.aurora/tasks/<id>/reply.json`（`from`／`text`／`at`），⛔ 不写 `tasks.json`；`run --resume` 读到即注入 `$AURORA_REPLY`，`loop.log` 记明「等到了谁／裸续跑」。停在「等外部」和「做不下去」从此可分辨，续跑也不必拿同一份旧卡再跑一遍。
- **评审席预算没生效**：`panel_budget` 里 `started = time.time()` 与 `elapsed = time.monotonic() - started` 相减，得出一个巨大的负剩余时间，预算永远用不完。改为一律 `time.monotonic()`。
- **计量器越界改裁决字段**：`aurora_meter.py` 原先连 `receipt.cost_source` 一起改写成 `gateway-log`。那个字段说的是「裁决用成本从哪来」，观测来源改放 `meter.json.cost_source`，回执侧只加 `cost_observed`。
- **自检修三处假失败**：投票命令把 JSON 的双引号塞进 shell 双引号里，命令行在第一个 `"` 处被截断、票全变 unknown（改成只含单引号的 `json.dumps({...})`）；超时用例未 quote `sys.executable`，应用到带空格的 python 路径时整条命令变 exit 127；setup 的 `--implement` 与 `--sailor, --implement` 重复注册（`argparse` 直接抛错，整段用例链断掉）。
- 文档口径：草卡名统一为 `.aurora/first-sail.json`（SKILL.md 与 `setup.py` 的 help 曾写 `first-run.json`，与 README／安装说明／实际落盘不一致）。
- 自检 50 → 60 例（预检 fix／attempts 耗尽分级／答复落盘与注入／resume 记录答复来源）。

## 1.8.4 — 2026-11-23

外部代码审查（GitHub Copilot CLI 只读模式，0 高／6 中／2 低），逐条抽验后修 5 条、改 2 处文档口径：

- **提交闸补指纹对账**：`commit_task` 以前只重查路径，`ready_to_commit` 之后 worktree 再被改，照样提交没验收过的内容。现在与 `receipt.fingerprint` 比对，不等即拒（`content_changed_after_review`），要求先 `run --resume` 重验。1.7.0 装了指纹却只在记录侧用，等于装了锁没上闩。
- **`--task` 走 id 校验**：`task_dir()` 拒空值、`/`、`\\`、`..`。此前 `status`／`clean` 直接把参数拼进路径，可读到存储目录外的 `task.json`，再照它删 worktree 与分支。
- **被忽略路径进复核**：`changed_paths` 走 `ls-files --exclude-standard`，看不见 `.gitignore` 的未跟踪文件；新增 `ignored_paths()`，提交前把落在白名单外的被忽略文件拦住（`ignored_path_outside_allowlist`），只拦不提交。
- **超时输出解码**：`text=True` 下 `TimeoutExpired.stdout` 仍是 `bytes`（已在本机复现），直接进 receipt 会让 `json.dumps` 抛 TypeError，航次收不了尾。改为统一解码后截取。
- **数值字段类型校验**：`max_attempts`／`timeout_seconds`／`cost_ceiling` 给成字符串时原本在比较处抛 TypeError、主入口吐 traceback。现在在校验段直接点名。
- **`clean` 的 `branch -D` 看返回码**：删不掉不再打印 `worktree cleaned`。
- 文档口径：`resource_group` 的串行**只在同一个并行器进程内**成立（两个并行器同开各持一把锁）；安装说明补平台限制（`fcntl` 使 Windows 直接失败）。
- 自检 48 → 50 例（路径穿越被拒、改动发生在验收后 commit 被拒）。

## 1.8.2 — 2026-11-23

首读盲判（`blindread.js` ⭢ 两席外部模型无上下文作答，不同家族）：

- 第 1 席（MiniMax）：指到「角色称谓换喻密集」这一具体形状 ⭢ 删 `甲批`／`丙批` 内部代号，首句改成「约束来自卡上的验收命令与人工 commit 门」，说清受谁控制。
- 第 2 席（gpt-6.1-sol）：指到「三种可计算的分歧没列举」（读不懂）与「没有它之前不要对外说」这半句（内部口径漏进 README）⭢ 三种触发逐条列名，删那半句。
- 第 3 席（gpt-6-sol，改后版）：指到「允许路径和保护路径」无主语、「恒 0 的船长让整道闸变装饰」比喻搭不上、「独立测试与审查」是抽象名词清单 ⭢ 三处改成有施事的句子。
- 按复判规矩只判改动段，⛔ 不全文重跑（那是给评审喂疲劳）。

## 1.8.1 — 2026-11-23

- **非交互不再产半张卡**：`--yes`／非 TTY 下必填题没有默认可给，原先落成一句 `ValueError("角色没填全")`。现在直接点名缺 `--sailor`／`--captain` 并给出完整命令行，一张卡都不写。
- **草卡缺口当场点名**（`stub_gaps()`）：build/test/acceptance 仍是 TODO 时逐条列出「还缺几格，直接 init 会被前置预检拒」，⛔ 不猜命令该怎么写。
- **问话开头打印四件事**：命令而非模型名／只有船长有通过权／水手两条命令／全都能跳过。原先实现只打了一句，与 `references/首航问话.md` §一的四句话不一致。
- 文档补 `首航问话.md` 的**失效边界**（单人船／边际成本被喻体抹平／问不到承重格）与角色映射的成立理由（头衔的权威等级＝是否参与 `ready` 与运算），并给出「填完船长当场验一次船」的判据。
- 自检 46 → 48 例（草卡缺口点名、非交互点名缺参数）。

## 1.8.0 — 2026-11-23

- **首航问话**：`setup.py --interview` 按「水手／船长／大副／二副」四题把角色翻成卡字段（`card_from_roles` 纯函数，可单测），四题都能跳过、`--yes` 不提问。
- **硬边界写进代码**：只有船长进 `review_commands`（有通过权）；大副二副只进 `panel_commands`（分歧闸触发才开、只检测不裁决）。缺船长直接 `ValueError`——不给「三席全过」这种更慢更贵的默认。
- 产出草卡 `.aurora/first-sail.json`（`build/test/acceptance` 留 TODO，⛔ 不直接污染 `tasks.json`），并打印 `init --file` 的下一步。
- 新增 `references/首航问话.md`：五题脚本（含可选的「靠岸验货」`goal`＋`goal_check`）、角色→字段表、⛔ 别问清单（不问凭据、不问模型选择、不问 max_attempts）。
- 自检 43 → 46 例（角色映射、缺船长拒、草卡不污染卡集）。

## 1.7.0 — 2026-11-23

甲／乙／丙三批（外部评审 `_rev1123-cost` 挑单后全批）：

- **甲 前置预检**：`preflight_refusals` 在**建 worktree 与跑实现器之前**拒掉确定性「永远不可能 ready」的卡——缺 `implement`/`build`/`test`、`review_commands` 为空（`reviews_pass` 恒 False）、`goal` 无 `goal_check`；写 `reason: preflight_refused` 与 `refusals[]`。`max_attempts>1` 但无 `fix_command` 只警告。`dry-run` 同步打印。
- **乙 评审席串行＋盲评**：一次只开一席，`split` 立即停、两席一致即停、两席互斥即停；后席只拿 `AURORA_PANEL_SEAT`，⛔ 不拿前席 verdict。新增可选 `panel_budget`（整组秒数），超了 `panel_stop: budget_exhausted`；单席或唯一 unknown ⇒ `verdict: panel_incomplete`（⛔ 不当合议、⛔ 不当 settled）。
- **丙 执行账本＋被测指纹**：每条外部命令追加 `evidence/ledger.jsonl`（stage／command／exit／ok／timeout／elapsed／`source: live`／`counts_toward_ready`）；`receipt.fingerprint`＝worktree diff＋未跟踪内容的 sha256 前缀（⛔ 不是 commit hash），`result.md` 增 Fingerprint 行。账本不参与裁决。
- 自检 36 → 43 例（预检两例、串行一致/单席/预算、账本、指纹；`panelsplit` 改为「首席即 split ⇒ 停 1 席」，`goalmissing` 改为「预检即拒」）。
- SKILL 硬规则 18 → 21 条，任务卡字段补 `panel_budget`；诚实缺口补三条（缓存未实现／盲评靠环境隔离／指纹 512 KB 边界）。

## 1.6.0 — 2026-11-23

乙批前置（L0 卡内自迭代 + L1 分歧闸 + resume）：

- **L0 真循环**：`max_attempts` 此前全文只在 `validate_task` 出现、`run_task` 零引用——等于没有重试。现在第 1 次跑 `implement_command`，第 2 次起跑 `fix_command`（无 `fix_command` 则只试一次），每轮重跑 build＋test，逐轮记 `attempts[]`，日志打 `attempt n/m`；耗尽写 `reason: attempts_exhausted` 后 `stuck`。
- **新增可选卡字段**：`fix_command`、`panel_commands`（**≤3 席，超了校验直接拒**，成本护栏）、`flip_threshold`（≥1，默认 2）。
- **L1 分歧闸**（放在 feedback 段之前，三个 trigger 全是可计算量）：`flaky_evidence`（同一证据翻转，有 `fix_command` 时「先失败后通过」算自愈不算翻转）、`review_contradicts_tests`、`goal_contradicts_tests`。⛔ 不接受「模型觉得难」当升级理由。
- **评审席只检测、不裁决**：各席输出 `verdict: pass|fail|split`，多席不一致或任一 split ⇒ `split`，落 `evidence/escalation.json`；`panel` 永不写 `state`、不进 `ready` 合取——`split` 仍停在 `stuck`。无 `panel_commands` 时记 `no_panel`。
- **`run --resume`**：修掉「`init` 重跑丢 `worktree` 字段 ⇒ `worktree already exists`」的坏路径（实测 `run1 stuck → init → run2 exit 2`）。`resume` 复用原 worktree 与已写代码，是 `stuck` 的唯一正确续跑入口。1.2.0 里「重跑须人工 `init` 重置」一句作废。
- `receipt` 增 `attempts`／`escalation`；`result.md` 增 `Attempts: n/m`、`Escalation:` 行。
- 自检 31 → 36 例：fix 自愈、attempts 耗尽、resume 不撞 worktree、panel 检出 split 但不放行、无 panel 记 `no_panel`。
- SKILL 硬规则 16 → 18 条（改第 13 条状态门口径），补任务卡新字段说明；诚实缺口加三条（`resume` 不校验旧代码对新验收、flaky 判据粗、评审席不放行的效率损失与 L2 未实现）。

## 1.5.0 — 2026-11-23

- **单入口透传**：`aurora.py setup` / `aurora.py meter` 把参数原样交给子脚本。走 `sys.argv` 手动分发，⛔ 不塞进主讲机解析器（`REMAINDER` 在子命令后遇选项会吞参数，flag 重名会搅乱语义）。
- **opt-in 计量** `scripts/aurora_meter.py`：读网关用量日志（JSONL 或数组），按 `--id-key` 过滤、按 `--cost-key`（含 `usage.cost` 等嵌套名）取成本，写 `evidence/meter.json` + `receipt.cost_observed` + `cost_source=gateway-log`。
- 硬边：不改 `state`／`ready`／`cost`（写前写后做键快照比对，被改动就拒写）；超 `cost_ceiling` 只警告。日志格式不猜——对不上就调 key 或先 `--dry-run`。
- 自检 29 → 31 例：`aurora.py setup` 透传不自行解析参数、meter 回填且不动裁决字段。
- SKILL 硬规则 15 → 16 条；新增「计量（opt-in）」段。

## 1.4.0 — 2026-11-23

- **首次接入向导** `scripts/setup.py`（骨架照文林箧 setup.sh 的 5 段：体检／采集／探测／落地／下一步）：给一张真能跑通的 `hello-aurora` 演示卡、写 `.aurora/FIRST_RUN.md`、打印可直接粘的命令。
- 两条照抄的硬规矩：**取值只走命名参数**（防「按顺序喂答案」在插问时静默错位；`--yes` 不提问、非 TTY 自动等同 `--yes` 并明说）；**先探测再落盘**（`--dry-run` 的闸在真正写文件那层，并打印卡数计数验收）。
- 安全边：重复接入默认拒（exit 3），`--force` 才重写；旧卡集备份为 `tasks.json.bak-<时间戳>`；**保留用户自己加的卡**，只替换同名卡；卡过 `aurora.validate_task` 同一套校验。⛔ 不收凭据、不跑外部实现命令。
- 自检 26 → 29 例：干跑不落盘、落地写卡与说明、重跑拒 + `--force` 保留用户卡。

## 1.3.0 — 2026-11-23

- **并行调度**：新增 `scripts/aurora_parallel.py`（挑 `pending` 卡、`--jobs` 默认 2／上限 4、`--tasks` 指定、`--budget` 上限之和预检、按 `resource_group` 串行同组、逐卡前缀输出、末行汇总）。⛔ 不裁决、不 commit、不写 state。
- **git 串行化**：`worktree add/remove` 与 `branch -D` 包进 `.aurora/git.lock`（`flock` 阻塞），只在 git 那几百毫秒持有；跑命令时不持锁。
- **网关接口位**：所有外部命令收到 `AURORA_TASK_ID`／`AURORA_STAGE`／`AURORA_MODEL_GROUP`；新增可选卡字段 `model_group`（非空字符串校验）。本件只提供名字，不解释、不调用任何网关（magpie 等由命令侧自理）。
- 自检 22 → 26 例：异卡并行各自 worktree、真并发重叠（用起止时间戳判）、同卡第二次 `run_locked`、预算预检 `budget_refused`。
- SKILL 硬规则 14 → 15 条；新增「并行」「外部网关接口」两段；诚实缺口补并行三条（只防同 worktree 不防端口/库冲突、`--budget` 非真实计量、并行时 `--cost` 一律 0 等于成本闸关闭）。

## 1.2.0 — 2026-11-23



- **单写者锁**：`run` 在 `.aurora/tasks/<id>/.lock` 上 `flock` 非阻塞独占；拿不到即退（`run_locked`），⛔ 不改状态。
- **状态门**：只有 `pending` 能进 `run`；`stuck`／`ready_to_commit`／`committed` 一律拒（`state_gate`），重跑须人工 `init` 重置。这两条同时挡住 git hook 递归与重复调度。
- **`feedback_command`（可选）**：review 之后单独跑，产物只落 `evidence/feedback.md`，退出码不计 `ready`、不驱动状态；跑完做二次 diff 扫描，worktree 内任何新写入记 `feedback_side_effect` 并阻断。
- **commit 人机门**：`--yes` 之外还要求交互终端；非交互调用须 `AURORA_MANUAL_COMMIT=1`（人工当次签字）。`--yes` 不再是可在 cron 里预置的标志位。
- 自检由 16 例扩到 22 例（新增：非交互 commit 拒、状态门、锁、反馈副作用、反馈非零退出不阻断）。
- SKILL 硬规则扩到 14 条；README／README.en 同步；诚实缺口改写（触发层前置件已齐，可接只调 `run`/`status`/`dry-run` 的触发器）。

## 1.1.0 — 2026-11-23

- 加可选目标层：`goal`（人读终局）＋`goal_check`（外部命令）。`goal_check` 在 review 之后跑，退出码并入 `ready` 合取，退出码与输出摘要写进 `receipt.json`。
- 真值表进硬规则：任一必需证据失败即 `stuck`；PASS 不得补偿 FAIL；声明 `goal` 却无 `goal_check` ＝ `missing_check` ＝ 失败。
- `dry-run` 打目标层缺失/未声明的提示；任务卡六问自检模板与 `judgment_cases` 降级说明写进 SKILL（不新增子命令、不新增顶层判据字段）。
- `alternative_route.md` 限定写任务目录、不进裁决（写进 worktree 会被 `outside_allowlist` 阻断）。
- 自检加 5 例（goal_check 通过／失败／缺失三种走向＋receipt 留证）。
- 改动依据：两席外部独立评审指出「acceptance 从未接线」为本病根；本版只做接线，不做 P2/P3/P4/P5 概念扩充。

## 1.0.0 — 2026-11-22

- Created the independent `天明渡Aurora` skill.
- Added the `aurora-crossing` CLI entrypoint.
- Added isolated worktrees, temporary branches, task states, hard limits, allowlists, and protected paths.
- Added auditable JSON/Markdown receipts.
- Added offline selftests and negative cases.

