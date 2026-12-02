# 判据总表（自动生成 · ⛔ 手改即红）

> 由 `scripts/gen_index.py` 从 `judgments/` 生成。改判据只改那一个文件，再跑一次生成器；
> 自检里有一条 `--check`，索引与 judgments/ 不同步就红。⛔ 手改这张表＝两处各写一份必漂。

共 30 条：15 条闸门（真拒过的）／11 条提醒（只说不动裁决）／4 条规矩。

| 判据 | 一句话 | 类型 | 证（自检用例） |
|---|---|---|---|
| [artifact-single-source](../judgments/artifact-single-source.md) | 缓存与构建产物只认一份判据，三处共用 | 闸门 | 缓存判据单源：不再出现 TOOL_CACHE_DIRS／_CACHE_DIRS／_is_artifact 三套 |
| [command-compiles](../judgments/command-compiles.md) | 卡内命令先编译：python 代码编不过就在花钱前拒 | 闸门 | 卡内 python 代码编不过要在花钱前拒（红的是语法，不是实现） |
| [cost-ceiling](../judgments/cost-ceiling.md) | 超支的那一轮不许开工 | 闸门 | cost ceiling stops task |
| [crew-probe](../judgments/crew-probe.md) | 点名的席探不通就不发船 | 闸门 | an unavailable captain fails the probe and blocks the run |
| [frozen-after-review](../judgments/frozen-after-review.md) | 评审之后内容一变，票即作废 | 闸门 | commit refuses content changed after review |
| [intake-gate](../judgments/intake-gate.md) | 卡要收进库，先过字段与可行性两检；收不进来就当场说，⛔ 不等到花完一轮模型钱 | 闸门 | intake 拒收永远到不了 ready 的卡（缺 test_command），且不写进库 |
| [preflight](../judgments/preflight.md) | 预检拒必须同时给出可执行的下一步 | 闸门 | preflight refusal carries an actionable fix |
| [probe-by-reserved-pid](../judgments/probe-by-reserved-pid.md) | 在航探活先用占位账里的 pid，不逐卡扫全进程表 | 闸门 | 探活走占位 pid：活进程 kill -0 即真，⛔ 不扫全进程表 |
| [ready-conjunction](../judgments/ready-conjunction.md) | 任一条必需证据失败即 stuck，⛔ PASS 不许抵消 FAIL | 闸门 | failing goal_check blocks ready_to_commit |
| [report-fact-verdict-split](../judgments/report-fact-verdict-split.md) | result.md 只放事实，评审结论另写 verdict.md，且不回喂评审 | 闸门 | 报告分栏：verdict.md 独立写入，且列入引擎过程件 |
| [sandbox](../judgments/sandbox.md) | protected_paths 与 allowed_paths 之外的改动不落岸 | 闸门 | protected path blocks ready_to_commit |
| [single-writer](../judgments/single-writer.md) | 同一张卡同一刻只许一个进程跑 | 闸门 | concurrent run is refused by lock |
| [sparse-worktree-seat-scripts](../judgments/sparse-worktree-seat-scripts.md) | 稀疏 worktree 里没有的评审／自检脚本，命令里保持主仓路径，不许改写成不存在的路径 | 闸门 | B4 rebase 对 worktree 里没有的脚本保持主仓并记账（否则 exit 2 → 全席 unknown） |
| [state-gate](../judgments/state-gate.md) | 已结案的卡不许被再一次 run 重开 | 闸门 | state gate refuses re-run of a finished task |
| [test-target-worktree](../judgments/test-target-worktree.md) | build/test 命令里的主仓绝对路径，跑的时候指向被验的 worktree | 闸门 | 命令改指 worktree：主仓路径存在才重写，系统路径、相对路径、worktree 缺项都不动 |
| [auto-serial](../judgments/auto-serial.md) | 撞同一处的卡默认排成一队发，只在本进程内分组，⛔ 不写回卡、⛔ 不并卡 | 提醒 | 撞同一处的卡自动串行（派单时印出来），且⛔ 没把 resource_group 写回任何一张卡 |
| [berth-cluster](../judgments/berth-cluster.md) | 撞坞按「处」报一次，⛔ 不按两两报 C(n,2) 次 | 提醒 | 撞坞聚簇：12 张卡撞同一文件聚成 1 处（66 对压成一行），标签取那个文件 |
| [berth-warn](../judgments/berth-warn.md) | 同坞只预警，不改批次、不进裁决 | 提醒 | 同坞预警抓得住两卡声明同一处（含 src/ 与 src 两种写法） |
| [card-crew](../judgments/card-crew.md) | 一次航次的船员可以写在卡上，整席覆盖全局，⛔ 不写回 `~/.config/aurora/crew.json` | 提醒 | 卡级船员只盖写着的那一席，其余沿用全局，且探活结果⛔ 不写回全局 crew.json |
| [diagnostic-format](../judgments/diagnostic-format.md) | 诊断输出统一成「级别＋文件＋原样复现＋fix」，只报不改 | 提醒 | — |
| [panel-no-pass](../judgments/panel-no-pass.md) | 席能拦不能放 | 提醒 | panel detects split and still cannot pass the task |
| [paths-outside-repo](../judgments/paths-outside-repo.md) | 改动落在 worktree 之外，就说清哪几类证据不覆盖 | 提醒 | allowed_paths 出仓要警告「diff 与指纹不覆盖它」，且不拦（build/test 照样真验） |
| [probe-warn](../judgments/probe-warn.md) | 够不着的席算警告，⛔ 不算死 | 提醒 | landing_unverifiable passes with a warning, while a truly dead role still blocks |
| [skill-chain](../judgments/skill-chain.md) | 卡上的 `skills` 是建议位：只递位置，⛔ 不进 `ready` 合取、⛔ 不读技能正文 | 提醒 | intake 把连锁写进建议位（带 why），且卡仍是 pending、预检照旧 PASS（⛔ 不进 ready 合取） |
| [stale-display](../judgments/stale-display.md) | 提示层不许改裁决 | 提醒 | stale hint is display only (state untouched, no verdict change) |
| [view-na](../judgments/view-na.md) | 没读数就不替它判 | 提醒 | 这趟没落 ok 读数就不涂绿也不涂红（tone=na，⛔ 不替它判） |
| [baseline](../judgments/baseline.md) | 登记过的红不拦回归，未登记的红当场召回 | 规矩 | apply_baseline 把登记过的红算 KNOWN，未登记的红仍算 UNFIXED |
| [gap-column](../judgments/gap-column.md) | 没验的必须点名，且不参与放行 | 规矩 | gaps：卡上声明的缺口进 receipt 并逐条点名在 verdict.md |
| [goal-optional](../judgments/goal-optional.md) | 目标没给检验法就降级记下，⛔ 不判死 | 规矩 | goal without goal_check degrades to ignored_no_check instead of killing the card |
| [index-sync](../judgments/index-sync.md) | 判据与索引不同步即红 | 规矩 | 判据索引与 judgments/ 不同步就红，同步时 --check 通过 |
