# 热点账（aurora-perf-p1 · 2026-12-01）

每条给五件：**症状／path:line／坏值在哪出生／复现命令／影响面**。
读数出处见 [perf-baseline.md](perf-baseline.md)。评估分档在 §末，Phase 2 落定。

---

## H1 · `store_size()` 每次 `status` 全树 `rglob`，且一次 `status` 扫两趟

- **path:line**：`scripts/aurora.py:1415-1427`（函数本体）
- **坏值出生点**：`scripts/aurora.py:1421` 的 `for path in root.rglob("*")`。
  `rglob("*")` 会把 `.aurora` 下**每一个**文件与目录都枚举出来，再对每个条目
  `path.is_file()`（`aurora.py:1423`，内部一次 `stat`）+ `path.stat().st_size`（`aurora.py:1424`，又一次 `stat`）。
  即**每个条目两次 `stat`**。
- **放大点**：一次 `status` 里被调 **2 次**——
  - `scripts/aurora.py:3179`：`print(f"占用  .aurora {human_size(store_size(repo))}…")`
  - `scripts/aurora.py:3044`（`store_threshold_hint` 内）：`size = store_size(repo)` 判 2 GB 阈值
- **症状**：`status` 中位 820.1 ms，其中 `store_size` 占 90%（0.769 s / 0.854 s 热态）；
  `posix.stat` 单函数 53 080 次、自耗时 0.208 s，是**全 profile 自耗第一**。
- **复现命令**：
  ```
  python3 -X importtime skills/天明渡Aurora/scripts/aurora.py --repo /Users/nath/dia-skills status
  ```
  进程内归因（import 在 profile 之外，避开 runpy 陷阱）：
  ```
  # 见 perf-baseline.md §3.1 的 prof2.py 写法
  ```
- **影响面**：`status`（2 次）、`status --json`（1 次）、`status --quiet`（0 次，走 `quiet_first_screen` 提前 return）。
  每次调用扫 12 194 个文件 ≈ 26 000 次 `stat`。
- **该改成惰性／缓存／降频？**
  → **同一进程内去重（记忆化到本次调用）**，不跨进程缓存。
  理由：这个读数是「盘别被它写满」的提示，**不需要秒级精度**；但引入跨进程缓存就多一个真值源
  （forbidden 第 8 条）。同一次 `status` 里算两遍是纯浪费——第二遍结果必然等于第一遍。
  **可一键失效**：进程结束即失效，无持久状态。

## H2 · `task.json` 每次 `status` 被读两遍（`task_label` → `voyage_code` 重读一遍）

> **2026-12-01 更正**：本条初稿写的是「`voyage_history` 被算两次」，**实测不成立**。
> 直接计时 `voyage_history` × 40 张卡 = 95.0 ms（第二遍 80.4 ms），且它根本没进
> `status` 的 profile 前 60。原判断是把「`--json` 与「人读」两条互斥分支误当成叠加。
> 下面这条是**实测出来的真重复**，替换原结论。

- **path:line**：`scripts/aurora.py:1800`（`task_label`）→ `scripts/aurora.py:1750`（`voyage_code`）
  → `scripts/aurora.py:123`（`read_json`）。
- **坏值出生点**：`scripts/aurora.py:1802` 的 `code = voyage_code(directory)`——`task_label` 自己
  又去读一遍 `task.json`，而调用方 `status` 循环里 `record` **已经就是那份 `task.json`**。
- **实测**：给 `read_json` 挂钩子跑一次 `status` → `read_json` 共 **80 次**，去重后 **40 个路径**，
  **40 个路径各被读 2 次**，全是 `.aurora/tasks/*/task.json`。本机 40 张卡，即 40 次白读。
- **复现命令**：
  ```bash
  python3 - <<'EOF'
  import importlib.util,sys,io,contextlib
  from collections import Counter
  A="skills/天明渡Aurora/scripts/aurora.py"
  sys.argv=[A,"--repo","/Users/nath/dia-skills","status"]
  spec=importlib.util.spec_from_file_location("am",A); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
  paths=[]; orig=m.read_json
  m.read_json=lambda p:(paths.append(str(p)),orig(p))[1]
  with contextlib.redirect_stdout(io.StringIO()):
      try: m.main()
      except SystemExit: pass
  c=Counter(paths); print("total",len(paths),"distinct",len(c),"dup",sum(1 for v in c.values() if v>1))
  EOF
  ```
- **影响面**：`status`（人读分支，`voice != plain` 时逐卡走 `task_label`）。`--plain` 不走。
- **该改成惰性／缓存／降频？** → **不缓存，改传参**。调用方手上已有 `record["voyage_code"]`，
  直接传给 `task_label`；`code=None` 时仍走老路自己去读，所以其他 4 个调用点行为一字不变。
  ⛔ 不引入跨进程缓存，⛔ 不改 `voyage_code` 的判定逻辑。

## H3 · 冷启动无条件拉起 7 个同目录模块

- **path:line**：`scripts/aurora.py:28-34`
  ```python
  sys.path.insert(0, str(Path(__file__).resolve().parent))
  import crew
  import improvement
  import review_policy
  import runtime_policy
  import skillchain
  import filelock
  import executor as executor_layer
  ```
- **坏值出生点**：模块顶层 import，**没有任何延迟**。`--version`／`status`／`preflight`
  这些不碰 crew／improvement 的命令也要付全部 import 账。
- **症状**：`--version` 中位 337.4 ms，业务逻辑≈0。
  `review_policy` 一个模块 cumulative 58.6 ms（其中 `typing` 33.5 ms），
  `runtime_policy` 12.3 ms，`improvement` 8.3 ms，`executor` 6.8 ms。
- **复现命令**：
  ```
  python3 -X importtime skills/天明渡Aurora/scripts/aurora.py --repo /Users/nath/dia-skills --version 2>&1 \
    | sort -t'|' -k2 -rn | head -25
  ```
- **影响面**：**每一条**主路径（每条命令都冷启动一次）。这是唯一「对所有命令都收税」的热点。
- **该改成惰性／缓存／降频？** → **惰性 import**（用到才 import）。
  ⚠️ 风险最高的一条：这些模块在 `main()` 里被大量直接引用（`crew.xxx`／`review_policy.xxx`），
  改成惰性要逐处确认引用点，**容易漏**。评估见 §评估。

## H4 · `preflight` 的 72% 花在 `aurora_capacity.py`

- **path:line**：`scripts/aurora_capacity.py:862`（`plan`）、`:770`（`checkout_mb`）、`:706`（`allocated_bytes`）
- **坏值出生点**：`scripts/aurora_capacity.py:706` 的 `Path(path).stat()`——15 741 次；
  配合 `:719` 的 `footprint_mb`（15 次）与 `os.walk`（2 354 次）逐文件量坞位。
- **症状**：`preflight` 中位 847.8 ms，`aurora_capacity.plan` cumulative 0.873 s。
- **复现命令**：`python3 /tmp/prof2.py preflight`（写法见 perf-baseline.md §3.3）
- **影响面**：`preflight` 主路径。
- **该改成惰性／缓存／降频？** → **不许修**。本卡 forbidden 第 2 条明令：
  「不重写并行容量与批次机制（1.30.16 已落地）——本卡只许读 `aurora_capacity.py` 与
  `references/parallel.md`，不许改其行为」。量坞位是容量判定的**真值来源**，动它就是动行为契约。

## H5 · GUI：`renderState` 每轮把标签条整个拆了重建

- **path:line**：`scripts/aurora_view.py:3183`（`tk.innerHTML=''`）、`3184-3226`（`mk()` 逐卡建按钮）
- **坏值出生点**：`scripts/aurora_view.py:3183` 的 `tk.innerHTML=''`。
  `poll()` 每 1.8 s（活动）／每 9 s（静默）调一次 `renderState`，每次都：
  1. `tk.innerHTML=''` 拆掉全部 N 个 `<button role=tab>`（N = 卡数，本机 40）
  2. `shown.forEach(mk)` 重新 `createElement` + `appendChild` N 次
  3. `:3220` 手动算 `tk.scrollLeft`（**同步布局读**：`act.offsetLeft`／`tk.clientWidth`／`act.offsetWidth`）
  4. `:3222` `hadFocus&&act.focus()` 还焦点
- **症状**：标签条重建量**随会话数线性上升**（40 卡 = 每轮 40 次 `createElement` + 40 次 `appendChild`
  + 1 次全条 `innerHTML` 清空 + 3 次同步布局读）。数据没变也照拆照建。
- **复现方法**：读 `renderState` 的标签条分支；结构读数 = 每轮 `createElement` 次数 = `S.tasks.length`。
- **影响面**：GUI 主视图，每轮轮询一次。**这是 GUI 面最大的重复工作量。**
- **该改成惰性／缓存／降频？** → **增量更新**：按 `id` 复用已有按钮，只改变化的部分
  （`aria-selected`／`data-st`／`title`／文本），只有「卡集合变了」才增删节点。
  ⛔ 不改刷新时效（仍是每 1.8 s 一轮），⛔ 不改信息内容。

## H6 · GUI：`renderState` 里 `$('stats')`／`$('votes')`／`$('evid')` 每轮全量 `innerHTML`

- **path:line**：`scripts/aurora_view.py:3218`（`$('stats').innerHTML=...`）、
  `:3227`（`$('votes').innerHTML=...`）、`:3228`（`$('evid').innerHTML=...`）
- **坏值出生点**：三处 `innerHTML=` 赋值，每轮无条件重写，即使内容一字未变。
  每次赋值都触发一次解析 + 一次子树重建 + 一次布局。
- **症状**：每轮 3 次无条件 DOM 子树重建。绝对量比 H5 小（3 次 vs 40 次），
  但**它们与 H5 在同一轮里叠加**，且 `evid` 的 chip 数随 `read_errors` 增长。
- **复现方法**：读 `renderState` 尾部三行。
- **影响面**：GUI 主视图，每轮轮询一次。
- **该改成惰性／缓存／降频？** → **按内容签名短路**：算出 HTML 字符串，与上一轮相同就不赋值。
  这是最便宜的改法（一行比较），且**输出完全等价**。

## H7 · GUI：`setInterval(_retune, 2000)` 与 `setInterval(paintIdle, 1000)` 空转

- **path:line**：`scripts/aurora_view.py:3473`（`setInterval(function(){ _retune(); },2000)`）、
  `:3418-3421`（`setInterval(...,1000)` 里 `paintIdle()`）
- **坏值出生点**：两个固定频率定时器，**无论有没有变化都跑**。
  - `_retune()` 自身有「节奏没变就不动」的短路（`:3460-3466`），所以它便宜——但仍是每 2 s 一次唤醒。
  - `paintIdle()`（`:3275`）每秒一次：`S.tasks.find(...)` 线性查找 + 字符串拼接 + 写 `textContent`。
    写 `textContent` 即使值相同也会触发一次样式重算。
- **症状**：每秒 1 次 + 每 2 秒 1 次的无条件唤醒。`paintIdle` 的 `textContent` 写入是**空转重绘**。
- **复现方法**：读两个 `setInterval` 的回调体。
- **影响面**：GUI 常驻页面，**空闲时也在跑**。
- **该改成惰性／缓存／降频？** → `paintIdle` 加「值没变就不写」的短路。
  ⛔ 不改 1 s 的秒针节奏（那是「静默 Ns」读数的刷新时效，改了就是偷实时性）。

## H8 · GUI：`renderVoice` 每次全量重建

- **path:line**：`scripts/aurora_view.py:3296`（`el.innerHTML=''`）、`3297-3312`（逐行 `createElement`）
- **坏值出生点**：`scripts/aurora_view.py:3296` 的 `el.innerHTML=''`。
- **症状**：`poll()` 里由 `voiceKey`（`t.id + t.mtime + Math.floor(Date.now()/30000)`）控制，
  **每 30 s 必然变一次 key** ⇒ 每 30 s 无条件全量重建一次气象块，即使 `mtime` 没动。
- **复现方法**：读 `poll()` 的 `voiceKey` 计算式（`:3395`）。
- **影响面**：GUI 主视图，每 30 s 一次。
- **该改成惰性／缓存／降频？** → 见 §评估（判「不值得修」：30 s 一次、行数少、风险大于收益）。

---

## 评估分档（Phase 2 · 三档都要有）

判读方式借大观亭的**三态**（可修／不值得修／不许修），不打分。

### 可修（同一输出、风险低）

| 编号 | 改法 | 预期收益 | 风险 |
|---|---|---|---|
| H1 | `store_size` 同一进程内记忆化（一次 `status` 只扫一趟） | `status` 省掉一整趟全树扫描 | 低：第二遍结果必然等于第一遍 |
| H2 | `task_label` 接收调用方已有的 `voyage_code`，不再重读同一份 `task.json` | 40 张卡少读 40 次 | 低：`code=None` 时仍走老路，其余 4 个调用点不变 |
| H5 | 标签条增量更新（按 id 复用节点） | 每轮省掉 N 次 `createElement` + 全条清空 | 中：要保住焦点、`aria-selected`、滚动定位 |
| H6 | `stats`／`votes`／`evid` 按内容签名短路 | 每轮省 3 次无条件子树重建 | 低：输出等价 |
| H7 | `paintIdle` 值没变就不写 | 省掉每秒一次空转重绘 | 低：输出等价 |

### 不值得修（收益小于风险，写理由与量级）

| 编号 | 理由 | 量级 |
|---|---|---|
| H3 | 惰性 import 要改 `main()` 里几十处 `crew.xxx`／`review_policy.xxx` 引用点，漏一处就是 `NameError`。收益是每条命令省 ~80 ms，但**风险是整条 CLI 崩**。本卡底线一是一票否决，不拿它换。 | 每条命令 ~80 ms |
| H8 | 每 30 s 一次、行数 ≤ 十几行、`voiceKey` 的 30 s 桶是**故意的**（气象内容按小时固定）。改增量要重做去重签名逻辑，收益是每 30 s 省十几行 DOM。 | 每 30 s ~十几行 |

### 不许修（触到某条底线）

| 编号 | 触哪条 | 说明 |
|---|---|---|
| H4 | forbidden 第 2 条 | 「不重写并行容量与批次机制——本卡只许读 `aurora_capacity.py`，不许改其行为」。`allocated_bytes` 的逐文件 `stat` 是容量判定的真值来源。 |
| （`--version` 的 argparse 构建 ~26 ms） | 底线一 | 解析器结构就是命令行契约本身（参数、子命令、退出码）。压它等于动契约。 |
| （`list` 的 315 ms） | 底线一 | 本版本没有 `list` 子命令，argparse 拒是**正确行为**。⛔ 为了「读数好看」加一个 `list`。 |
