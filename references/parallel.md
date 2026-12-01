# 并行、船坞容量与分批（`aurora_parallel.py`）

并行只做四件事：挑卡、报同坞、按航道起子进程、汇总结果。
⛔ 不产生裁决（ready 仍由 `aurora.py` 的固定代码路径给出）；⛔ 不提交，并行只到 `ready_to_commit`。

## 一、一句「全部开航」现在怎么走（1.30.16）

以前 `--jobs` 默认 2、上限 4，**跟本机此刻多忙毫无关系**。六张卡一起压下去，卡住的不是算力
（评审席走外部模型），是内存、空闲盘和已经在跑的进程。2026-11-27 实测：8 核 16G 的机器
load 124、空闲盘 21G、`.aurora` 3.5G——齐发是先把自己压沉。

现在默认按本机现状算航道、算批次：

```bash
python3 scripts/aurora_parallel.py --repo . --plan-only   # 只印容量与批次，不发船（⛔ 只读）
python3 scripts/aurora_parallel.py --repo .               # 全部开航：只发第一批
python3 scripts/aurora_parallel.py --repo . --next        # 续发下一批
python3 scripts/aurora_parallel.py --repo . --batch 2     # 指定第几批
python3 scripts/aurora_parallel.py --repo . --force-all   # 强制一次全发（用户明确要求时才用）
```

- 不带 `--tasks` 就是「全部开航」：先探容量、再排批、**只发第一批**，余下的明确印成
  「留待下一批」，⛔ 不是失败，是排队。
- `--tasks a,b` 是你点名要发的：照发，不受分批限制（容量读数仍会印出来当参考）。
- `--force-all` 才一次全发，并且会自己打一行警告。⛔ 不许拿「体验顺滑」换这一次警告。
- `--jobs N` 是显式指定**总航道**：上限仍是 4；在航卡仍扣占用，显示空闲数，⛔ 不重复发满。

## 二、容量怎么算（`scripts/aurora_capacity.py`）

五路读数，每路都带来源；读不出的进 `unknown`，按**保守档**估，⛔ 不许当成「没限制」：

| 读数 | 来源 | 怎么削航道 |
|---|---|---|
| 核数 | `os.cpu_count` | ≤ 核数 ÷ 2（一条航道按两核算） |
| 负载 | `os.getloadavg()[0]` | 1 分钟运行队列长度（⛔ 不是 CPU 百分比）；≥ 核数 ⇒ 总航道 1 条；≥ 六成核数 ⇒ ≤ 2 条 |
| 可用内存 | psutil → `vm_stat`（macOS）→ `/proc/meminfo` | 每道按 640 MB，系统再留 512 MB |
| 空闲盘 | `shutil.disk_usage` | 只用 85%；每道按 512 MB；低于 2 GB ⇒ 只 1 道 |
| 在航卡 | `.aurora/tasks/*/task.json` 的五态 | 每张在航扣一条航道 |

- 三条读数读不出（内存／盘／负载）就退保守档（1～2 条总航道），并在人读摘要里写明「读不出」。
- 自适应升档立即跟随当前资源，降档与用户活动干扰也立即生效；活动读不出记 `unknown`，不据此调档。
- 显示必须分开「总航道／已占用／空闲」；占满时空闲为 0，⛔ 不用 `max(1)` 虚报还能再发一张。
- 零依赖：只用标准库；装了 psutil 就多一路（try-detect 增强），没装静默降级，⛔ 不装包、不联网。

**盘按整仓检出算，不按 `allowed_paths` 算。** 卡上常只写几个文件，看着 1 MB；worktree 是整仓
检出，实测约 330 MB／卡。稀疏检出落地前每张卡都得付这一份，所以 `checkout_mb()` 量整仓、
按卡计一次。⛔ 拿声明路径的体积冒充 worktree 体积，是把最贵的一项算成零。

## 三、批次怎么排

1. **改执行器本身的卡独航**：`allowed_paths` 点到 `scripts/aurora.py`／`aurora_parallel.py`／
   `aurora_capacity.py`／`selftest.py`／`executor.py`，或点到本 skill 的 `scripts` 目录——
   它跑起来时别的卡读到的是半旧代码。⛔ 别的 skill 的 `scripts/` 不算。
2. **重卡独航**：成本上限 ≥ 6、总超时 ≥ 2 小时、或坞位 ≥ 5 处的，一跑就是两小时，
   跟别人挤一条道等于让别人排队两小时。
3. **同坞聚簇成队**：一簇一队，队内串行（本来就不该并发），簇内混着改执行器的卡就把那张单拎出去。
4. **独航批的次序**：改执行器的那张排在最前（它一落地，后面下水的卡读到的是半旧代码），
   其余独航批按成本上限降序——重活趁机器还干净。
5. **装船**：每批最多 `lanes` 队；每批的盘不得超空闲盘 85%；单队就超的进 `refused`，
   并说清缺多少盘、建议先 clean 旧 worktree。

估时用历史：各卡 `evidence/receipt.json` 里 implementation／build／test 的 `elapsed_seconds`
取中位数；**没有样本就留空**，⛔ 不编一个数。

## 四、其余老规矩（不变）

- **自动串行（1.30.9）**：撞同一处的卡默认排一队——分派前在本进程内给同一段 `berth-xxxxxxxx`，
  只排队、⛔ 不写回卡、⛔ 不并卡；不想排队加 `--no-auto-serial`。
- **同坞预警（1.30.4／1.30.7）**：`allowed_paths` 相同，或一方裹在另一方里（`src/` 与 `src/search/`）
  就算撞。按「处」聚簇，一处被 N 张卡声明只报一行，并给出可粘贴的 `resource_group` 与
  「疑似同一件事」（acceptance 指纹相同）候选。`allowed_paths` 读不出的单列 unknown，⛔ 不当「没冲突」。
- **成本上限（D1）**：卡上没写 `cost_ceiling`（缺失或非正数）⇒ 不进并行器（exit 3）。
  ⛔ 别把「没写上限」当「无限」。
- **预算预检**：`--budget` 只做上限之和的预检，不做真实计量。
- 同一 `resource_group` 只在同一个并行器进程内串行；两个并行器同开，各持自己的锁。
- 输出按卡加前缀（`[task-id] …`），每卡另有 `loop.log`；末行汇总只读 `task.json` 的 state。

## 五、worktree 磁盘回收（aurora-refit-p1 B 组，2026-11-28）

并行 worktree 只增不减是这批要治的病。四条机制都**只碰 worktree 目录与分支**，⛔ 不 touch `.aurora/tasks/<id>/evidence/`。

- **终态自动回收**：卡进 `committed`／`cancelled` 且 `worktree_dirty_files()` 为空时，复用 `clean_task` 的既有路径回收；`committed` 保留分支，`stuck` 与 `ready_to_commit` ⛔ 不自动收（后者待人签字，收了就没东西可签）。日志点名 task_id 与释放体积。开关：`AURORA_NO_AUTOCLEAN=1` 或 crew.json `autoclean:false`，默认开；`status` 里看得见。
- **体量闸（只提示不删）**：worktree 数 > 8 或 `.aurora` 占用 > 2 GB 时 `status` 给红字提示＋可直接复制的 `aurora clean --all-clean` 命令。⛔ 提示里不执行删除。
- **clean 批量口**：`aurora clean --all-clean` 默认干跑（只列不动盘）；真收要 `--yes` 且必须在交互终端，逐条走原脏保护——脏的跳过并列出，⛔ 不因「批量」放宽确认。`aurora clean --orphans` 第一步只读列「登记在册但路径不存在」的条目，确认后 `--prune` 才清。
- **稀疏检出**：`create_worktree` 用 `--no-checkout` ＋ `git sparse-checkout set --cone`，范围只认卡的 `allowed_paths`（绝对路径按仓根折相对，收文件所在目录，不猜），`skills[].path` 保守放大一档；实测 280 MB → 6.4 MB。整仓开关：卡上 `worktree_full:true` 退回全量，该选择记进 task.json 可回读。稀疏下 `worktree_dirty_files()` 用真 merge-base 当基线，⛔ 不因文件没检出就误判「干净」而回收掉有改动的卡。

**两条硬保护不变**：有未提交改动就不动盘（`clean_skipped`／`worktree_dirty` 事件与 `EXIT_CLEAN_DIRTY` 不变，`--force` 仍须交互终端输入 yes）；evidence 一件不删。「clean 只回收 worktree，⛔ 不删 evidence」这句口径不许改。rework 的 `backup_dirty_worktree` 行为照旧。

## 六、卡集口径（1.30.16）

挑卡读的是「索引 ∪ 盘上」：`.aurora/tasks.json` 与 `.aurora/tasks/<id>/task.json` 并起来按 id 去重。
病灶实证：索引一度只剩 16 张，盘上 19 张，三张卡在索引里凭空消失而定义完完整整——
只信索引就会**静默少发一趟船**。收卡（`intake`）写回时同样按并集补，少几张会印一行。
