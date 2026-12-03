# 靠岸通知与取件口（notify / inbox / wait）

> 2026-12-01 建（卡 `aurora-notify-p1`）。承接 `aurora-perf-p1` 靠岸后的真实体验：
> **航次跑完一切正常，但界面静默，只有打开 GUI 才知道完成。**
> 本卷只管「看得见」：⛔ 不改状态机、⛔ 不改闸门、⛔ 不写自动 commit／push。

## 一、问题是什么

诊断来自一次实读：`.aurora/notifications.jsonl` 有 **63 条记录有状态、无结果**。
原因是 `strait_notify` 里两条通知通道都被 `except: pass` 包着：

```python
try:
    subprocess.run(["osascript", "-e", ...], timeout=5, capture_output=True)
except Exception:
    pass          # ← 失败与成功在账上一模一样
```

于是「弹了没看见」和「根本没弹」在账上无法区分。人只看到「航次结束了但静默」，
查账也查不出原因。

## 二、通知结果记账（`.aurora/notifications.jsonl`）

每条记录新增 `notify` 字段。**推进态**（planning／implementing／testing／fixing／reviewing）
不发强提醒，`notify` 为 `{"strong": false, "channels": [], ...}`；
**阻塞态与终态**（`blocked`／`stuck`／`failed`／`ready_to_commit`／`committed`／`cancelled`）
才强提醒，`notify` 带真实读数。

| 字段 | 类型 | 含义 |
|---|---|---|
| `notify.strong` | bool | 事件是否属于强提醒类别，独立于启用通道数 |
| `notify.channels[]` | list | 每条通道各一条读数，按降级顺序 |
| `notify.channels[].method` | str | `osascript`（本机弹窗）／`hook`（`AURORA_NOTIFY_CMD`） |
| `notify.channels[].rc` | int | 子进程退出码。**0 才算送达** |
| `notify.channels[].err` | str | stderr 压成一行的摘要（≤200 字符）；空 stderr 就是空串 |
| `notify.channels[].ms` | int | 这条通道耗时（毫秒） |
| `notify.method` | str 或 null | 取第一条 `rc=0` 的通道；全失败时取最后一条 |
| `notify.rc` | int 或 null | 与 `method` 同一通道的退出码 |
| `notify.err` | str 或 null | 同上通道的 stderr 摘要 |
| `notify.ms` | int 或 null | 同上通道的耗时 |

`rc` 的两个约定值：**124** ＝ 超时未返回（coreutils 惯例）；**127** ＝ 命令起不来
（`OSError`，例如机器上没有 `osascript`）。其余就是子进程自己的退出码。

### 降级顺序

1. `osascript -e 'display notification ...'`（本机弹窗，超时 5s）
2. `AURORA_NOTIFY_CMD <task_id> <state> <reason>`（用户自挂的跨设备通道，超时 10s）

启用的通道都执行并记账。用 `AURORA_DESKTOP_NOTIFY=0` 跳过 `osascript`，已配置的
`AURORA_NOTIFY_CMD` 照常执行。没有启用通道时，强提醒事件仍写入账本，`channels` 为空，
四个结果字段为 `null`。终态仍落取件单。

```sh
AURORA_DESKTOP_NOTIFY=0 aurora run --task example --detach
AURORA_DESKTOP_NOTIFY=0 aurora commit --task example --yes
```

设置只作用于本次命令的进程树，分离启动的引擎与监视器也会继承。另行发起的
`watch`、`commit` 或 `run --resume` 可再次使用此前缀。

### 失败不阻断，但必须喊

通知是显示层，⛔ 不许因为弹窗失败把航次判死。但失败会往 stderr 打一行：

```
提醒未送达（osascript rc=7）：boom: 通知被拒；航次照常，结果见 aurora inbox
```

子进程的输出按 UTF-8 解码，无法解码的字节用替换字符显示。后续通道与通知记录照常处理，
退出码仍取自子进程。账本本身写不进去（磁盘满／权限）也打一行，⛔ 不静默。

## 三、取件口：`aurora inbox`

终态（`ready_to_commit`／`committed`／`stuck`／`failed`／`cancelled`）写
`.aurora/inbox/<task_id>.json`。这是通知失败、GUI 没开时的**兜底取件处**。

| 字段 | 含义 |
|---|---|
| `task_id` | 卡 id |
| `name` | 卡名（取不到就是 null，⛔ 不编造） |
| `state` | 终态名 |
| `ts` | 最近一次靠岸时间（UTC） |
| `first_ts` | 第一次靠岸时间；重复写不变 |
| `reason` | 停因／结论原因 |
| `detail` | 附注（有就带） |
| `attempts` | 用掉几轮尝试 |
| `voyage_code` | 航次号 |
| `read` / `read_at` | 是否已取件、何时取的 |

### 幂等三条

1. **不产生第二份**：路径固定 `<task_id>.json`，同卡重复终态写的是同一份。
2. **内容更新为最新**：`state`／`reason`／`ts`／`attempts` 都刷新。
3. **`read` 状态保留**：已取过的卡再靠岸一次，仍是已读——⛔ 不把读过的货重新标未读。
   要重新看见它，得人自己清 `read`（或删掉那份 json）。

同一卡的清读和靠岸更新共用 `<task_id>.lock`，串行完成取件单的读改写。
列取件单和清读不存在的单据都无需建锁。

### 两个子命令

```sh
aurora inbox                          # 列未读：task / state / ts / reason，一行一卡
aurora inbox --read                   # 全清读
aurora inbox --read --task <id>       # 只清这一张
aurora inbox --json                   # 机器可读
```

`--read` 之前该卡在未读列表里；之后从未读列表消失（文件还在，只是 `read: true`）。

## 四、阻塞等待：`aurora wait`

```sh
aurora wait --task <id>                          # 默认最多等 3600s，间隔 5s
aurora wait --task <id> --timeout 300 --interval 2
aurora wait --task <id> --json                   # 给脚本／CI
```

- **已是终态**：立即返回 **0**，打一行 `状态 <state>`（有停因就带上）。
- **等到终态**：返回 0，同上。
- **超时**：返回 **4**（`EXIT_WAIT_TIMEOUT`），打当前状态 + 建议（`status`／`logs`／加大 `--timeout`）。
- **卡不存在**：返回 2，带出路（先 `aurora status`）。

**只读**：⛔ 不 build、⛔ 不 run、⛔ 不写状态、⛔ 不建 worktree、⛔ 不发船。
`--interval` 有下限 **1s**（`max(1.0, interval)`），⛔ 不忙等。

## 五、GUI 未读兜底

页面 `<title>` 与顶栏都显示未读数：

- 有未读：`天明渡 · 航海日志 · 3 未读`，顶栏亮一块「未读 3」牌。
- 未读为 0：标题回到 `天明渡 · 航海日志`，牌子整块 `hidden`（⛔ 不画一个「0」占位）。

数据来自 `/api/state` 的 `inbox` 字段（`count`／`total`／`tasks`／`latest`），
**随现有轮询自动更新**——靠岸后不需要手动刷新。⛔ 不改页面既有信息内容、⛔ 不加前端依赖。

GUI 是只读展示层：它只画「有几件货没取」，**不替人取件**。清读走 `aurora inbox --read`。

## 六、开船打印地址

`run` 启动视图时打印本机与局域网两条地址（由既有的 `print_view_links` 保证）：

```
航海日志 GUI（只读，点击打开）
本机：http://127.0.0.1:8870/?task=<id>
局域网：http://192.168.x.x:8870/?task=<id>
```

每条 URL 独立成行、可直接复制。`--detach` 同样打印。

`--no-view` 时明确打一行，⛔ 不静默略过：

```
未启动航海日志 GUI（--no-view）：结果看 `aurora inbox`，或 `aurora view --task <id>` 再开
```

`--json` 时不打这些行：stdout 要留给机器读的 JSON。

## 七、边界（诚实缺口）

- **osascript 是否真弹到屏幕上，脚本层核不到**。`rc=0` 只证明命令被系统接受，
  不证明人看见了。本卷只保证「失败留证据」，不保证「一定看见」。
- **GUI 未读依赖现有轮询**（前台 1.8s／空闲 9s）。页面没开时仍未读，靠 `inbox` 与 `wait` 兜底。
- **通知通道仍限本机**。跨设备要靠 `AURORA_NOTIFY_CMD` 自己挂；本卷只补退出码记账，
  ⛔ 不内置任何服务、⛔ 不加后台常驻进程。
- **`wait` 不判死**。它只等状态，不判断引擎是不是卡住了——那是 `watch` 与 `patrol` 的事。
  超时退 4 是「还没到终态」，不是「失败了」。
