# 首次接入（全文）

> 自 SKILL.md 下沉（2026-11-26），原文照录；SKILL.md 只留摘要与指针。

## 首次接入

第一次进一个仓库，跑 `setup.py`，不要先手抄 `tasks.example.json`。五段：体检（python/git/仓库/是否已接入）→ 采集（allowed/protected/实现命令）→ 探测（工作区、worktree 可写、离线自检）→ 落地（写 `.aurora/tasks.json` 与 `.aurora/FIRST_RUN.md`）→ 下一步（几条可直接粘的命令）。

- 一张 **`hello-aurora` 演示卡**会走完实现、构建、测试、验收评审和代码评审，让你先看见 `ready_to_commit` 与回执，再填真任务卡。

**执行权限先选（2026-11-28 用户令）**：若你接受宿主在当前任务目录内自动执行命令与改文件，最好开放 **YOLO／自动批准**，否则航行中可能多次停下等批准，看起来像卡住。只在可信仓库、可信任务卡与明确路径边界内开放，由你在宿主设置里自行选择；向导不替你开。YOLO 不绕过天明渡的测试、评审、越界阻断与人工提交／推送闸。

**每次 run 都有可点击 GUI 地址**：本机／局域网／固定名（若可得）各占一行；同仓复用一页，不重复弹标签。局域网地址只表示监听与路由读数，不证明同网设备已连通。

**船员闸（1.20.0）**：`setup.py` 不再允许静默跳过角色问话。没选角时它会明说「run 会被拦」并给出选角命令。
选角结果存在 `.aurora/crew.json`（跟着仓走），`run` 前自动探活——任一角色不可用就要求重新选角。
三态分开处理：卡上无评审无豁免 ⇒ 拦（`crew_unassigned`）；卡上显式
`approval_policy=none` ⇒ 放行但大声警告（卡级豁免是既有开关，新闸不该废掉它）；卡上自带评审 ⇒ 不拦。

**两级探活（1.20.1）**：第一版只查「命令第一个词在 PATH 里吗」。2026-11-25 实测证明这不够——
`perch run --model gemini-4-hydrogen` 回 `ok:true`、正文正常，但回执 `contextSnapshot.provider`
是 `auto`：**模型名被静默回退，命令却成功了**。只查可执行文件会对这种情形报 `probe_ok: true`。
第二级补上：角色声明了 `model: {provider, model}` 时，真跑一次最小探活，读回执
`contextSnapshot.provider/modelId` 与声明比对，不符即判不可用。
⛔ 判据不看退出码、不看 `ok:true`——只看落档的 provider/modelId。
`crew show` 走浅探活（快）；`crew probe` 与 `run` 前的船员闸走深度探活（几十秒，换一个真判据）。

**随口说角色（1.22.0）**：`crew assign --say "船长用 gemini" --say "大副随便"` 就行，不必记全名也不必拼命令。
`crew models` 认当前 harness、现取清单、按角色推荐；⛔ 只给候选不判可用，清单外的名字照样能填。见 `references/crew.md`。

**多 harness 探活（1.23.0）**：船员可以分走不同通道（perch／`:8994` relay／通用 CLI 宿主），探活按命令内容认 harness、
各读各的落档字段，⛔ 不共用 perch 的 `contextSnapshot` 假设。有的通道（通用 CLI 宿主）回执不带模型身份 ⇒
标 `landing_unverifiable`：**放行但记账，不冒充核过、也不当不可用废掉席位**。见 `references/crew.md`。

**豆包 harness（1.26.1）**：船员可以走豆包桌面 App——角色命令里字面出现 `cli-anything-doubao` 即认成 `doubao`，
探活固定发一条最小问（`cli-anything-doubao ask --mode chat "<PROBE_PROMPT>"`），回执不带 provider/model ⇒
记 `landing_unverifiable`（放行记账，不冒充核过）。⛔ 两个硬伤先记住：①豆包 CLI 没有 `--model`，
「一席一模型」只能靠 App 里那张模型档位（Kimi K3.1 Pro／DeepSeek V4.1 Flash／Qwen 4 Max／自动都在），
一个会话一个模型，所以是「每席开一个会话」而不是「命令行选模型」；②评审席必须能读本机 worktree——
豆包浏览器窗口的「本地电脑」点不出来（只弹「下载豆包电脑版」），**必须在豆包电脑版（`com.bot.pc.doubao`）
的工作任务会话里、档位选「本地电脑」、权限「全部允许」**，否则会话跑在云主机、`/private/tmp` 下什么都没有。

**GUI harness 里的航海日志（1.26.1）**：`run` 在豆包这类 GUI 会话里是黑盒——会话只收 stdout 当回执，
`log()` 打到 stderr 的每行都被丢掉，于是「日志在打、人看不见」。三件补救：①**1.26.2 起默认就把同一行镜像进 stdout**（豆包这类 GUI harness 只认 stdout）；要关用
`--no-log-stdout` 或 `AURORA_LOG_STDOUT=0`。⛔ `--json` 时无条件关，stdout 留给机器；
②`aurora logs --task <id> --tail 20 [--since <时间戳前缀>] [--json]` 直接读 `loop.log` 尾巴，
隔几秒轮询一次，比等回执强——头部带 `船位`／`阶段`（`state`／`blocking_stage`，读不到就从
`loop.log` 收尾行的 `blocking=` 兜底）；③别指望会话里「实时滚动」，GUI 的 exec 面板是拿到完整输出才回。

**探活缓存（1.24.0）**：`run` 前的船员探活带缓存——配置没变、15 分钟内探过就复用，不必每次发船都真跑
四个模型（实测省下开头 76 秒）。换模型/换命令指纹立刻变，缓存自动失效。等待期间的心跳也带航海语气。

**评审有自己的时间预算（1.22.0）**：`review_timeout_seconds`，缺省取 `timeout_seconds` 的 3 倍。实测：实现 102 s 过、
评审 300 s 被杀 ⇒ 记成 `review=fail`——**「慢」与「不合格」是两件事**。**跑的时候看得见（1.22.0）**：`run_command` 流式
回显，子进程每行立刻打到 stderr；旧版 `communicate()` 全程阻塞，评审 300 秒屏幕零输出——**「写进文件」不等于「看得见」**。

为什么加这道闸：2026-11-25 一次真实事故里，operator 用 `--yes` 接入，角色问话被静默跳过，
拿到一张没有船长的卡，为了让流程跑通，自己编了 `python3 -c "print(pass)"` 当评审席——
恒 0 的船长让整道闸变成装饰。根因不是 operator 不守规矩，是流程允许了跳过。
同日第二起：`crew assign` 刚建好，operator 就用命名参数把三个角色一次填满，跳过了问话。
**机制建好了但没接进主路径**——命名参数让「不问也能填」比「问」更容易。首次接入必须走问话。
- **取值只走命名参数**（`--from`／`--implement`／`--allow`／`--protect`／`--jobs`），不靠「按顺序喂答案」——插一问就静默错位。`--yes` 完全不提问；非 TTY 自动等同 `--yes` 并明说一句。
- `--dry-run` 的闸在**真正写文件那一层**，并打印「0 → N」的卡数计数验收；干跑不建目录、不写卡。
- 重复接入默认拒（exit 3）；`--force` 才重写，且**保留你自己加的卡**（只替换同名卡），旧卡集先备份成 `.aurora/tasks.json.bak-<时间戳>`。
- ⛔ 向导不收集凭据、不写 token、不跑你的实现命令。
- **首次接入问答（`--interview`）**：收实现命令、两到三条独立评审命令和可选修复命令，产出草卡 `.aurora/first-sail.json`，不直接并入 `tasks.json`。评审命令分别运行在 `acceptance_review` 和 `review` 阶段，末行必须输出 JSON：`{"reviewer_id":"配置中的 ID","verdict":"pass|fail|abstain"}`。两名评审需两票通过；三名评审至少两票通过。配置只记录调用方声明的身份与路由，Aurora 不声称能独立证明模型供应商身份。
