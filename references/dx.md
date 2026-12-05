# DX 档与退出码（2026-11-24）

本页记的是「第一次用会不会撞墙」那一批改动，**是历史账，不是操作手册**。
跑卡只需要记两件：退出码表（下面第二节，天天要用）、以及 `aurora --version` 能查版本。

⛔ 本页不改任何裁决逻辑；七条全是对着实测出来的新手坑改的。

## DX 档（2026-11-24）

上一档解决「能不能跑完」，这一档解决「第一次用会不会撞墙」。七条全是对着实测出来的新手坑改的，
⛔ 不动任何裁决逻辑。

| 以前的坑 | 现在 |
|---|---|
| `tasks.example.json` 里 `implement_command`／`build_command`／`test_command` 全是 `null`，照抄第一次就被预检拒 | 换成能直接跑到 `ready_to_commit` 的演示卡，卡里注明「这是演示」 |
| `aurora.py`／`selftest.py` 裸 `import fcntl`，Windows 上连 `--help` 都跑不出来 | 新增 `scripts/filelock.py`：POSIX 走 `fcntl.flock`，Windows 走 `msvcrt.locking`，零依赖 |
| `status` 把 `task.json` 原样 dump，几十行字段 | 默认人读摘要（跑到哪／卡在哪／下一步敲什么），`--json` 才吐原始 |
| 没有 `--json`，退出码只有 0/2/3 | 全局与子命令都认 `--json`；退出码细分见下表 |
| `task not found` 就四个字 | `AuroraError` 自带 `fix`：打错 id 列出可选 id，没 init 指向 init |
| 标准改过要人记着补 `--rework` | `--resume` 自己判断，标准变了自动重来；`--rework` 降级为「强制重来」 |
| `setup.py` 20 个参数平铺，航海隐喻与真名混着 | 分三组（常用／进阶／三个角色），真名做主名、航海名做别名 |
| 每次都要敲 `python3 /长/路径/aurora.py --repo .` | `sh scripts/install-cli.sh` 装全局 `aurora`，之后 `aurora status` |
| 没有 `--version`，不知道自己装的哪版 | `aurora --version` |
| `status` 必须给 `--task`，想知道有几张卡得先 `ls` | 不给 `--task` 就列出所有卡的一行摘要 |
| resume 一律重跑实现器，评审挂了也再烧一遍模型 | 上一轮实现/build/test 都过、只卡评审时跳过实现器；worktree 被改过就不跳 |
| commit 前想看改动得自己 `cd` 进 worktree 再 `git diff` | `diff --task <id>`，`--patch` 看完整 diff |
| 日志只有「时间戳 中文」，耗时和重试得人肉算 | `loop.jsonl` 每行一条 JSON，attempt 事件带各阶段耗时；`loop.log` 格式不变 |

## 收尾直通：不占实现器航道（2026-11-29 用户令）

**用户原话**：「这种收尾工作，宿主直接做吧。并把这种收尾阻塞排队航道的情况优化进天明渡dx。」

**现场**：航次 61128VE 的实现、build、test、goal 已过，工作树指纹未变，只差评审与船长签字；
另一张卡占着唯一实现器航道，导致这张收尾卡反复 `lane_unavailable`。旧分支还会用一行航道
回执覆盖上一轮完整回执，丢掉 attempts、指纹与闸门证据。

### 修法与边界

1. **能复用旧实现才直通**：上一轮实现/build/test 已过、工作树指纹一致，或宿主交接单有效且
   本轮不执行实现器时，记 `lane_skipped`，不预约实现器航道；日志明确写「收尾直通」。
2. **只省航道，不省闸门**：单任务写锁、build/test/goal、独立评审、越界检查、指纹对账与船长
   签字全部照常。需要实现器参与时仍走原容量闸，⛔ 不把直通当成强制全发。
3. **拦截只叠加停因**：`lane_unavailable` 保留上一轮 attempts、fingerprint、build/test/review/goal；
   原 `reason` 与 `blocking_stage` 转 `previous_reason`／`previous_blocking_stage`，当前停因仍是
   `lane_unavailable`，下一轮还能识别可复用实现。
4. **宿主直接收尾**：命中直通条件时，`run --resume` 不再等别的实现器释放航道；船长仍须逐条
   核证据后签字，未签字只能 abstain，不能自动 pass。

### 判据

- 复用旧实现的续跑，`reserve_lane` 与 `probe_cached` 对水手的调用都应为 0；任一非 0 即回归。
- 航道拦截后的回执仍须通过 `can_skip_implement`，且不得改动传入的旧回执对象。
- `lane_skipped` 不是 `review_waived`；证据、独立评审与人工签字边界不变。

## 评审时点：后续产物缺席不算实现缺陷（2026-11-29）

**现场**：61128VE 的 build／test 已过，评审席却因当前轮尚无 `goal_check`、最终
`evidence/result.md`、独立评审汇总和船长签字而判 fail。这些产物按引擎顺序在评审之后
才生成，要求评审时点提前看到它们，等于让流程永远无法自洽。

### 修法与边界

1. `review_bridge` 读取 `AURORA_STAGE`；在 `acceptance_review` 与 `review` 阶段明确告知
   上述产物属于后续流程，当前缺席是正常时序，⛔ 不得仅因此判 fail。
2. 评审仍须逐条审实现、build、test 与现有证据；证据不足判 abstain，不把时序说明当豁免。
3. 后续 `goal_check`、最终报告、评审汇总与船长签字仍由引擎和宿主原闸产生；任一失败依旧
   阻断 `ready_to_commit`，评审 pass 不代替这些闸。

### 判据

- 评审提示必须含当前阶段、后续产物清单与「不得仅因此判 fail」；缺一段即回归。
- 时序说明不得删除验收条款、人类答复或证据不足 abstain 规则。
- 最终放行仍须 build／test／review／goal／越界／指纹／船长签字全部成立。

## 宿主交接先校验，再决定是否直通（2026-11-29）

**现场**：收尾直通原先只认 `implement.done.json` 是否存在；坏 JSON、缺 `why_host` 或声明了
错误指纹的交接单也能绕过实现器航道，直到后续阶段才暴露。

### 修法与边界

1. 新增唯一校验器 `validate_host_handoff()`，`can_skip_implement`、跳航道前和 host 实现分支
   三处共用：`files_changed` 接受单仓文件名字符串数组或多仓「仓名→文件名字符串数组」对象
   （空数组／空对象合法）、`gates` 必须是对象、`why_host` 必须是非空字符串。
2. 交接单声明 `worktree_fingerprint`（兼容旧名 `fingerprint`）时必须与当前工作树一致；
   不一致记 `host_handoff_invalid`，⛔ 不享受收尾直通。
3. 旧交接未声明指纹仍可继续，但明确记 `fingerprint_verified=false`，后续 build/test 重新
   钉本轮指纹；未核不等于已核。
4. 无效交接仍按正常容量与航道预检走，不能靠一份坏文件省掉实现器。

### 判据

- 坏 JSON、缺字段、错指纹三类都不得直通；仍走正常容量与航道预检，再以 `host_handoff_invalid` 停卡。
- 合法旧交接可无指纹，但日志必须保留“未核”事实。
- 校验器只能有一份；新增入口必须复用，⛔ 各写一套 schema。

## 评审证据包：覆盖自检与本轮边界（2026-11-29）

**现场**：长账、长文件和多文件改动能挤爆固定分段配额；评审席可能只看到首／中对象，
却把“没看见后面”误判成“后面不存在”。旧轮 `result.md` 与回执也容易混进本轮事实。

### 修法与边界

1. 总预算能完整容纳全部段时原文直出；只有超预算才按权重分配，所有长块统一保留头尾。
   两类宿主的提示上限（26k／200k）都含工具前缀，比对时要扣掉。
2. 发送前机械核对完整文件清单、每份正文标题、来源 ID 与首／中／末样本。任何一项覆盖
   不足就在本地 abstain，⛔ 不调用模型、不把残缺包包装成评审票。
3. 提示独立写入本轮 `run_id`、起始时间、当前阶段、评审证据指纹、当轮产物清单和历史参考；
   引用闸门数字必须绑定 `run_id` 与当轮产物。
4. `run_id` 依次取 `AURORA_RUN_ID`、本轮 loop marker、当前事件段；独立调用无本轮账时用
   `adhoc:<task>` 明示，不冒充航次身份。
5. 历史报告仍可作参考，但不得当本轮事实；评审结论自指行继续从 `result.md` 剔除。

### 判据

- 覆盖自检失败时模型调用数必须为 0，回执为 abstain 且带 missing 明细。
- 运行边界本身也是覆盖对象；被预算截掉同样必须本地 abstain。
- 首／中／末可见不等于全文完整；长块仍须带截断标记与头尾。
- 总预算足够时不得提前裁文；只有确实超预算才允许截断。
- 本轮边界不能放宽验收、后续闸或人工签字。

### 外部印证：厂商侧也是同向的硬截断（2026-12-01 补）

「写长≠写全」不只在本仓成立——**厂商侧同向实践**：主流 harness 对规则文件／常驻上下文
设了**硬截断**（宣称级：约 24KB 量级、常驻预算约 20000 token 量级；具体数值随版本漂，
以本机当前 harness 实测为准，⛔ 别把这两个数当本机读数引用）。

**这条印证的是什么**：不是「我们也该截断」，而是——

1. **超出预算的内容会被静默丢掉，而不是被压缩**。所以「我写进去了」≠「它读到了」。
2. **越靠后的内容越容易先丢**。所以关键判据要前置，别埋在长文末尾。
3. **所以体量闸的意义是「保证被读到」，不是「限制字数」**。写长反而降低命中率。

**判据**：一份文档超过预算时，先问「哪几条是必须被读到的」，把它们前置或下沉成一层引用；
⛔ 别用「反正写全了」安慰自己——写全而读不到，等于没写。

## 闸红 ≠ 活错：琐碎失败不该显示成「搁浅」（2026-11-27）

**用户令原话**：「跑完但因为琐碎事项而显示搁浅，这些都应该是 agent 在后端尽力达成 DX 体验的细节。」

**现场（航次 61127LC / `github-mirror-skills-refit-p1`）**：五个项目的新模块、测试、CHANGELOG
全都落了，四个项目测试全绿；只有 vudgio 的 **4 条自洽闸**红：

| 失败 | 实际是什么 |
| :--- | :--- |
| `test_every_test_runs_in_ci` | 新测试件没进 CI 配置 |
| `test_readme_lists_all` | 没进 README 清单（**中英两版都要**，第一轮只改了中文版） |
| `test_subprocess_text_calls_declare_utf8` | 6 处 `text=True` 缺 `encoding='utf-8'` |
| `test_every_taught_script_is_authorized` | 正文教跑但 SKILL.md 没授权 |

**这四条不是功能缺陷，是「新件没走完登记手续」。** 机器完全能自己判、自己修，
却因为 `STUCK_META` 把 `tests_fail` 一律映射成 `rework`（人接手），整张卡停在 `stuck`。
用户看到「搁浅」，以为活没干完——**实际活早干完了**。

### 修法：分诊器 `scripts/trivial_failure.py`

闸红后先分诊，再决定停不停。三类：

| kind | 判据 | 机器能修 |
| :--- | :--- | :--- |
| `registration` | 闸输出含「CI 没跑的测试件／漏列／正文教跑但未授权」 | ✅ 补清单 |
| `encoding` | 含「子进程按本地编码解码」 | ✅ 加 `encoding='utf-8'` |
| `real` | **认不出的一律落这里** | ❌ 交人 |

**⛔ 认不出就落 `real`**——宁可让人看一眼，也不要把真失败当琐碎事自动放过。
负例实测：断言不符、超时 `test=-15`、功能错，三条全判 `real`，不误伤。

分诊结果落 `receipt.json` 的 `trivial_failure` 字段，`blocking_stage` 记 `tests_fail_trivial`
（与 `tests_fail` 分开，让「搁浅」这个词不再误导人以为活没干完）。

### 判据

1. **闸红 ≠ 活错。** 见到 `tests_fail` 先问：红的是「活干错了」还是「手续没走完」？
2. 登记类失败有个共同形状：**新件没进某个清单**（CI／README／授权／索引）。
   这类失败的修法永远是「补一行」，⛔ 不该让人接手。
3. **中英双份清单必须同改**——第一轮只改中文 README，英文版照样红。这是最容易漏的一处。
4. 分诊器认不出时**必须落 real**。⛔ 拿「看起来像琐碎」当判据——那是猜。

## 主动播报、待签字简报与独立发船（2026-11-30）

**现场**：外层工具到 7200 秒上限后杀掉前台进程组，航次停在 `reviewing`；旧监听只等 PID 消失，发现得太晚。宿主待签字时也只看到一句「等签字」，仍要重新询问完成了什么。

### 用法

```bash
aurora run --task <id> --resume --detach --no-view
aurora watch --task <id> --follow
```

- `--detach` 的新 session、DEVNULL、日志重定向只负责脱离调用方寿命；启动返回前必须看到 `task.json` 本轮新写入，PID／watcher／命令／日志／起始 mtime 写入 `evidence/launch.json`。登记锁＋真实 PID／run 锁双重查重；已有活引擎或 watcher 时退出 `7`，即使卡已是终态也不覆盖原 PID。JSON 真源采用同目录临时文件、fsync 后原子替换。
- `watch --follow` 输出状态变化和通知账；只把新写入的终态当本轮靠岸，旧终态不因续跑提前结束。引擎提前死亡退出 `1`，缺／半写 `task.json` 不 crash。默认 1800 秒无 `task.json`／`loop.log`／`events.jsonl` 心跳报 `stage_stalled`；`AURORA_STALL_NOTIFY_SECONDS` 可调，最低 60 秒。停滞只报警，不擅自判死。
- 宿主首见待签字，立即写 `evidence/waiting.md` 并强提醒：本轮 build/test/goal、改动文件、已收票、未判语义、已知缺口、签字／续跑／提交命令。简报只读本轮机器事实草案，缺证据写 UNKNOWN；按 run/episode/证据指纹去重，输出走 stderr，不污染 `--json` stdout。

### 断点恢复边界

外层中断后若尚无 `receipt.json`，`--resume` 从 `evidence/ledger.jsonl` 找最后一次成功的实现或修复，并要求其后有命令一致的成功 build、test，build 在前；两条测试记录都必须声明无漂移，且测试前后指纹都等于当前工作树。满足才写 `evidence/resume_plan.json` 并免重跑实现器；否则照常重跑。恢复计划保留 task／episode／逻辑 run／started_at，生成新 launch／attempt，`must_rerun` 固定为 build／test／goal／review／host_signature。普通同 episode 的 `--resume` 也保留逻辑 run／started_at，只刷新 launch／attempt。恢复不是通过：所有闸门与人工签字全部重走，⛔ 不伪造成功 receipt。

### 判据

1. 启动器死后，engine 仍 `PPID=1`、`PGID=PID`（Linux 同时可核 `SID=PID`；macOS 的 `ps sess` 对 `setsid` 进程实测为 0，不能拿它当唯一判据），重复发船不换 PID；放闸后必须真实靠岸。
2. 状态推进只入通知账；只有阻塞、终态、待签字、停滞、中断走系统／hook 强提醒。
3. 宿主待签字简报必须在后续评审执行前落盘；stdout JSON 仍可解析。
4. 测试成功但指纹漂移、命令变更、工作树被改，任一发生都不得复用实现。
5. 监听与恢复都不得自动签字、提交、修复或改变裁决。
6. 启动器进程组被杀后，engine 与 watcher 都必须 `PPID=1`，且 `PGID=PID`（Linux 同时可核 `SID=PID`；macOS 的 `ps sess` 对 `setsid` 进程实测为 0，不能拿它当唯一判据）；终态仍有 watcher 时重复发船也必须拒。
7. 旧终态＋无新写入不得报成功；应报引擎中断。watcher 只接受当前 `launch_id` 的新终态，旧终态即使 mtime 更新也不属于本轮。JSON 读写不得让观察者看到半写对象。

## 退出码

| 码 | 含义 |
|---|---|
| `0` | 成功（`ready_to_commit`／`committed`／查询类命令正常返回） |
| `2` | 通用失败（未细分的错误） |
| `3` | 需人工签字（`commit` 缺 `--yes` 或非交互终端） |
| `4` | 预检拒（卡本身不成立，还没花钱） |
| `5` | 重试用尽（测试红／评审红／目标未达成） |
| `6` | 越界（改动越过 `allowed_paths`／`protected_paths`） |
| `7` | 并发冲突（同一张卡已有 run 在跑） |
| `8` | 状态门拒（当前状态不允许这个动作） |
| `9` | 验收标准变更（`--resume` 时标准被改过） |
| `10` | 清理遇脏 worktree（原样保留，未删除） |
| `11` | 交付未完成（commit 已成功，但 land 被阻断／跳过；分支已保留） |

**交付投影**：`commit` 与 `land` 分开记账。`commit=success + land=landed/already` 才是 `delivery=complete`；commit 成功但 land `blocked/skipped` 时 `delivery=partial` 并返回 `11`，不能把“已提交未接入”报成整体成功，也不能把 land 失败连坐成 commit 失败。多仓提交与多提交 cherry-pick 每成功一步先落 checkpoint，后续失败不丢前序结果。

⛔ 没动的：worktree 约束、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端，默认提交后本地接入正本；无 push／远端 merge／部署入口，指纹对账不动。实现器非零退出仍判红。

## 谁开的 GUI 谁关（2026-11-28 用户令）

**用户原话**：「我发现你会调用打开很多次天明渡航海日志 gui 来查看和检测，但是从不关闭，
请你写入机制，要求调用的 agent 在自行打开检阅完 gui 后，需要自己关闭。」

**现场**：`reap_stale_views` 只清「仓已不在」或「仓在临时目录」的——它明确写着
「仓仍存在、且不在临时目录的，一律不碰」。于是 agent 打开的真实仓页面（如技能库根）
**永远不清**，一整天下来 8870–8889 全被占满，下一个 `run` 找不到口。

**规矩**：agent 自己开的查看器，检阅完必须自己关。

```bash
python3 scripts/aurora_view.py --stop --repo <仓库根>   # 关本仓的
python3 scripts/aurora_view.py --stop --port 8870       # 只关这一个口
python3 scripts/aurora_view.py --stop --all             # 关本机所有
```

**判据**
1. **⛔ 不自动关**：自动关会打死用户正在看的页面。但必须有一条能关的路——`--stop` 就是。
2. **谁开的谁关**：agent 用 `--repo` 开，就用 `--repo` 关；⛔ 开完不管。
3. 关之前先想：**用户是不是正在看这一页**？是 ⇒ 留着，并在回复里说「GUI 还开着，地址是 X」。
4. `--stop` 不误杀：`_view_pids` 只认「解释器直接跑 aurora_view.py」，
   ⛔ 不认命令行里提到它的 grep／shell；`stop_views` 还排除自身与祖先进程链
   （实测踩过两次：`--stop --all` 把自己的 shell 一起 SIGTERM 了）。

**为什么不做成自动回收**：`run` 结束时自动关，会把「用户开着页面看进度」这件事一起关掉。
DX 的边界在这里——**能自动的是「清理残留」，不能自动的是「关掉别人正在用的东西」**。

## GUI 地址稳定与「第二次启动不新开」（2026-11-28，借 DeskFleet 判据）

**起因**：用户令「优化天明渡 gui dx：你看看 deskfleet 是怎么拉起 gui 的？体验好吗」。

### DeskFleet 怎么做的（读了源码）

它**不是「起一个 web 服务」，是「一个常驻的桌面 App」**：

```js
// apps/desktop/src/main/client.ts:255
if (app.requestSingleInstanceLock()) { start() } else { app.quit() }
// client.ts:89
app.on("second-instance", reopen)      // 第二次启动 → 聚焦已有窗口
```

```js
// apps/desktop/src/main/lifecycle.ts
application.on("window-all-closed", () => {})   // 关窗不退出
application.on("before-quit", (event) => {      // Cmd+Q 也拦下
  if (quitting || installingUpdate) return
  event.preventDefault()
  hideWindows()
})
```

| 机制 | 效果 |
| :--- | :--- |
| `requestSingleInstanceLock()` | 全局只一个实例，第二次启动直接退出 |
| `second-instance` → `reopen` | 第二次启动**聚焦已有窗口**，不新开 |
| `window-all-closed` 空监听 + `before-quit` 拦截 | 关窗/Cmd+Q 只隐藏，进程常驻托盘 |
| `createTray({show, quit})` | 托盘菜单「显示 / 退出」，用户随时找回来 |

**体验好在哪**：地址永远不变（根本不需要地址——是 App），关掉不丢状态，托盘一点就回来。

### 天明渡不能照抄，但能借三条判据

| | DeskFleet | 天明渡 |
| :--- | :--- | :--- |
| 形态 | Electron 桌面 App | **零安装的本地 HTTP 页** |
| 硬边界 | 无 | `SKILL.md` 明写「**零安装、可无头**」 |

做成 Electron App 就破了「零安装、可无头」——服务器上跑不了，`--no-view` 也没意义。所以借判据，不借形态：

**① 第二次启动不该开新窗口，该聚焦已有的**（对应 `second-instance → reopen`）

旧版 `webbrowser.open` 无条件执行，跑十张卡弹十个标签页。现在只有**新起进程**才弹；复用已有实例只印地址，并明说「复用已有页面，未新开标签页」。

**② 地址必须稳定**（对应「托盘找回来」）

DeskFleet 靠托盘图标找回来，天明渡只能靠地址不变。三条：
- **端口优先固定 8870**：旧版从 8870 起找第一个空位，于是「被自己的残留占」也漂到 8871、8872……现在 8870 空就用 8870；被占先清残留再试；还被占（真别的程序）才往后找，并**明说「地址会变」**。
- **印 `.local` 名字**：`MacBook-Pro.local:8870` 换网不变。⚠️ 与 `_lan_ip` 的注释不冲突——那里拒绝的是「拿 `.local` 当**唯一**对外地址」（同事的机器解析不了 mDNS），这里只是**多印一个**。
- **同时印 IP**：同事机器解析不了 mDNS 时用那只。

**③ 记住上次看的卡**（对应「关掉不丢状态」）

`localStorage['aurora.lastTask']`，打开时优先跳回去。⛔ 只写 localStorage，不写 URL——URL 是「这一页看哪张」的即时状态，不该被历史污染。

### 顺手修的真 bug

`_keeper_body` 的 `result` 分支写 `state = msg.split()[-1] if msg else "靠岸"`，而 `msg` **从未定义** ⇒ `NameError`，整只 GUI 的 `/api/log` 500。正确的字段是 `state`（`aurora.py:5741` 写 result 事件时带的就是它）。这个 bug 在 HEAD 里就有，不是本轮引入。

---

## GUI 只读航海日志（2026-11-26，2026-12-01 从 SKILL.md 移入）

`run` 与 `aurora_parallel.py` 每次发船都输出 **本机／局域网／固定名（若可得）** 三组可点击地址，每条 URL 独立成行、不夹说明。人类可读模式写 `stdout`；`run --json` 写 `stderr`，避免破坏机器回执。默认绑 `0.0.0.0:8870`，局域网地址取本机对外 IPv4；同网设备可尝试打开，实际可达仍取决于防火墙与网络，⛔ 不拿“印出 IP”冒充“已连通”。同仓库已有实例就复用（并行只开一页），复用时不重复弹标签页。

```bash
python3 scripts/aurora.py --repo <仓库根> view --task <id>          # 常驻启动；启动器退出后页面继续存活
python3 scripts/aurora.py --repo <仓库根> view --host 127.0.0.1    # 退回只本机可见
AURORA_VIEW_HOST=127.0.0.1 python3 scripts/aurora.py run --task <id>  # 随 run 起，也只本机
python3 scripts/aurora.py --repo <仓库根> view --stop              # 检阅完显式关闭
```

**常驻边界（2026-11-29）**：GUI 是服务，不是一次前台命令。⛔ 不许把 `aurora_view.py` 直接塞进 agent／CI 的后台任务——工具后台任务有寿命上限，到期会连服务一起收走；统一用 `aurora.py view`，它通过 `start_new_session + DEVNULL + 日志重定向` 脱离启动器，并在返回前用 `/api/health` 复核。原始 `aurora_view.py` 只保留给前台调试。

端口段 8765–8784 在 1.30.7 挪到 **8870–8889**：前一段与别的 skill 的自检预览页撞车，实测把一只真 GUI 和四只残留夹在一起时，来雪亭的自检会整轮 FAIL（同代码清完端口再跑全绿）。同仓已有实例就复用，并行只开一页。**谁开的谁关**（2026-11-28 用户令）：agent 自己开的查看器，检阅完必须自己关——`aurora.py --repo <仓> view --stop`／`aurora_view.py --stop --repo <仓>`／`--stop --port N`／`--stop --all`；⛔ 不自动关（会打死用户正在看的页面），判据见 [dx.md](references/dx.md#谁开的-gui-谁关2026-11-28-用户令)。

⛔ **这只页面没有任何鉴权**：同一网段的人都能看你仓库里的任务卡、证据与账本。只在可信网络里开；在咖啡厅／客户现场先 `--host 127.0.0.1`。要这次不启动：`--no-view` 或 `AURORA_VIEW=0`。

页面读取 `tasks.json`／`task.json`／`receipt.json`／`ledger.jsonl`／`loop.jsonl`（旧卡回落 `loop.log`），语气块复用 `status` 输出。⛔ 不写 `.aurora`、不参与裁决、不 commit／push；GUI 启动失败只警告，不阻断 `run`。累计耗时取 `ledger.jsonl` 的全部外部命令执行时间，不含排队与人工等待；证据 JSON 损坏会显式报读取异常，不画成「尚无证据」。

**同源真值与快照边界（2026-11-29）**：`/api/state` 的 `snapshot` 明写来源文件、内存缓存与 2 秒 TTL；快照按仓上限 8 份，超出淘汰最旧项，⛔ 不随查看过的仓数增长。成本分两条读：`cost_measured` 是调用方自报，`cost_observed` 是网关日志回填的观测值；两者并列、不相加、不互相冒充，未知仍不画成 0。恢复简报另记 `event_read_status` 与 `bad_event_lines`，坏事件行显式降级，⛔ 不静默当成无事件。回执的停因字段只在 `task_id/run_id/episode` 与当前卡完全匹配时显示；过期回执保留历史状态，⛔ 借旧停因误导当前处置。

**三件读数件（1.30.5）**：航迹（一趟一个点，0 趟也占位，⛔ 空白不等于一次过）、探活句（没探过／探过没过分开写，⛔ 不拿灰点糊过去）、告警条（撞坞／成本闸／船员探活并排站在横幅下，扫不了也出声；撞坞 2026-12-05 起默认静默，只报 ≥10 张一处）。**告警疲劳判据（2026-12-05 用户令）**：常驻告警＝告警功能失效——每次都亮的那条，会让人把整栏当背景，真出事时一样看不见。所以默认态必须是不出声，出声必须同时满足「罕见」与「指向一个可执行动作」；做不到就别上告警栏（同族判据已反哺禅院塔 §2.463：先算分母，再谈阈值——扫描集合里混进已不会出事的对象，降噪只是把错数缩小）。判据都在 Python 纯函数里（`attempt_dots`／`probe_line`／`collect_notices`），页面只上色；⛔ 三件都只是读数，没有一处能改批次或替人做决定。

**显示层分层（1.30.12）**：舞台不钉 1:1（宽屏两条黑边、窄屏缩成一小块，都是机械缩放），改填满视口；<960 时背景与水面 `position:fixed` 钉在视口，内容单列在上面滚，位图恒按视口裁切，动效按视口封顶（<960 只画一帧、960–1279 降 30fps，⛔ 写 localStorage）。航次切换从航卡里的 `#tasks` 升为整栏通宽 `role=tablist` 标签条（←/→/Home/End、溢出横滚＋右缘渐隐，⛔ 不做「更多 ▾」下拉）。**底图内化（1.30.13）**：水面底图读仓内 `assets/floor.jpg`，⛔ 指云盘路径（占位文件读不动会整片背景消失）；素材缺了 `#still` 铺兜底色、shader 现画池底照常跑，⛔ 只在 `onload` 里启帧。**浮龟评审整改（1.30.14）**：窄屏标签触控 44px／字 12.5px，桌面 12px，错误条避 `env(safe-area-inset-bottom)`，首帧先立加载态再喊空仓。
