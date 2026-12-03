---
name: 天明渡Aurora
description: "按任务卡运行可恢复的工程执行：在临时 worktree 中实现、构建、测试，由两名或三名独立评审分别核验验收结果与代码审查；多数票只放行到 ready，硬性检查失败仍阻断。适用于无人值守实现、跨会话续跑和需要预算、超时、路径与证据边界的工程任务。机器名 aurora-crossing。"
agent_created: true
metadata:
  vaccineOrigin: local
  label: 工程续航
---

# 天明渡Aurora · 工程续航

**一句话定位**：把长任务拆成可中断、可续跑、可核验的执行单元，结果和未完成项都落在任务回执里。天明渡不是更强的编程模型，它是一个可恢复的执行器。

**三句话看懂它**：

1. **一张卡＝一件活。** 你写清楚「做什么、改哪些文件、怎么算做完」，它去干。
2. **干在临时 worktree 里，不碰你的工作区。** 跑通了停在 `ready_to_commit` 等你签字，⛔ 不自动提交、不 push。
3. **没跑通就停在 `stuck`，但代码不丢。** `--resume` 接着跑；只复用已验证实现，build／test／goal／评审／宿主签字闸仍重跑，不伪造成功回执。

```text
任务卡
  -> 临时 worktree
  -> 实现与修复（L0：最多 max_attempts 轮）
  -> 构建和测试（硬门）
  -> 多方验收票决
  -> 多方代码审查票决
  -> ready_to_commit
  -> 单独的提交授权
```

状态怎么一步步走、卡在哪一环会停在 `stuck`，见下面的[状态流转图](#状态流转一张卡怎么走完一夜)。字段怎么填见[任务卡字段速查](#任务卡字段速查)。

**机器入口**：

```bash
python3 scripts/setup.py --repo <repository>          # 首次接入（体检→采集→探测→落地→下一步）
python3 scripts/aurora.py --repo <repository> init --file tasks.example.json
python3 scripts/aurora.py --repo <repository> dry-run
python3 scripts/aurora.py --repo <repository> run --task <id>
python3 scripts/aurora.py --repo <repository> status --task <id>
python3 scripts/aurora.py --repo <repository> commit --task <id> --yes
python3 scripts/aurora.py --repo <repository> improve list --json
python3 scripts/aurora.py --repo <repository> improve verify
python3 scripts/aurora.py --repo <repository> clean --task <id>
python3 scripts/aurora_parallel.py --repo <repository> --jobs 2
python3 scripts/aurora.py selftest
python3 scripts/aurora.py setup --repo <repository>   # 同上，透传给 setup.py
python3 scripts/aurora.py meter --repo <repository> --task <id> --log <usage.jsonl>   # opt-in 计量
python3 scripts/aurora.py --repo <repository> verify-lite   # 校验判据层快照（配套判据库·籁）：结构/编号/计数/总量/目录/脱敏/中英同步
```

**判据层验证闸（1.25.0）**：`verify-lite` 校验「判据层快照」这类仓库——它自己按规矩不放运行层代码，所以验证器住在本 skill，校验对象用 `--repo` 指过去。七道机判闸：五段结构、原编号与风险等级、卷首计数、README 声明总量、中英目录表逐卷条数、外发指纹扫描、中英同步。全绿 rc=0，任一漂移逐条点名。
⛔ 只报不改——它不替你修文档。验证器自身可证伪：selftest 的 G 批逐闸注入漂移，确认每道闸真会红。

**通用 skill 体检入口（1.26.0）**：`verify-skill` 体检**普通 skill 目录**——外发、打包、交给别人之前，先知道「到了别人机器上会不会坏」。它把 `--repo` 指向的目录转给 `太玉洞Tagnodon/scripts/delivery_check.py` 的八项交付面（P1 触发面／P3 链可达／P4 自检可跑／P6 无凭据／P7 无宿主残留／P8 说明自足／P9 无捆绑资产／P10 无过程件），判据一行不复制、仍归体检器（写代码的不批自己）。

```sh
aurora verify-skill --repo <skill目录> [--report <回执.json>] [--internal]
```

体检器默认找同级太玉洞；也可 `SKILL_AUDIT=/path/to/delivery_check.py` 指过去（指空了不回落）。找不到体检器 ⇒ 硬失败退出 2，⛔ 不留「未体检也放行」的口子。`--internal` 是本机型档：P7/P8/P10 降为「按设计不外发」，只在明确不外发时用。退出码：0 全绿／2 有硬失败或未体检／3 参数错。

**外部 PR 准入闸（1.35.5）**：公开镜像仓收外部 PR 之后，「这条能不能合」不该每轮重判一次。`pr_gate.py` 把它收成三档裁决＋五道闸，判据只在一处，CI 与本地共用：

```sh
python3 scripts/pr_gate.py list   --repo <owner/name>
python3 scripts/pr_gate.py review --repo <owner/name> --all --stack [--full]
python3 scripts/pr_gate.py merge  --repo <owner/name> --pr 18 --yes
python3 scripts/pr_gate.py check  --root . --base origin/main   # CI 用
```

`PASS` 可进合并队列，`HUMAN`（碰了自检脚本／`.github/`／许可，或**首次出现的新贡献者**）只做人工签，`BLOCK` 退回。身份闸单列：未登记的 `Co-authored-by` 联署一律 `BLOCK`（公开仓 Contributors 只从提交邮箱与联署推导，那是陌生账号被带进来的唯一口子）；新贡献者人签一次后用 `pr_gate.py trust --email …` 登记，只改白名单、不碰历史。五道闸为合入（真合一遍）、路径、体量、编译／CLI 契约、公开面（新增行里的本机路径与凭据）。`merge` 只认同 head SHA 的裁决，默认要求跑过全量自检。策略在 `pr-policy.json`，逐条口径见 [references/pr-gate.md](references/pr-gate.md)。

## 装一次，之后敲 `aurora`

Mac/Linux 先装全局入口，省掉每次一长串路径：`sh scripts/install-cli.sh`（链到 `~/.local/bin/aurora`，
不需要 sudo）→ `aurora --version` 确认。装完就是 `aurora status`、`aurora run --task x`。
`--uninstall` 移除；`AURORA_BIN_DIR` 换安装位置；`AURORA_SKILL_DIR` 换技能目录。
**日常命令**（`aurora status` 默认人读摘要，加 `--json` 给机器；退出码见「DX 档」的表）：

```sh
aurora status [--task <id>]        # 有几张卡、各跑到哪、下一步敲什么
aurora run --task <id>             # 跑（日志实时打到 stderr，--quiet 关）
aurora run --task <id> --resume    # 卡住了续跑（复用已验证实现，闸门仍重跑）
aurora run --task <id> --detach     # 独立发船：外层时限终止启动器不杀引擎
aurora watch --task <id> --follow   # 监听状态／待签字／停滞／引擎中断；只报告不裁决
aurora wait --task <id> [--timeout 3600] [--interval 5]
                                   # 阻塞到终态：已是终态立即 0；超时退 4。只读，不 build 不 run 不写状态
aurora inbox                       # 取件口：列未读取件单（终态落 .aurora/inbox/<id>.json）
aurora inbox --read [--task <id>]  # 清读（不给 --task 就全清）
aurora diff --task <id> [--patch]  # commit 前看改了什么
aurora improve list [--json]       # 看受控改进候选；verify 校验 append-only hash-chain
aurora status --portable           # 换机器／换 agent 前查：卡里有没有绝对路径
aurora sources --task <id>         # 各来源读到哪（游标账，⛔ 不是「跑到哪」）
aurora sources --task <id> --fail <名>        # 读不到：只记 last_fail，游标不动
aurora sources --task <id> --ok <名>=<位置>   # 读到了：推进游标并清 last_fail
aurora deliver --task <id> --status confirmed --key <幂等键>
aurora crew [assign|probe|reset]   # 选角／深度探活（可执行文件 + 模型真落档）／重选
```

## 受控递归改进（1.34.0）

运行时可以把阻塞、返工和评审通道故障沉淀为改进候选，但**不能借“改进”之名直接改写上游源码**。候选住 `.aurora/improvements/`，事件账本 append-only 且带 hash-chain 与独立 head 锚；`improve verify` 可重放校验并拒绝截断、缺锚、硬链接与符号链接。

```text
observed → reproduced → proposed → approved → implementing
→ shadow → canary → adopted / rejected / reverted
```

```sh
aurora improve observe   --id imp-001 --payload observe.json
aurora improve reproduce --id imp-001 --actor agent-b --payload reproduce.json
aurora improve propose   --id imp-001 --actor agent-a --payload propose.json
aurora improve approve   --id imp-001 --actor host --payload approve.json
# 仅交互终端：核对候选后输入 APPROVE imp-001，完成宿主签字
aurora improve implement --id imp-001 --actor agent-b --payload implement.json
aurora improve shadow    --id imp-001 --actor agent-b --payload shadow.json
aurora improve canary    --id imp-001 --actor release-bot --payload canary.json
# 仅交互终端：核对金丝雀结果后输入 ADOPT imp-001，完成宿主采纳签字
aurora improve adopt     --id imp-001 --actor host --payload adopt.json
aurora improve list --state canary --json
aurora improve show --id imp-001 --json
aurora improve verify
```

- `approve` 必须显式传 `--actor host`，payload 必须且只能带 `host_signature_ref` 与 `approved_by: host`，并来自交互终端；命令先展示候选与来源指纹，再要求输入 `APPROVE <improvement_id>`。非交互执行、agent 自批或互批均拒绝。
- `adopt` 是第二道宿主门：必须显式传 `--actor host`，payload 带 `result／evidence／host_signature_ref／approved_by: host`，运行时策略可另带 `release_policy_version`，`core_source` 可另带同一 `external_patch_ref`；交互终端输入 `ADOPT <improvement_id>` 才能采纳。已采纳候选只能 `revert`，不能改报 `rejected`。
- `target_layer=runtime_policy／tool_runtime` 只记录运行策略与实现引用；`core_source` 只能记录 `external_patch_ref`，采纳时仍须引用同一补丁，**不写 release policy version、不 apply、不 commit、不 land**。
- 影子／金丝雀报告、样本量、指标与回滚条件先落账，再由人决定采纳；`reject／revert` 保留原因与可选证据。金丝雀 `sample_size` 必须为正整数，`samples` 只能是非空数组／对象且数量与 `sample_size` 一致。
- payload 是严格 JSON 对象：重复键、非有限数、疑似凭据字段（含 cookie／session）或字符串值中的 `JSESSIONID=…`、Bearer／Cookie 头、私钥与 URL 凭据、路径穿越、超过 1 MiB 或非法状态转换都拒绝。
- 交互确认是**流程门**，不是抗同机恶意进程的密码学签名；需要对抗同用户级攻击时，由外部签字器核验 `host_signature_ref`。head 锚用于发现截断／缺锚，不承诺对抗能同时改写账本与锚的同用户攻击者。

**开源边界**：这套机制不必然造成 fork 漂移。发布包仍由上游源码版本决定；用户运行产生的是本地配置、证据与外部补丁引用，不是隐藏的上游分支。只要 core 源码不自动改写、采纳经过 shadow／canary 与人工批准、发布构建可复现，运行时改进就不是源码 fork。

## 首次接入

第一次进仓库，跑 `setup.py`，⛔ 别手抄 `tasks.example.json`。五段＝体检 → 采集 → 探测 → 落地 → 下一步；一张 `hello-aurora` 演示卡先走完整条链，让你看见 `ready_to_commit` 再填真卡。
**先选执行权限**：向导首屏提醒「最好开放 YOLO／自动批准」，否则会多次停下等批准、看起来像卡住；边界见 [first-run](references/first-run.md)。
**必须先有船员**：`setup.py` 不许静默跳过角色问话（没船长＝闸是装饰，2026-11-25 真事故）；选角存
`.aurora/crew.json`、`run` 前自动深度探活，三态分开（无评审无豁免⇒拦／卡级 `approval_policy=none`⇒放行但警告／自带评审⇒不拦）。
探活只认回执里落档的 `provider/modelId`，⛔ 不看退出码与 `ok:true`；通道不报身份（通用 CLI 宿主／豆包）记
`landing_unverifiable`（放行记账，不冒充核过）。取值只走命名参数，`--dry-run` 在写文件那一层验收，
重复接入默认拒、`--force` 保留你自己加的卡。首次问答（`--interview`）产出草卡不并库。

全量细则（五段细节、船员闸三态、两级探活、随口说角色、多 harness、豆包 harness 两个硬伤、GUI 航海日志三件补救、探活缓存、评审时间预算）⇒ [references/first-run.md](references/first-run.md)。

**实现席三态（1.29.0 · 用户令）**：`implement_command`（外部手，正常路径）／`implementer: "host"`（宿主代做：
循环 ⛔ 不跑命令、不假装实现成功，等 `evidence/implement.done.json`（`files_changed`／`gates`／`why_host`；
可选 `worktree_fingerprint`）到场再 `run --task <id> --resume` 续 build/test/评审；没交接单就停 `implementing`、退出码 3、`result.md` 写明缺什么）／
两者都没有（预检拒 `adapter_missing`）。交接单在跳过实现器航道前先过 schema 与可声明的指纹校验；
坏单记 `host_handoff_invalid`，旧单未声明指纹仍可走但记 `fingerprint_verified=false`。为什么要有第二种：实测外部慢脑（GUI 通道 脑＋oc 手）每回合约 2 分钟，
伪 TTY ＋ `--auto` 能落盘，但 1800s 也走不到「写文件」那一步 ⇒ 它当脑不当手。`timeout_seconds < 3600` 且实现器是外部模型时
`dry-run` 出 `slow_brain_timeout` 警告（不拦，只提醒这钱大概率白花）。

**豆包模式**（2026-11-26 加）：宿主是豆包时整船可以跑在豆包上，要分清两条通道——
`doubao`（CLI，全局一档、落档不可自证）与 `doubao_gui`（命令带 `AUR_GUI=1 AUR_SEAT=… AUR_TIER=…`，
一席一会话、档位在界面选，宿主用 `general_computer_use` 派活并读会话标签落档，`needs_gui_probe` 待核）。
⛔ 硬约束（2026-11-27 实测）：GUI 席起手前 App 必须**已停在「工作」首页**，否则 CLI 找不到「新工作任务」入口、直接 `⛔ 找不到「新工作任务」按钮 … EXIT=2`——它不会自己开新会话，所以这条只能靠**接管**（人切过去或宿主点一次），发船前 `dry-run`／`status`／GUI 都会就这条提醒。
派活步骤、三态表、串台与焦点抢占的处置、降级链，「切到本地电脑」的唯一门道与 `$` 硬雷 ⇒ [references/doubao-mode.md](references/doubao-mode.md)；同类网页 harness 的判定与兜底范式见 [references/web-harness-fallback.md](references/web-harness-fallback.md)；派单三轴（额度／席位／账，默认全开、卡上无需声明）见 [references/dispatch-axis.md](references/dispatch-axis.md)。

## 何时用 / 不用

用在：

- 工作量明确、验收标准可运行验证的工程任务。
- 需要跨轮次实现、修复、测试和证据留痕。
- 希望夜间运行，但预算、分支、路径和合并权仍由人控制。
- 需要把工人、测试和审查分成独立角色。

不用在：

- 没有可验证验收标准的开放性任务。
- 需要立即改源工作区未提交内容的任务。
- 需要直接合并、推送或释放生产凭据的任务。
- 只做库级巡检、skill 交付打包或通用经验检索。

**它不替代**：通用工程经验的判据正本、库级巡检与批量优化编排、skill 写作与交付判据、外发打包——分别由各自工具承担，本件不重复实现。

## 执行规则（执行层契约：spawn／read／collect／kill、事件账本与 resume-brief 见 [executor.md](references/executor.md)）

1. 每个任务必须有：
   - `id`
   - `description`
   - `acceptance`
   - `allowed_paths`
   - `protected_paths`
   - `max_attempts`
   - `timeout_seconds`
   - `cost_ceiling`
2. 实现命令不能给自己的改动投票；验收票与代码审查票分阶段收集。
3. 测试代理只能改允许的测试证据；实现代理不能把任务改成 `done`。
4. 工作在临时 git worktree 和临时分支里。
5. 实现与测试在临时 worktree 中进行；不运行 `git add -A`。签字提交后默认把该卡提交接入正本当前分支。
6. 多数票只把任务推进到 `ready_to_commit`；提交仍需单独授权。默认提交并本地接入正本，不推送、不远端合并；只有 `--no-land`、`AURORA_NO_LAND=1` 或卡上 `land:false` 才只留在任务分支。
7. 只有显式 `--yes` 的 commit 命令能提交，**且必须在交互终端**；非交互调用须 `AURORA_MANUAL_COMMIT=1`（人工当次签字）。
8. 达到单命令超时、配置的总运行时限、重试上限或评审票数不足时停在 `stuck`。
9. 清理不强删有未提交改动的 worktree；必须先明确处置其内容。
10. 证据不足时不补判为通过。
11. **真值表**：任一必需证据失败即 `stuck`；**PASS 不得补偿 FAIL**。裁决只由 `run_task` 的固定代码路径产生，报告与日志不得反向改判。⛔ 但「缺证据」分两种，别混：**必需证据**（build／test／review）缺 ⇒ 失败；**可选证据**（`goal` 的 `goal_check`）缺 ⇒ 记 `ignored_no_check` 警告，按「没声明」处理，⛔ 不补判通过也不停 `stuck`（见 L365）。
12. **任务卡只读主仓库副本**：`load_tasks` 每次从 `.aurora/tasks.json` 加载，worktree 内的任务卡副本不参与裁决——实现器改 worktree 副本无效。⛔ 不另造「不可变 acceptance」机制。
13. **单写者**：同一 task 同时只允许一个 `run`（`.aurora/tasks/<id>/.lock` 上 `flock`，拿不到即退，不改状态）。**状态门**：只有 `pending` 能进 `run`；`stuck` 只能用 `run --resume` 续跑（复用原 worktree 与已写代码；人给的答复另存 `reply.json`，续跑时注入 `$AURORA_REPLY`；**若 acceptance／goal 在 stuck 之后被改过，`--resume` 自己判断：标准变了就按新标准重来**（日志写明 `acceptance changed`，⛔ 不用人记住开关组合）；`--rework` 保留为「标准没变但人就是想丢掉旧 worktree」时用）；`ready_to_commit`／`committed` 一律拒。`init` 只更新卡定义并保留 `state`／`evidence`／`origin`／`worktree`／`branch`／`current_run`，⛔ 不是重置按钮；重跑仍走 `run --resume`，明确丢弃旧树才加 `--rework`。这两条同时挡住 git hook 递归与重复调度。
14. **反馈不裁决**：`feedback_command` 只收建议，产物落 `evidence/feedback.md`，退出码不计 `ready`；跑完必须做二次 diff 扫描，worktree 内任何新写入判 `feedback_side_effect` 并阻断。
15. **并行只在 ready 之前**：同卡不可并行（`.lock` 单写者），异卡可并行（worktree／分支／任务目录各自独立）。并行入口是 `scripts/aurora_parallel.py`，它的产出只是「若干张卡各自跑完」，**不是**一个合并裁决；commit 仍然逐卡人工，⛔ 并行器不调 commit、不写 state。`git worktree add/remove` 由 `.aurora/git.lock` 串行化——那是唯一被共享的资源。
16. **成本读数有边界**：`meter` 可从网关日志回填 `receipt.cost_observed`；没有按调用回报用量的适配器，就不能把 `cost_ceiling` 说成运行中硬闸。总额读数和提供方计费规则都要留来源，未知成本不伪装成零。
17. **卡内自迭代（L0，2026-11-23 晚放宽）**：`max_attempts` 是真循环，且**评审与目标也在循环里**。第 1 次跑 `implement_command`，其后每次跑 `fix_command`（没给 `fix_command` 就只试一次，⛔ 不拿同一份代码空转）。每轮跑完 build＋test，**过了才跑 `goal_check`、生成评审前机器事实草案，再跑验收票决与代码评审**，然后判这一轮是否全绿；不全绿且还有剩余次数就进下一轮，但**只有有效实质 fail 才允许进修复**，abstain／unknown／invalid／reviewer_unavailable／waiting_host_signature 立即有界停修并保留停因，⛔ 拿通道状态烧实现器。逐轮记 `attempts[]`（attempt/stage/step/build/test/review/goal/ok，同时落 `receipt.attempts` 与 `result.md` 的 `Attempts: n/m`）。耗尽写 `reason: attempts_exhausted` ＋ `blocking_stage`（`tests_fail`／`reviews_vote`／`acceptance_vote`／`goal`／`violations`）后 `stuck`。等待宿主签字且实现/build/test 已过、工作树未变时，`--resume` 沿用 task/run/episode，生成新 launch/attempt，并重跑 build/test/goal/评审/宿主签字；这不增加实现或修复预算，工作树一变或出现实质 fail 仍按原上限处理。⛔ 放宽的是「评审与目标能靠重试自愈」，不是「实现器挂了也算过」——`step` 非零退出仍判这轮红。
18. **分歧闸（L1）与评审席**：只有三种**可计算**情况升级——`flaky_evidence`（同一证据在 N 次内翻转，`flip_threshold` 默认 2；有 `fix_command` 时「先失败后通过」算自愈不算翻转）、`review_contradicts_tests`（测试全过但 review 没过）、`goal_contradicts_tests`。⛔ 不接受「模型觉得难」作为升级理由。升级后跑 `panel_commands`（2–3 席，最多 3，成本护栏），各席优先输出单行 JSON `{"verdict":"pass|fail|abstain|split"}`，旧 `verdict: pass` 文本仍兼容；非法 JSON／缺字段／非法枚举显式记 unknown／invalid，均不与 pass/fail 凑一致。多席实质票不一致或任一 split ⇒ `split`，落 `evidence/escalation.json`。**评审席有分歧检测权、没有通过权**：它不写 `state`、不进 `ready` 合取——`split` **不额外阻断**（卡本来就因评审没过而 stuck），只把诊断落 `evidence/escalation.json` 供人定夺，⛔ 不是通过。没配 `panel_commands` 时记 `no_panel`，不静默跳过。⚠️ 口径修正（2026-11-23 晚）：旧文档说「`split` 一律回到人手上，夜间等于该卡报废」，但代码里 `escalation` 从未进 `ready` 合取——真正让夜间报废的是「评审只在循环外跑一次」，已由规则 17 修掉。
19. **前置预检（花钱前拒）**：`run` 在**建 worktree 与跑实现器之前**先过 `preflight_refusals`——`implement`/`build`/`test` 缺失（`implementer: "host"` 的卡豁免 `implement` 一项，见上「实现席三态」）、`review_commands` 为空（`reviews_pass` 恒 False，`ready` 永不成立）一律拒，写 `reason: preflight_refused` 与 `refusals[]` 后 `stuck`。**`goal` 无 `goal_check` 不拒**（2026-11-23 晚放宽）：goal 本来就不进裁决，缺验证手段只记 `goal_without_check` 警告并按 `ignored_no_check` 处理，⛔ 不补判通过。`approval_policy: "none"` 是显式豁免，不再要求 `review_commands`（卡上若仍写了，记 `reviews_ignored` 警告且不执行）。**每条 refusal 必带一句 `fix:`**（缺么补什么、补哪个字段），`result.md` 逐条打印 `- fix：…`——拒绝要给出路，别只丢一句「不合格」。⛔ 不预判实现难不难、⛔ 不预判测试会不会失败；`max_attempts>1` 但无 `fix_command` 只记警告（实际仍在卡内只跑一次）。**1.30.40 加两条**（都出自同一张卡连着撞的两处）：卡内 `python -c` 先编译——`card_command_syntax_error` 直接拒，只编译不执行、取不出代码形态的一律跳过；`allowed_paths` 有绝对路径落在 `--repo` 之外则警告 `allowed_paths_outside_repo`——那些改动永不进 worktree，「只改了允许路径」与「被测指纹」两类证据对它全瞎（不拦，build/test/goal 读绝对路径照样真验）。全码表（拒 7 条／警告 12 条：新增 `acceptance_outside_allowlist`、`lineage_*`）与「写卡四、五约定」（默认朦胧＋来源/元指令/血缘）见 [card-fields.md](references/card-fields.md)。
20. **评审席串行＋盲评**：一次只开一席，出现 `verdict: split` 立即停（`panel_stop: split_found`），两席一致即停（`agreement`），两席互斥即停（`disagreement`）。后席只拿 `AURORA_PANEL_SEAT` 与同一份证据，⛔ 不拿前席 verdict 喂它（否则「席位数＝独立意见来源」是假的）。可选 `panel_budget`（秒）为整组预算，超了停并记 `panel_stop: budget_exhausted`。**只有单席或唯一一席 unknown ⇒ `verdict: panel_incomplete`**，⛔ 不把单席当合议、⛔ 不把 incomplete 当 settled。
21. **执行账本与被测指纹**：每条外部命令追加一行 `evidence/ledger.jsonl`（stage／command／exit／ok／timeout／elapsed／`source: live`／`counts_toward_ready`）；`receipt.fingerprint` 记 worktree 相对 HEAD 的改动＋未跟踪文件内容的 sha256 前缀——**这是被测内容指纹，⛔ 不是 commit hash**（实现器改的是未提交内容，同一 HEAD 会撞键）。build／test／goal／评审／panel／feedback 命令里的主仓绝对路径统一改指当前 worktree；实现器仍读主仓任务真源，不重写。账本只记事实，⛔ 不参与裁决。评审桥必须完整保留验收条款，优先附目标互学账全文；百万级逐份来源账可改为带 SHA-256、分区、读取状态、缺项与采纳 ID 的机器结构摘要，但须明写「不是逐行正文」，⛔ 用静默截断冒充已核验。
22. **停因分级与人的答复（2026-11-23 加）**：停 `stuck` 不等于这活失败了。回执与 `task.json.evidence` 统一补 `resume_kind` 与 `waiting_on`；评审停因再分 `waiting_host_signature`／`reviewer_unavailable`／`review_invalid`／`substantive_fail`；`review_failure` 只保留真实实质 fail，`review_block` 承载全部阻塞事实。只有有效实质 fail 触发实现器修复，其余先补签字或修评审通道。回执与宿主签字都绑定 `task_id/run_id/episode`；同 episode 的普通或等待签字 `--resume` 保留逻辑 run／started_at，只刷新 launch／attempt。人要给话就 `reply --task <id> --text "…"`：答复落 `.aurora/tasks/<id>/reply.json`（`from`／`text`／`at`），⛔ 不写 `tasks.json`；`run --resume` 读到就注入 `$AURORA_REPLY`，`loop.log` 记明来源（没答复则记「裸续跑」）。
23. **主动播报与独立发船（2026-11-30 加）**：长航次默认建议 `run --detach`；引擎与监视器用独立 session、DEVNULL 和日志脱离启动器，重复发船拒绝。主会话用 `watch --follow` 监听 `.aurora/notifications.jsonl`，状态推进入账，阻塞／终态／待签字／停滞／中断强提醒；⛔ 监听不判死活、不改状态。首次待签字立即落 `evidence/waiting.md` 并播报机器闸、改动、票、缺口与下一步命令，⛔ 不替宿主签字。外层中断且无回执时，只从命令一致、build/test 成功且测试前后指纹均等于当前工作树的活账生成 `resume_plan.json`；证据不足或被改动就重跑实现器，build/test/goal/评审/宿主签字不因恢复而豁免；恢复计划保留 task／episode／逻辑 run 并生成新 launch／attempt，不再伪造成功 receipt。

## 并行与内置轻巡狩（1.31.0：全天候自适应）

```bash
python3 scripts/aurora_parallel.py --repo . --plan-only   # 只印容量与批次（⛔ 只读）
python3 scripts/aurora_parallel.py --repo .               # 全部开航：只发第一批
python3 scripts/aurora_parallel.py --repo . --next        # 续发下一批
python3 scripts/aurora_parallel.py --repo . --force-all   # 强制一次全发（用户明确要求才用）
python3 scripts/aurora_parallel.py --repo . --watch       # 持续调度：每批后重采样并续发
python3 scripts/aurora.py --repo . patrol                 # 内置轻巡狩（只读，可 --json）
```

- **全天候自适应，不看钟点**：按实时负载、可用内存、磁盘、用户交互与任务声明资源算航道（上限 4）。升档立即跟随当前资源，变紧或检测到用户活动时立即降档；macOS 可读输入空闲时，活动用户立即降 1 档，其它平台或读取失败记 `unknown`，⛔ 不谎称无人使用。
- **资源与独航分开**：`resources.memory_mb/disk_mb` 逐张扣预算；未声明时按 640 MB 内存／512 MB 盘的激进缺省估算，只有实测需求才写更大值。`cost_ceiling` 只管成本、`total_timeout_seconds` 只管超时，均不再强制独航。改执行器、显式 `exclusive`、同坞与 `resource_group` 仍串行；长任务可与轻任务共存。磁盘按 `st_blocks` 真实块占用，Docker.raw 等稀疏文件的逻辑上限不挤航道；无此字段的平台回退逻辑大小并标注。
- **内置轻巡狩零依赖**：`patrol.py` 统一采 CPU／负载、内存、磁盘、进程与航道占位，报陈旧占位、疑似无进度与瓶颈。默认只读；`--execute` 与持续调度只清确死占位、复用脏保护回收终态干净 worktree、唤醒已满足依赖。⛔ 不杀进程、不碰脏树、不删 evidence、不卸载服务、不改系统设置；不需要外部巡狩Lustratio。
- **持续调度**：`--watch` 每批后重采样并续发；本批未全 ready 就停下等复核，不无限重试烧钱。只到 ready，commit／push 与权限闸不变。
- **更表与部署表**：每卡版本化 `plan.json` 记录所有权、步骤、验收指纹与重规划触发器；可选 `plan_command`／`replan_command` 做只读规划与修计划。`.aurora/board.jsonl` 公开寻址、留证据引用，只有协调权。`depends_on` 未满足进 `waiting`，满足后巡狩恢复 `pending`。
- **独立协调页**：`/coordination` 看计划、号令板与依赖；`/` 默认仍是现有航海日志。
- 盘按**整仓检出**算（实测约 330 MB／卡，稀疏检出落地前省不掉），⛔ 不拿 `allowed_paths` 的体积冒充 worktree；读不出的读数按保守档并写明「读不出」，⛔ 不当「没限制」；估时取历史 `receipt.json` elapsed 中位数，没样本就留空、⛔ 不编数；`--budget` 只做上限之和预检（超了即 `budget_refused`），真实计量要走能记账的网关、数字只当旁证。
- **自动串行（1.30.9）**：撞同一处的卡默认排一队——只在本进程内给同名 `berth-xxxxxxxx`，⛔ 不写回卡、⛔ 不并卡；`--no-auto-serial` 才一起发（批次栏也不再把它们排成一队）。
- **同坞预警（1.30.4／1.30.7）**：`allowed_paths` 相同或一方裹在另一方里（`src/` 与 `src/search/`）就算撞；按「处」聚簇（N 张卡撞一处只报一行），给可粘贴的 `resource_group` 与「疑似同一件事」（acceptance 指纹相同）候选；读不出的单列 unknown，⛔ 不当「没冲突」。要真串行靠 `resource_group`，要并卡靠人；旧的两两清单用 `--verbose`。
- 同一 `resource_group` 只在同一并行器进程内串行（两个并行器同开各持各的锁）：并发事故常是抢同一端口／本地库／账号，不是文件冲突。输出按卡加前缀（`[task-id] …`），每卡另有 `loop.log`；末行汇总只读 `task.json`，不产生裁决。
- 容量算法、批次排法、卡集「索引 ∪ 盘上」口径 ⇒ [references/parallel.md](references/parallel.md)

## 有限二叉树（1.27.0 · 口径未定时自己往下走）

遇到「两种写法都说得通、用户又不在场」的口径题，**不停船、也不赌**：开一棵有限二叉，两臂都做、都留证据，
默认臂推进，收束时把整棵树摊开交给用户挑。上限（二叉／深 2／每卡 3 棵／每臂 2 轮）刻在 `forks.py` 常量里，
CLI 不开后门；动作序 `plan → split → set → close`，改判走 `choose --reason`。
机制、`forks advise` 的算形态、树住哪、审计怎么对账——全在 [references/forks.md](references/forks.md)；判据边界见 `references/crew.md` §决策权在船内。

## 外部网关与计量（opt-in）

网关与计量器都只当旁证：命令侧按 `AURORA_STAGE`／`AURORA_MODEL_GROUP` 自己选路，本件只看退出码；`meter` 只读网关日志回填 `cost_observed`，⛔ 不改 `state`／`ready`／`cost`（理由：让外部服务的数字改判，等于把裁决权交出去）。
变量表、按阶段选组示例、`meter` 的三条边界 ⇒ [gateway.md](references/gateway.md)。

## 状态流转（一张卡怎么走完一夜）

```text
pending ──init──► planning ──预检不过──► stuck(preflight_refused / adapter_missing /
                                            acceptance_commands_missing)
                     │
                     ▼   L0 卡内自迭代，最多 max_attempts 轮
        ┌────────────────────────────────────────────────┐
        │ 第1轮 implement_command                        │
        │ 第2轮起 fix_command  ← 没配 fix_command 只有 1 次机会 │
        │        ▼                                       │
        │ build ──► test    硬门：任一非零退出 ⇒ 本轮判红  │
        │        ▼          都过了才往下（测试就红时评审没意义）│
        │ goal_check ──► 机器事实草案 ──► 验收/评审票决      │
        │        ▼                                       │
        │ 本轮全绿？是 ⇒ 跳出；否 ⇒ 还有轮次就下一轮，否则 stuck │
        │                            reason: attempts_exhausted
        │                            blocking_stage: tests_fail /
        │                              reviews_vote / acceptance_vote /
        │                              goal / violations
        └────────────────────────────────────────────────┘
                     ▼
ready_to_commit ──commit --task <id> --yes──► committed
                     ▲  必须在交互终端；非交互须 AURORA_MANUAL_COMMIT=1
                     │  默认提交后 cherry-pick 接入正本；--no-land 可只留分支
                     │  ⛔ 无 push / 远端 merge / 部署入口
stuck ──run --resume──┘  复用已验证实现；build/test/goal/评审/宿主签字重跑
                          ├─ 等宿主签字 ⇒ 同轮身份补跑闸门；验收标准改过 ⇒ 自动重来
                          ├─ 加 --rework ⇒ 强制丢弃旧 worktree
                          └─ 人给了答复 ⇒ 注入 $AURORA_REPLY
```

**L1 分歧闸**（旁路诊断，不进裁决）：只在三种**可计算**情况下触发（`flaky_evidence`／`review_contradicts_tests`／`goal_contradicts_tests`，判据见规则 18），触发后按规则 20 串行盲评 `panel_commands`（2–3 席），结果落 `evidence/escalation.json`。**评审席有分歧检测权、没有通过权**：不写 `state`、不进 `ready` 合取，`split` 不额外阻断（卡本来就因评审没过而 stuck），只把诊断留给人。

**停 `stuck` 不等于失败。** 回执里有 `resume_kind`（`fix_card`／`awaiting_budget`／`rework`／`awaiting_panel`／`unknown`）和 `waiting_on`（在等谁做什么），回答「续跑算不算合理」。

`cancelled` 可从任意状态进入。状态存于任务目录：`task.json`（状态真源）、`evidence/receipt.json`、`evidence/result.md`、`evidence/feedback.md`（只在配了 `feedback_command` 时）、`alternative_route.md`、`.lock`（run 单写者锁）、`loop.log`／`loop.jsonl`（人读／机读双写）。

`task.json` 是状态真源，日志和报告只能说明，不可反向改判任务状态。`evidence/feedback.md` 同样是**说明性证据**，⛔ 不得被当作裁决输入。

`alternative_route.md` 是实现器提「更省事的路线」的唯一落点，**写在任务目录、不写 worktree**（写进 worktree 会被 `changed_paths` 判 `outside_allowlist` 直接阻断）。它只作论据：⛔ 不改 `acceptance`／`goal_check`，⛔ 不进裁决。

## 任务卡格式

最小可用的一张卡（八条必填全在；角色默认继承全局配置）：

```json
{
  "id": "search-pagination",
  "description": "为 GET /api/search 增加分页。",
  "acceptance": ["page=2 返回第二页且包含稳定 next_page"],
  "allowed_paths": ["src/search/", "tests/search/"],
  "protected_paths": [".env", "secrets/"],
  "build_command": "python3 -m compileall src",
  "test_command": "python3 -m unittest discover tests",
  "max_attempts": 3,
  "timeout_seconds": 1800,
  "cost_ceiling": 10.0
}
```

> **写卡 agent 默认不得指定角色。** `implement_command`、`fix_command`、`review_commands`、`sailor_model`、`reviewer_models`、`panel_commands` 与 `crew` 段默认全部留空，发船时继承 `~/.config/aurora/crew.json`；⛔ 不把当前会话的模型、上次航次的水手或全局默认命令复制进新卡。只有**用户明确要求这张卡使用某个角色／模型／命令**时，才写对应覆盖字段，并在出处或 `known_gaps` 记下用户指定；用户只说「换全局水手」不等于授权所有新卡固化该席。旧卡已有的显式覆盖保持兼容，不批量清洗。

`fix_command`、`goal_check`、`panel_commands`、`approval_policy`、`risk`、`smoke_command`、`falsifier` 这些是可选的，按需加（`falsifier`＝非空字符串数组，写「什么情况这张卡应判失败」的反向用例，只校验形状、⛔ 不进 `ready` 合取，进 `verdict.md` 缺口栏标「卡上判负条件」，旧卡兼容；**快道**：卡显式 `risk:low`＋`smoke_command` 且改动全在 docs/注释白名单、无 CI/构建/配置/Schema/安全红线、≤3 文件时，前台只跑 smoke 就放行，全量 test 后台补跑落 `evidence/deferred_test.json`；⛔ 判据链不变、smoke 红照旧重试；回执记 `risk`/`fast_lane`/`deferred_full_test`）。全部字段、默认值、容易踩的坑见[任务卡字段速查](#任务卡字段速查)。

### 任务卡字段速查

全部字段、默认值、五个容易踩的坑见 **[card-fields.md](references/card-fields.md)**。

写卡时记五条就够：
- 八条必填缺一个 `validate_task` 直接拒（`acceptance` 必须是列表，字符串会被拒）；
- `allowed_paths` 指向的目录必须在仓库里真实存在（git 不跟踪空目录，先种 `.gitkeep`）；
- `goal` 不给 `goal_check` 只记 `ignored_no_check` 警告，⛔ 不停 `stuck` 也不补判通过；
- 用户明确要求给**这一趟**单独换船长／大副时，才在卡上写 `crew` 段（整席覆盖全局，⛔ 不写回 `~/.config/aurora/crew.json`）。
- 想走快道只在卡上写 `risk:low`＋`smoke_command`；脚本另按改动实据判，撞红线自动升全量（详见 card-fields.md）。

## 收卡与批次门（1.30.9）

`aurora.py intake --dir cards` 收 `cards/*.md｜*.json`（一张一卡，校验过才入库）；`aurora.py preflight` 发船前问清整批（只读）。

- **收卡 = 有出处**：卡可来自你自己，也可来自另一个 agent 会话按天明渡格式拟的卡；`> 出处：…` 那行与文件 sha256 一起落 `origin`，事后能答「哪来的、改过没有」。
- **收进来不等于收讫**：字段校验＋`preflight_refusals` 双检，永远到不了 `ready` 的卡当场拒；id 已在库也拒，只有「仍 pending ＋显式 `--force`」才替，跑过签过的卡不给替。
- **批次门只读**：逐卡硬伤、四席缺位／探不通、`cost_ceiling` 之和、同坞处数与自动串行组；退出码 `4`＝有硬伤。细节与坑见 [references/intake.md](references/intake.md)。

### 改卡前三条（2026-12-01，aurora-guard-p1）

2026-12-01 两件事：宿主把**已入港**的 `mutual-learning-operations-p1` 当未竟卡改了卡面，改动只能整件回滚；
同时两张卡撞同一个航次码 `61128VF`，而 `status` 照常显示、没人报错。两条都不是「不知道规矩」，
是**规矩没落成闸**。所以动手改任何卡面之前，先过这三条：

1. **先查状态**：`aurora cardcheck --path cards/<卡面>.md`。
   `rc=0` pending 可改；`rc=3` **已入港，改卡面无效**，走 supersede；`rc=4` 卡面本身不成立或库里没这张卡。
2. **再查撞号**：`aurora codes`。`rc=2` 先修号（`codes --fix` 只动 pending 未发船的卡）再谈改卡。
3. **committed 卡面只读**：改动以 `<id>-p2` 形式开新卡并引用旧卡（`origin` 里写清「supersede <旧 id>」），
   ⛔ 不改旧卡卡面、⛔ 不改旧卡 `state`。

`intake` 撞已存在非 pending id 时复述**同一套话术**（不再只说「已在库」），且 `--force` 对它无效。
三状态写面表、supersede 命名、撞号处置四步（发现→`codes --fix`→`codes` 复扫→CHANGELOG 留痕）
见 [references/card-lifecycle.md](references/card-lifecycle.md)。

## 技能连锁（1.30.11）

`aurora intake` 收卡时会算一次「这张卡该读哪几卷技能」，写进卡上的**建议位** `skills`：
`[{name, path, relation, why}]`，最多三件。发船时拼成 `$AURORA_SKILLS`（一行一件 `名字｜路径｜关系｜为什么`）。
⛔ 只递位置、不读技能正文、⛔ 不进 `ready` 合取——技能是参考资料，证据才是裁决。

- 两种关系别混：`touches`（卡要动这个技能的地盘）只该挂**它自己的自检**，`applies`（卡里点了名）才挂正文。
- 索引来磁盘，⛔ 不是常量：`aurora skills --build` 把本包带出去的技能扫成 `chain.manifest.json`，
  加技能＝放目录＋重跑一次，匹配器不动。公开版用 `AURORA_CHAIN_MODE=manifest` 只认清单。
- 只在真命中时挂（路径段命中／名字命中），⛔ 不猜产出物类型；`--no-chain` 一件不挂，人写的 `skills` 优先。
- 细则、两种关系的判据、发布流程：[references/skill-chain.md](references/skill-chain.md)。

## 三方证据

成功需要三类证据分别成立：

| 证据 | 来源 | 判定 |
|---|---|---|
| diff 范围 | git 状态与白名单 | 是否只改允许路径，是否碰保护路径 |
| 测试证据 | build/test 命令的 exit 与输出摘要 | 是否真的运行且通过 |
| 审查证据 | review_commands 的结构化 verdict、身份与证据指纹 | 是否有独立审查方给出有效 pass，且无实质 fail／非实质阻塞 |
| 目标证据（可选） | `goal_check` 的退出码与输出摘要 | 目标是否达成；声明了 goal 却缺这条＝失败 |

任一证据缺席、模糊或失败，都不能进入 `ready_to_commit`。**PASS 不得补偿 FAIL**：测试通过不能抵消目标未达成，反之亦然。`feedback_command` 与 `evidence/feedback.md` **不在此表**——它们是说明，不是证据。

## 任务卡怎么写（六问自检）

写卡之前先自答这六问，⛔ 不要另建第二套校验器（`validate_task` 只守字段齐备与类型）。先确认角色字段保持空缺，除非用户明确点名本卡角色：

1. **步骤**：这件事人来做，第一步到第几步？
2. **要留意的地方**：哪些坑你会不假思索地避开？（这些正是 agent 不知道的）
3. **用到的工具**：需要哪些应用、命令、数据源？
4. **怎么检查**：做对了怎么看出来？对不上时信哪个？
5. **信息从哪来**：输入从哪个系统、哪个字段来？
6. **反馈从哪来**：出问题谁会发现、从哪条记录发现？

答不全不阻断执行（旧卡兼容），但缺项的地方就是 `goal_check` 该补的地方。答得好的产物写进 `description` 与 `goal`，⛔ 不落 `brief.md` 这类第二真源。**第 4 问「怎么检查」可顺手写进可选字段 `falsifier`**（什么情况这张卡应判失败，非空字符串数组）——它逼写卡人把隐性假设显性化，⛔ 不进裁决，只在 `verdict.md` 缺口栏显示。

**判断类样例（`judgment_cases`）**：本件不设顶层字段。需要判例时，把它写进 `review_commands` 所用的 fixture 里（由命令消费）；`aurora.py` 按 JSON verdict 字段、身份与证据指纹裁决，旧文本格式仅作兼容，退出码不能单独伪造通过或实质 fail。

## 成本与不可逆动作

脚本硬核：

- 超过 `cost_ceiling`立即停，不再启动下一轮。
- 超过 `timeout_seconds`立即终止当前子进程。
- 超过 `max_attempts`进入 `stuck`。
- commit 不可隐式发生；必须显式 `--yes`，且在交互终端（非交互须 `AURORA_MANUAL_COMMIT=1`）。低风险卡可走 `autocommit`（卡上 `auto_commit:true`＋`risk:low`＋`ready`＋改动只在主仓 git 内，条件全满足才提交，⛔ 无 push、失败返回 3）；签字闸默认不动。**提交即接入正本**：成功后默认把该分支还没等价合入的提交 cherry-pick 进正本当前分支。只有 `commit/autocommit --no-land`、`AURORA_NO_LAND=1` 或卡上 `land:false` 才只留在任务分支。暂存区脏／同文件有人的未提交改动／冲突时，提交仍成功但明确报“尚未接入正本”，分支原样保留，并给 `aurora land --task <id>` 续接；已接入过则明确报“无需重复接入”，不重复造提交。改在外部仓的卡只提交到该仓，并明确说明未接入 `--repo` 正本。
- 无 push、无远端合并、无生产部署入口；`land` 只做本地 cherry-pick 进正本当前分支。
- 只在临时 worktree 上运行外部命令。
- 同一 task 单写者（`flock`）；只有 `pending` 能进 `run`。

不可逆工作不能交给默认无人值守路径。只有人实际把选择落成参数时才允许提交。

## 立意边界

天明渡Aurora 是**受控工程任务的可恢复长程执行工位**，不是自主编码代理。执行可无人值守，放行须有可审计的多方判据：签字提交默认接入本地正本、默认不推送、不远端合并，不自行扩大权限或预算；预算、尝试数、票数三项任一越线即停在原地等人，而不是自行降级绕过。**决策权在船内**（2026-11-26 用户令）：工程内部的事——体量下沉、判据归位、补闸、修死链、重跑闸、换通道——由当事角色当场判、当场做、当场记账，⛔ 不升给用户；只有「动既定口径／改交付范围／真缺能力」三类才上呈。判据与可逆性分界见 [crew.md](references/crew.md#决策权在船内2026-11-26-用户令)。

## 交接与换 agent（2026-11-24）

这条针对的是一个具体事故形态：agent 用久了，活都做成了，但换一个 agent／换一台机器就迁不过去——因为状态、用法、依赖全长在某个宿主的目录里。本件能保证的只有其中一件：**任务状态跟着仓库走**。

- **`.aurora/` 是仓库内的相对路径**，一张卡的卡集、回执、账本、证据都在 `.aurora/tasks/<id>/` 里。换 agent、换机器、换模型，先读 `status --json` 就能接着干；⛔ 不在 `~/.config`、`~/.local` 之类宿主目录留任何状态。
- **唯一例外是 `worktree` 与 `branch` 字段**——那是机器本地状态（worktree 就在本机盘上），换机器后旧值失效是正常的：`clean` 会按清单回收，`--rework` 重新开。
- **`status --portable`** 扫卡集（`.aurora/tasks.json` 与每张卡的 `task.json`），把卡里的绝对路径与 `~/` 点名出来。搬仓库前跑一次；⛔ 它是**审计不是门禁**，`run` 不会因为它拒跑（老仓库里带绝对路径的旧卡照常能用）。
- **`status` 末尾给三行读数**：`.aurora` 占用、同 `resource_group` 的多卡、`ready_to_commit`／`stuck` 超过 `--stale-days`（默认 7）没动的「陈旧」标记。三行都只是显示，⛔ 不改 `state`、不进裁决。
- **`run` 会在花钱前说一句「同组已有人在跑」**：`resource_group` 的串行原本只在同一个并行器进程内有效，两个并行器同开、或人手动 run 时彼此看不见；现在探一次 `.lock`，活着的同组卡会被点名。⛔ 只警告不拒（两张卡可能只是共享一个本地库，并非同一份资源）。

**为什么不做「认领制」**：先查有没有同类任务、有就认领、没有就开工单，那套属于**调度器**（谁派活、谁排队）。本件是单机 `flock` 执行器，不是分布式调度；把它做成认领制，就要引入跨机注册表与租约，与「零依赖、拷过去就能跑」直接冲突。

## 来源游标与投递三态（2026-11-25）

**⛔ 本件只记事实，不替命令判定。** 三条都针对长程／周期任务的记账事故：① 游标（`sources`）用「上次读到哪」替掉固定时间窗，读失败只写 `last_fail`、游标不动；② 投递三态（`deliver`：`confirmed`／`maybe`／`not_sent`）落 `evidence/delivery.json`，⛔ 不改 `state`；③ 用户规则读不到就停（`hard_gate_unreadable`，退出码 8），⛔ 不按默认值继续。

全量细则（游标字段、三态表、幂等与 `delivery_pending`）⇒ [references/sources-and-delivery.md](references/sources-and-delivery.md)。

## 能力边界

worktree 白名单是**约定层约束**，不是 OS 级沙箱。它只限定命令的起始工作目录，不能阻止被执行的命令访问、修改或删除 worktree 之外的文件。本 skill 不宣称具备文件系统隔离能力；需要隔离请使用 VM / 容器 / 系统级沙箱。

**规则读不到时本件选择停，不是猜**：卡内副本坏了、白名单里混了空串，都属于「规则来源不明」。⛔ 不退回默认值继续跑（`hard_gate_unreadable`）；这类停因的证据在 `evidence/receipt.json` 里，修法是重铺 `init` 或按 `status --json` 重建副本。

**白名单管不到的，是「全局副作用」**：`pip install --user`、往 `~/` 下再下一份浏览器、改宿主解释器、写 `/usr/local`——这些都不在 worktree 路径层上，本件**零观测**。它们不触发 `outside_allowlist`（路径没变），也不改指纹，只会在半年后变成「删了宿主一串服务跟着崩」。对策只能写在卡上：卡里的命令自己负责隔离（venv／容器／`PYTHONNOUSERSITE`），⛔ 别指望本件替你拦。这类「方向偏了」的选择由 `review_commands` 与卡上 `forbidden` 负责，本件只保证它们跑过、退出码为 0。

## 门面与命名

- 机器名：`aurora-crossing`
- 正名：`天明渡Aurora`
- 附属标签：`工程续航`
- 拉丁槽：`Aurora` 是拉丁语黎明真词；本件只用词义旁证，不声明完整拉丁化功能名。

名字、意象落位和诚实缺口见 README「命名」一段（已简）。

## 验收

```bash
python3 scripts/selftest.py
python3 scripts/aurora.py --help
```

离线自检必须覆盖：worktree 约束、白名单、保护路径、成本上限、超时、禁止隐式 commit、未验证测试不得通过、清理可逆性、`goal_check` 通过／失败／缺失三种走向、状态门与单写者锁、反馈副作用阻断、**并行（异卡同跑／真并发重叠／同卡互斥／预算预检）**、**首次接入（干跑不落盘／落地写卡／重跑不覆盖用户卡）**、**单入口透传与计量**、**L0 自愈／attempts 耗尽／resume 复用 worktree／评审席检出 split 但不放行／无 panel 记 no_panel**、**前置预检（goal 缺 check／review 为空提前拒）**、**串行席（两席一致即停／单席记 incomplete／预算切席）**、**账本与指纹**、**首航问话（角色映射／缺船长拒／草卡不污染 tasks.json／草卡缺口点名／非交互不许产半张卡）**、**停因分级（预检 fix 字段／attempts 耗尽归 rework／答复落盘并在 resume 注入 `$AURORA_REPLY`／日志记答复来源）**、**放宽（评审挂掉能在卡内自愈／`approval_policy=none` 记豁免／resume 遇验收标准变更自动按新标准重来／`--rework` 强制丢弃旧 worktree 重来）**、**交接批（`--portable` 空卡集与含绝对路径两向／`forbidden` 真的进 `$AURORA_FORBIDDEN`／同组跨进程活卡被点名／陈旧标记只显示不改 state／`.aurora` 体积有读数）**、**彩蛋与语气（表头不自带说明／同卡两次 `status` 异象一致／`always` 必有、`never` 必无／不泄进 `--json` 与 `--plain`）**、**独立性与语气（同源票默认作废／`multi_session` 全票一致才放行且打标／`single_model_serial` 只作建议／放宽却不给模型二元组 init 即拒／回执写明「不含跨厂商证据」／`--plain` 只去掉语气块、事实行不变）**、**记账批（`--fail` 不动游标／`--ok` 推进并清 last_fail／未声明的来源被拒且不落盘／游标真的进 `$AURORA_SOURCES`／`maybe` 记 `待核` 且 confirmed 幂等／卡内副本坏掉 `hard_gate_unreadable` 停跑）**（用例数见 `python3 scripts/selftest.py` 的 `SUMMARY` 输出）。

> 自检里的外部命令一律 `shlex.quote(sys.executable)`：应用包内的 python 路径带空格，不 quote 会被 `/bin/sh` 截在第一个空格上，整条用例变成 exit 127 的假失败（本次踩过）。

**判据与索引（1.30.6）**：判据一条一个文件放在 `judgments/`，[references/judgments.md](references/judgments.md) 由 `python3 scripts/gen_index.py` 单向生成，⛔ 手改即红（`--check` 已进自检）；`kind: gate` 必须带 `> proof:`，且点名的用例要真在 `scripts/selftest.py` 里——没武装过的闸只能叫提醒。已知红登记在 `scripts/selftest-baseline.txt`（`用例名 :: 原因 :: 复查日期`）：登记过的不拦回归，没登记的当场召回。缺口栏见 [gap-column](judgments/gap-column.md)。

## 放宽档（2026-11-23 晚）

原来是「宁可跑得慢、跑得烦，也绝不翻车」。对大型重构是美德，对挂机过夜跑是折磨。
这一轮只放宽**判断体验**，不动**不可逆边界**：

| 以前 | 现在 | 边界有没有松 |
|---|---|---|
| 评审／目标只在循环外跑一次，挂一次就 `stuck` | 每轮都跑，能靠 `fix_command` 自愈，`max_attempts` 兜底 | 只加自愈 |
| `goal` 缺 `goal_check` ⇒ 预检拒整卡 | 记 `ignored_no_check` 警告，按「没声明」处理 | 没松：⛔ 不伪造证据 |
| 必须有 `review_commands`，否则预检拒 | `approval_policy: "none"` 显式豁免，退化为单模型连续尝试 | 要显式声明 |
| 改了验收标准再 `resume` 拿旧代码验新标准 | 比 `acceptance_fingerprint`，变了就按新标准重来；`--rework` 强制丢弃旧 worktree | 更紧了 |
| 评审挂掉直接 `attempts_exhausted`，无诊断 | 停卡前也跑分歧闸，`escalation.json` 一定落盘 | 只加诊断 |

⛔ 没动的：worktree 约束、白名单与保护路径、`cost_ceiling`、`timeout_seconds`、单写者 `flock`、`pending` 状态门、
commit 必须交互终端（`AURORA_MANUAL_COMMIT=1`）、默认提交后接入本地正本、无 push／远端 merge／部署入口、指纹对账。

### GUI 只读航海日志（2026-11-26）

GUI 是常驻服务（`aurora.py view`），端口 8870–8889，无鉴权、只读、不写 `.aurora`。启动／关闭／常驻边界、
快照与成本两条读、三件读数件、显示层分层与动效封顶，全部见 [dx.md](references/dx.md#gui-只读航海日志2026-11-262026-12-01-从-skillmd-移入)。

## DX 档（2026-11-24）

上一档解决「能不能跑完」，这一档解决「第一次用会不会撞墙」——十四处新手坑的逐条对照
（演示卡、Windows 锁、`status` 人读摘要、`--json`、`AuroraError.fix`、`--resume` 自判断、
`setup.py` 分组、`install-cli.sh`、`--version`、`diff --task`、`loop.jsonl` 等）
见 [dx.md](references/dx.md)。⛔ 那一档不动任何裁决逻辑。**闸红 ≠ 活错**（2026-11-27）：登记/编码类琐碎失败由 `scripts/trivial_failure.py` 分诊，`blocking_stage` 记 `tests_fail_trivial`，⛔ 不让人误以为活没干完——判据见 [dx.md](references/dx.md#闸红--活错琐碎失败不该显示成搁浅2026-11-27)。

### 退出码

| 码 | 含义 |
|---|---|
| `0` | 成功（`ready_to_commit`／`committed`／查询类命令正常返回） |
| `2` | 通用失败（未细分的错误） |
| `3` | 需人工签字（`commit` 缺 `--yes` 或非交互终端；`autocommit` 授权条件不满足） |
| `4` | 预检拒（卡本身不成立，还没花钱）；`wait` 等到超时仍未到终态（`EXIT_WAIT_TIMEOUT`） |
| `5` | 重试用尽（测试红／评审红／目标未达成） |
| `6` | 越界（改动越过 `allowed_paths`／`protected_paths`） |
| `7` | 并发冲突（同一张卡已有 run 在跑） |
| `8` | 状态门拒（当前状态不允许这个动作） |
| `9` | 验收标准变更（`--resume` 时标准被改过） |
| `10` | 清理遇脏 worktree（原样保留，未删除） |
| `11` | 交付未完成（commit 已成功，但 land 被阻断／跳过；分支已保留） |

`codes` 与 `cardcheck` 复用既有码，⛔ 不新开数字：撞号／格式异常退 `2`（通用失败），
`cardcheck` 遇已入港卡退 `3`（需人工签字＝人得开 supersede 新卡），卡面不成立／库里没这张卡退 `4`（入口就拒，还没花钱）。

⛔ 不可逆边界一条没动（清单见「放宽档」末段）；实现器非零退出仍判红。

### 靠岸通知与取件口

航次跑完必须看得见。三件各司其职，细节与字段表见 [references/notify.md](references/notify.md)：

- **通知结果入账**：`.aurora/notifications.jsonl` 每条带 `notify`（`method`／`rc`／`err`／`ms`）。
  启用的通道都执行并记账。命令前设置 `AURORA_DESKTOP_NOTIFY=0` 可关闭本机弹窗，
  保留已配置的 `AURORA_NOTIFY_CMD`、通知账和取件口。通道失败时仍往 stderr 打一行「提醒未送达」。
- **取件口**：终态写 `.aurora/inbox/<task_id>.json`（`state`／`ts`／`reason`／`name`／`attempts`），
  重复写幂等且保留 `read`。`aurora inbox` 列未读，`--read [--task <id>]` 清读。
- **阻塞等待**：`aurora wait --task <id>` 阻塞到终态（已是终态立即 0，超时退 4）。只读。

GUI 顶栏与页面 `<title>` 显示未读数（如「天明渡 · 航海日志 · 1 未读」），靠岸后随现有轮询自动可见；
未读为 0 时不显示计数。`run`（含 `--detach`）启动视图时打印本机与局域网地址，
`--no-view` 时明确打一行说明未启动。

## 独立性与语气（2026-11-25，1.13.0）

这一档回答一个被反复问到的问题：**只有一两个模型的人，能不能靠「不断开无上下文的子会话」拿到独立性？**
答案是：能拿到**隔离**，拿不到**独立**。代码只按 `(provider, model)` 二元组判同源，⛔ 不看会话、进程、提示词——
所以同模型开五个子会话，在默认档下五票全废，那张卡在 `majority` 下永远进不了 `ready`。这是设计，不是 bug。

| 档位 | 票怎么算 | 放行判据 | 回执会写什么 |
|---|---|---|---|
| `cross_vendor`（默认） | 与实现器同源 ⇒ 作废 `same_source_as_sailor` | ≥2/3 有效通过票 | 无额外声明 |
| `multi_session` | 同源票**有效**，票面记 `independence: same_vendor` | **全票一致**（不是 2/3）｜同厂商一致性会虚高 | `Independence: same_vendor ⚠️ …本卡放行不含跨厂商证据` |
| `single_model_serial` | 票照跑，但**不入裁决** | 不设 `blocked_reason`；放行靠人签字 | `Independence: advisory_single_model ⚠️ 只作建议` |

**为什么门槛反而更严。** 同模型重复采样买到的是「上下文不互相污染」，买不到「同一权重、同一训练分布、同一盲点」。同模型两次漏掉同一边界条件，票会一致——一致不等于对，所以 `multi_session` 不许用 2/3，只许全票一致。

**「准隔离」还得卡上自己做到**：每席新进程、看不到前席产物、不同指令框架（一席看 diff、一席看验收清单，比同一问题问三遍有用）、随机种子或温度不同。本件只提供票面打标与判据，⛔ 不替你起会话。

**语气层（展示层，细则见 [voice.md](references/voice.md)）**：`status` 摘要下、`run` 靠岸时多一块「航海日志」
（1.25.1，标题标 `[status]`／`[run]`）——船位／星位／天光／呼号／来源账／投递账，借温州→上海这条真航段
（`28.0°N`→`31.2°N` 就是航程）。每行末尾挂真值锚点（`[state=implementing]`、`[lat=31.2]`、
`[sources=3 stale=1]`），看不懂隐喻照锚点读。另有克苏鲁异象（确定性掷骰）、风物旁白、时代带
（1877–1999 五段，同一次任务内自洽）、浙南口气。**五个显示槽可现场写**
（`atmosphere --slot place|star|light|flavor|anomaly|hail_echo --set '…'`，≤48 字）：船位／星位／天光／
旁白／呼号回声交给 agent 演绎；⛔ 真值锚点（`state`／`lat`／`era`／呼号本身）仍由代码算、agent 碰不到——
呼号回声与真值行分锚点（`[hail]`／`[hail_echo]`）。现场句按节奏（每 10 次心跳）复述进 `loop.log`。
⛔ 不替换任何事实：状态名、数字、下一步命令仍原样单独成行，语气块里每个数字在上面的正经行里都有同一份；
`--json`／`--plain`／回执／`result.md` 里一个字都没有，不参与裁决。关掉用 `status --plain`（或 `AURORA_VOICE=plain`）。

## 诚实缺口（2026-11-23）

本件做不到、或只做到一半的地方，逐条列在 [honest-gaps.md](references/honest-gaps.md)：`goal_check` 只认退出码、
游标语义不在本件、投递三态不防撒谎、并行不保证互不干扰、`--budget` 是上限之和而非真实计量、
评审席只检测不裁决、缓存（T1）未实现、指纹覆盖边界等。⛔ 是已知局限，不是待办承诺。
- **反哺**：本轮经验除落本 skill 外，是否还该回落给配套库与同域 skill——判据、三步动作与「判 0 也要报账」见库根联动说明（⛔ 不在本文件复述）。
