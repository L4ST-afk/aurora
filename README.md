# 天明渡Aurora

> 午发麻行，夜入溟沧；
> 雾深迷向，塔影为航；
> 俟彼曙光，乃泊津梁。

> 三百一十六里夜航，雾里难丈量。
> 独以船线・舱界・账本维纲。
> 汽笛三响，长夜相将；
> 天明十六铺，东海已渡港。

长程执行 skill：夜里跨会话继续实现、测试、修复和审查，每轮停下来等你验。约束来自你写在卡上的验收命令与人工 commit 门，而不是模型自觉。

## 定位

- 隔离 worktree 与临时分支
- 确定的任务状态机（只有 `pending` 能进 `run`，单 task 单写者）
- 只在你会签的路径里改文件；保护路径一律不碰
- 硬性超时、重试和成本上限
- 证据由命令给，不由模型说：build/test 留真退出码，评审席留 verdict，没人写「我觉得成了」；另可选目标证据（`goal_check`）与反馈说明（`feedback_command`）
- **卡内自迭代（L0）**：`max_attempts` 是真循环，第 2 轮起交给 `fix_command`，逐轮记 `attempts[]`
- **分歧闸（L1）**：只在三种可计算的信号上升级评审席——同一份代码先过后失败（`flaky_evidence`）、测试过了评审却不过（`review_contradicts_tests`）、`goal_check` 与测试结论相反（`goal_contradicts_tests`）。评审席（`panel_commands`，≤3 席）**串行开、盲评、两席一致即停**，`panel_budget` 卡整组墙钟；它只产出 `settled`／`split`，**只检测、不裁决**，永不写状态
- **前置预检**：`goal` 无 `goal_check`、`review_commands` 为空这类「永远不可能 ready」的卡，在**建 worktree 与跑实现器之前**就拒（`preflight_refused`）
- **执行账本**：每条命令落 `evidence/ledger.jsonl`（`source: live`＋`counts_toward_ready`），`receipt.fingerprint` 用 worktree 改动＋未跟踪内容算被测指纹，不用 commit hash
- 默认不合并、不推送；commit 须交互终端（非交互须 `AURORA_MANUAL_COMMIT=1`）
- 异卡可并行（`aurora_parallel.py`），同卡永远单写者；阶段身份经 `AURORA_STAGE`／`AURORA_MODEL_GROUP` 传给命令（magpie 等网关的接口位）

## 接入

第一次进一个仓库先跑向导（体检→采集→探测→落地→下一步，会给你一张真能跑通的演示卡）：

```bash
python3 scripts/setup.py --repo <repository>
# 也可走同一入口：python3 scripts/aurora.py setup --repo <repository>
```

按角色接入（水手＝执行、船长＝主评审、大副/二副＝分歧席）：

```bash
python3 scripts/setup.py --repo <repository> --interview
# 也可全用命名参数：--sailor / --sailor-fix / --captain / --mate / --second-mate / --goal-check
```

角色**是命令不是模型名**；只有船长进 `review_commands`（有通过权），大副二副进 `panel_commands`（只在分歧闸触发时开、无通过权）。产出 `.aurora/first-sail.json` 草卡，落地时会把还缺几格（build/test/acceptance 的 TODO）当场点出来——直接 `init` 会被前置预检拒，改完再 `init --file`。

`--yes` 或非 TTY 下问不了必填题：向导会打印缺哪个命名参数，不产半张卡。填完船长请拿一个必然失败的实现试跑一次，确认它会给出非 0。一条恒返回 0 的船长命令，会让「评审」这一步只剩退出码，什么也拦不住。问话全文与失效边界见 `references/首航问话.md`。

手动接入：

```bash
python3 scripts/aurora.py --repo <repository> init --file tasks.example.json
python3 scripts/aurora.py --repo <repository> dry-run
python3 scripts/aurora.py --repo <repository> run --task <id>
python3 scripts/aurora.py --repo <repository> status --task <id>
python3 scripts/aurora.py --repo <repository> commit --task <id> --yes
```

多张互不干扰的卡可并行（只在 ready 之前并行，commit 仍逐卡人工）：

```bash
python3 scripts/aurora_parallel.py --repo <repository> --jobs 2
```

`run` 一次只走一个航次。`stuck` 的卡用 `run --resume` 续跑（复用原 worktree 与已写代码）：

```bash
python3 scripts/aurora.py --repo <repository> run --task <id> --resume
```

⛔ 不要用 `init` 去重跑——`init` 换的是卡集，会丢 `worktree` 字段，第二次 run 报 `worktree already exists`。

## 自检

```bash
python3 scripts/selftest.py    # 期望 SUMMARY 48/48
python3 scripts/aurora.py --help
```

## 已知限制

- 不内置供应商或模型适配器。
- 没有实现命令时只返回 adapter_missing，不伪装成功。
- commit 只作用于临时 worktree，不做自动 merge/push。
- `goal_check`／`feedback_command` 只认退出码与产物位置，不防「命令写成恒真」；本件靠留痕而非拦截。
- 评审席的分歧判定是「多席不一致或任一 split ⇒ split」，不是真投票；`split` 一律回到人手上（夜间等于该卡报废）。深度 1 的双路分叉（L2）尚未实现。
- `flaky_evidence` 只比同一命令的 pass/fail 翻转索引，分不清理「真不稳定」与「外部资源抖动」；误升级的代价是多跑一次评审席，不会误放行。
- 缓存（T1）未实现：账本 `source` 恒为 `live`，`cached` 是预留字段，同一命令重复跑不会省时间。
- 串行席的「盲」靠环境隔离：本件不把前席 verdict 传给后席，但卡上命令自己读文件仍可能被带偏。
- 指纹只覆盖 ≤512 KB 的未跟踪文件正文，超大文件只记文件名。
- `run --resume` 无条件复用旧 worktree，不检查半成品是否与新 `acceptance` 相符——改了验收标准再 resume，会拿旧代码验新标准。
- 并行器的 `--budget` 只是上限之和预检，不做真实 token 计量；要记账用 `aurora.py meter --log <网关用量日志>`（只回填 `cost_observed`，不参与裁决）；`resource_group` 漏标不由本件发现，且它的串行只在同一个并行器进程内成立。


## 许可

Apache License 2.0。详情见 `LICENSE.txt` 与 `NOTICE`。

