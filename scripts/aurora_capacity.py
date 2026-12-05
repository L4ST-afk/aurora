#!/usr/bin/env python3
"""天明渡船坞容量（1.30.16，2026-11-27）。

为什么要有这一层：并行器以前只有 `--jobs` 一个旋钮，默认 2、上限 4，**跟本机此刻有多忙
毫无关系**。用户一句「全部开航」，六张卡就按算力上限一起压下去——而真正卡住的往往不是
「算力」（评审席走外部模型），是内存、空闲盘、以及本机已经在跑的那些进程。2026-11-27 实测：
8 核 16G 的机器 load 124、空闲盘 21G、`.aurora` 3.5G，六张卡齐发是先把自己压沉。

这一层只回答一个问题：**此刻这台机器还能同时开几条航道、这些卡该分几批。**
⛔ 不裁决、⛔ 不改 state、⛔ 不写卡、⛔ 不发船——算出方案交给并行器与人。

三条纪律：
  1. 未知不伪装成充裕（禅院塔 §2.341 缺席式断言在空域上恒真）：读不出的读数记 unknown，
     并按**保守档**估，⛔ 不许当成「没限制」。
  2. 零依赖：只用标准库；装了 psutil 就多一路读数（try-detect 增强），没装就静默降级到
     `sysctl`／`vm_stat`／`/proc/meminfo`，⛔ 不装包、不联网、不报错打断。
  3. 只算帐不搬货：本件不建 worktree、不删文件、不调子进程跑卡。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


def memory_hogs(repo, top=3):
    """轻巡狩：开船前点一遍系统内存占用大户（2026-11-29 教师令，dx）。

    数据全部复用 patrol.system_sample 的一次快照（ps 全表＋vm_stat，正是 preflight
    本来就要读的东西）——⛔ 不另起重量级探针，⛔ 不写盘。按 footprint 意图近似：
    ps 拿不到 footprint，用 RSS 排序但只做「提醒谁去处理」，不做裁决（那是
    巡狩Lustratio 的活，判据是结构不是体积）。
    返回 {"swap_used_mb":…|None, "mem_avail_mb":…, "hogs":[{pid,rss_mb,command}]}
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import patrol as _patrol
    except Exception:
        return {"swap_used_mb": None, "mem_avail_mb": None, "hogs": []}
    swap_used_mb = None
    if sys.platform == "darwin":
        raw = _patrol._run(["sysctl", "-n", "vm.swapusage"])
        # 形如 "total = 8192.00M  used = 6782.00M  free = 1410.00M"
        m = re.search(r"used\s*=\s*([\d.]+)M", raw or "")
        if m:
            swap_used_mb = float(m.group(1))
    sample = _patrol.system_sample(repo)
    procs = sample.get("processes") or []
    # RSS（ps rss=，KB）排序取前 N；命令截短，⛔ 不落盘不外发
    try:
        rss_raw = _patrol._run(["ps", "-axo", "pid=,rss=,command="])
        rows = []
        for line in (rss_raw or "").splitlines():
            parts = line.strip().split(None, 2)
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                rows.append((int(parts[0]), int(parts[1]), parts[2]))
        rows.sort(key=lambda r: r[1], reverse=True)
        hogs = [{"pid": p, "rss_mb": round(kb / 1024, 1),
                 "command": cmd[:80]} for p, kb, cmd in rows[:top]
                if kb >= 100 * 1024]  # 100 MB 以下不上榜
    except Exception:
        hogs = []
    return {"swap_used_mb": swap_used_mb,
            "mem_avail_mb": sample.get("mem_avail_mb"),
            "hogs": hogs}


def memory_pressure_advice(hogs_report, mem_avail_threshold_mb=1500,
                           swap_threshold_mb=4096):
    """把轻巡狩读数翻成人话提醒；无压力返回 None。⛔ 只提醒，⛔ 不拦船。"""
    if not hogs_report:
        return None
    lines = []
    avail = hogs_report.get("mem_avail_mb")
    swap = hogs_report.get("swap_used_mb")
    if avail is not None and avail < mem_avail_threshold_mb:
        lines.append("可用内存 {:.1f} GB 偏低（< {:.1f} GB）".format(
            avail / 1024, mem_avail_threshold_mb / 1024))
    if swap is not None and swap >= swap_threshold_mb:
        lines.append("swap 已用 {:.1f} GB（≥ {:.0f} GB）——机器已在用盘当内存，"
                     "跑起来会更慢".format(swap / 1024, swap_threshold_mb / 1024))
    hogs = hogs_report.get("hogs") or []
    if lines and hogs:
        def _short(cmd):
            # 取可执行短名：全路径取 basename，⛔ 提醒里不刷半行路径
            return (cmd.split()[0].rstrip("/").split("/")[-1] if cmd.split() else "?")
        names = "、".join("{}（pid {}，{} MB）".format(
            _short(h["command"]), h["pid"], h["rss_mb"]) for h in hogs)
        lines.append("内存大户：" + names + "——要不要先处理再开船，你定")
    if not lines:
        return None
    return "轻巡狩提醒：" + "；".join(lines)

import filelock
import patrol

MAX_LANES = 4            # 与 aurora_parallel.MAX_JOBS 同源：并行放大的是假设，不是算力
MEM_PER_LANE_MB = 640    # 一条航道＝子进程＋harness＋该 skill 自家闸，经验占用
MIN_LANE_DISK_MB = 512   # 整仓 worktree 实测约 330 MB；留约 55% 增长余量
DISK_HEADROOM = 0.85     # 只用空闲盘八成半；仍给日志、缓存与系统留一成半
LOW_DISK_MB = 2048       # 空闲盘低于此数：只开 1 道，⛔ 不赌
SYSTEM_MEM_RESERVE_MB = 512  # 可用内存已扣活跃占用；再留 512 MB 给系统峰值
LANE_LOAD_CUT = 3.0      # 负载门槛（核数的倍数）：×3 起降到 2 道，×6 才降到 1 道。
#                          2026-12-02 教师令「全批」：旧值是 1.5，等于把常驻 Electron 应用的
#                          load 算成天明渡的账，8 核机器 load 常年 20～40 ⇒ 永远一条道。
#                          现在负载只作提示，真占本地资源的是 build/test（已由测试闸串行化）。
LANE_ROUND_SLACK = 0.45   # 容量算出来 1.5 档就按 2 档用，⛔ 卡在 .5 上下反复跳档
SCAN_FILE_CAP = 4000     # 单个坞位最多的取样文件数；超了就标「≥」，⛔ 不假装算准
# 成本与超时是预算，不是 CPU／内存需求；⛔ 不再据此判重卡独航。
ADAPTIVE_WINDOW = 3      # 最近 3 次调度采样：升档立即，降档一次即生效
ADAPTIVE_HISTORY_S = 900 # 超过 15 分钟的历史不当「此刻」证据
ACTIVE_STATES = {"planning", "implementing", "testing", "fixing", "reviewing"}
RESERVATION_FILE = "lane-reservations.json"
RESERVATION_LOCK = "lane-reservations.lock"

# 卡一动这几件，就是在改执行器本身：并行会边改边跑，必须独航。
SELF_EDIT_HINTS = (
    "scripts/aurora.py",
    "scripts/aurora_parallel.py",
    "scripts/aurora_capacity.py",
    "scripts/selftest.py",
    "scripts/executor.py",
)
SKILL_DIR_NAME = Path(__file__).resolve().parent.parent.name


def _shell(cmd, timeout=5):
    """跑一条只读命令；失败一律返回 None（⛔ 不抛、不打印）。"""
    try:
        done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip()


def _mem_avail_mb():
    """可用内存（MB）。三路：psutil（增强）→ vm_stat（macOS）→ /proc/meminfo（Linux）。"""
    try:  # 增强：装了 psutil 就用它，⛔ 没装不算错
        import psutil  # type: ignore
        return float(psutil.virtual_memory().available) / (1024 * 1024), "psutil"
    except Exception:
        pass
    raw = _shell(["sysctl", "-n", "hw.pagesize"])
    vm = _shell(["vm_stat"])
    if raw and vm:
        try:
            page = int(raw)
            pages = {}
            for line in vm.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                value = value.strip().rstrip(".")
                if value.isdigit():
                    pages[key.strip()] = int(value)
            # free＋inactive＋speculative：可回收的那部分，不含 wired／active。
            total_pages = pages.get("Pages free", 0) + pages.get("Pages inactive", 0) \
                + pages.get("Pages speculative", 0)
            if total_pages:
                return total_pages * page / (1024 * 1024), "vm_stat"
        except (ValueError, KeyError):
            pass
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            for line in meminfo.read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return float(line.split()[1]) / 1024, "/proc/meminfo"
        except OSError:
            pass
    return None, "unreadable"


def _mem_total_mb():
    raw = _shell(["sysctl", "-n", "hw.memsize"])
    if raw and raw.isdigit():
        return float(raw) / (1024 * 1024), "sysctl"
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return float(line.split()[1]) / 1024, "/proc/meminfo"
    except OSError:
        pass
    return None, "unreadable"


def _reserved_pid(repo, task_id):
    """占位账里这张卡记的 run 进程 pid；没有占位／没记 pid 返回 None。"""
    try:
        body = json.loads(_reservation_path(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = body.get("reservations") if isinstance(body, dict) else []
    for item in items or []:
        if isinstance(item, dict) and item.get("task_id") == str(task_id):
            pid = item.get("pid")
            if isinstance(pid, int) and pid > 0:
                return pid
    return None


def _process_option(args, name):
    """Read an option value from the flattened argument string returned by ps."""
    option = rf"""(?:^|\s)--{name}(?:=|\s+)("[^"]*"|'[^']*'|.+?)(?=\s+--|$)"""
    value = None
    for match in re.finditer(option, args):
        raw = match.group(1)
        value = raw[1:-1] if raw[0] in "\"'" and raw[-1] == raw[0] else raw
    return value


def _process_cwd(pid):
    """Return the observed process's directory, or None when it cannot be read."""
    try:
        if sys.platform.startswith("linux"):
            return Path("/proc", str(pid), "cwd").readlink()
        if sys.platform == "darwin":
            result = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=5, check=True)
            return next((Path(line[1:]) for line in result.stdout.splitlines()
                         if line.startswith("n/")), None)
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _run_process_alive(repo, task_id):
    """这张卡有没有 `aurora.py run` 进程在跑。

    为什么需要它（2026-11-28 实测）：只读 `state in ACTIVE_STATES` 会把**僵尸在航**当成真在航。
    现场：`vudgio-uiarc-motion-p1` 的 run 进程早退了（占位账里的 pid 已死），state 却停在
    `implementing`，于是它永远占着唯一航道，把后面的卡全堵死。

    判据只能是**进程存活**，不是 state 字段：state 是上一轮写的，进程死了不会自己改。
    查不到（ps 不可用）返回 None，调用方据此**不下结论**（⛔ 不把「查不到」读成「没在跑」）。

    2026-11-29 优化：占位账里已有 run 进程的 pid（reserve_lane 写 os.getpid()）。
    有 pid 就直接 `kill -0` 精确判，⛔ 不为每张卡各扫一次全进程表（N 张在航卡 = N 次 ps）。
    pid 已死但 ps 又找到同卡进程时才回退全表——那说明占位账过期，不是进程真没了。
    """
    pid = _reserved_pid(repo, task_id)
    if pid is not None and _pid_alive(pid):
        return True
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError):
        # 占位 pid 已死且 ps 不可用：有账就按账判死；没账仍不下结论。
        return False if pid is not None else None
    tid = str(task_id)
    current_repo = Path(repo).resolve()
    unknown_repo = False
    for line in out.stdout.splitlines():
        line = line.strip()
        command = re.search(r"""(?:^|[\s/"'])aurora\.py["']?\s+(?:(.*?)\s+)?run\s+(--.*)$""", line)
        if not command or _process_option(command.group(2), "task") != tid:
            continue
        # --resume 进程不能把自己算成另一张在航卡。
        run_pid = line.split(None, 1)[0]
        if run_pid == str(os.getpid()):
            continue
        # 同名卡可在隔离仓运行。显式传仓库时必须再核对仓库，同仓的其他卡不占本卡航道。
        raw_repo = _process_option(command.group(1) or "", "repo")
        if not raw_repo:
            return True
        run_repo = Path(raw_repo)
        if not run_repo.is_absolute():
            cwd = _process_cwd(int(run_pid)) if run_pid.isdecimal() else None
            if cwd is None:
                unknown_repo = True
                continue
            run_repo = cwd / run_repo
        try:
            if run_repo.resolve() == current_repo:
                return True
        except (OSError, RuntimeError):
            unknown_repo = True
    return None if unknown_repo else False


def _reset_zombie(path):
    """把「state 在航但进程已死」的卡写回 pending；⛔ 不动 worktree／分支／attempts。

    为什么不删卡：活还在（worktree 里改过的文件、分支上的提交都留着），
    重发就是续跑；删卡等于把人的工作当垃圾清了。
    """
    try:
        task = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    was = task.get("state")
    if was not in ACTIVE_STATES:
        return
    task["state"] = "pending"
    task["zombie_reset_from"] = was
    task["zombie_reset_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        path.write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return


def running_cards(repo):
    """此刻**真在航**的卡：state 落在五态里，且 run 进程还活着。

    ⛔ 不算 pending／终态；⛔ 也不算「state 在航但进程已死」的僵尸卡——那种卡占着航道却
    不干活，会把后面所有卡堵死（2026-11-28 实测）。ps 查不到时保守当作在航（⛔ 不凭空释放）。
    """
    hits = []
    for path in sorted((Path(repo) / ".aurora" / "tasks").glob("*/task.json")):
        try:
            state = json.loads(path.read_text(encoding="utf-8")).get("state")
        except (OSError, ValueError):
            continue
        if state not in ACTIVE_STATES:
            continue
        alive = _run_process_alive(repo, path.parent.name)
        if alive is False:
            # 僵尸在航：state 没改但进程没了 ⇒ 不占航道。
            # 2026-12-04 加自愈：原先只在这里「跳过」，不写回盘 ⇒ 盘上 state 一直是
            # implementing，别处（GUI 列表、exclusive_active、人眼看 status）读到的
            # 还是「12 张在航」。实测 11 张僵尸卡把 status 显示成 12 张在跑，
            # 而真正在跑的只有 1 张，人完全看不出机器是闲的。
            # 归位到 pending：活没丢（worktree 与分支都在），重发即可续跑。
            _reset_zombie(path)
            continue
        hits.append(path.parent.name)
    return hits


def resource_profile(task):
    """航卡的资源画像；缺省值是激进估算，⛔ 不冒充实测。

    `resources.lanes` 默认 1；`exclusive` 是独立调度约束，不换算成更多点。
    成本上限与超时只用于旧重卡规则，⛔ 不冒充 CPU／内存需求。
    """
    raw = task.get("resources") if isinstance(task.get("resources"), dict) else {}
    def positive(name, default):
        value = raw.get(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"resources.{name} must be a positive number")
        return value
    lanes = positive("lanes", 1)
    if int(lanes) != lanes:
        raise ValueError("resources.lanes must be an integer")
    sources = {name: ("declared" if name in raw else "default_estimate")
               for name in ("lanes", "memory_mb", "disk_mb")}
    source = ("declared" if all(value == "declared" for value in sources.values())
              else "partial" if "declared" in sources.values() else "default_estimate")
    return {
        "lanes": int(lanes),
        "memory_mb": positive("memory_mb", MEM_PER_LANE_MB),
        "disk_mb": positive("disk_mb", MIN_LANE_DISK_MB),
        "exclusive": bool(task.get("exclusive", raw.get("exclusive", False))),
        "source": source,
        "sources": sources,
    }


def _reservation_path(repo):
    return Path(repo) / ".aurora" / RESERVATION_FILE


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_reservations(repo):
    """读占位账；死进程条目只读清理，⛔ 不把崩溃当永久占座。"""
    path = _reservation_path(repo)
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        body = {}
    items = body.get("reservations") if isinstance(body, dict) else []
    live = [x for x in (items or []) if isinstance(x, dict)
            and x.get("task_id") and _pid_alive(x.get("pid"))]
    return live


def _write_reservations(repo, items):
    path = _reservation_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp-{}".format(os.getpid()))
    tmp.write_text(json.dumps({"reservations": items}, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def _lane_budget():
    """父调度器用 AURORA_LANE_BUDGET 传下来的总航道数；没有就返回 None。

    为什么需要它：并行器按 `--jobs`／本机容量排好批后，子进程若再按同一台机器的
    负载重算一遍，会把父已经放行的卡又拒掉（本机 load 高时 `lanes_of` 只给 1 条，
    两张卡就变串行）。父排批是权威，子进程只负责在自己那一条上占位。
    """
    raw = os.environ.get("AURORA_LANE_BUDGET")
    if raw is None or not str(raw).strip():
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def reserve_lane(repo, task):
    """原子预留航道，返回占位记录；容量不足抛 LaneUnavailable。

    记账锁只护一次短读写（清死账 → 看在航与占位 → 写新占位），拿到就放，
    ⛔ 不把锁攥到任务结束——那会让第二个发船器在锁上排队，把并发变成串行
    （2026-11-28 实测：两张卡 trace 是 start→end→start，根本没重叠）。
    进程崩溃留下的占位由 read_reservations 的死进程清理兜底。
    """
    repo = Path(repo)
    # 系统采样在锁外做；锁内只读改写占位账，避免慢 ps 把并发占位变成串行拒绝。
    try:
        cap = probe(repo, record_sample=True)
    except TypeError:
        # 兼容旧测试／外部注入的单参 probe；生产实现支持 record_sample。
        cap = probe(repo)
    decision = lanes_adaptive(repo, cap)
    free, reasons = decision["free"], decision["reasons"]
    # 同进程重入不能靠 flock 阻塞（POSIX 不同 fd 会自锁），用线程锁先挡住。
    global _RESERVE_THREAD_LOCK
    try:
        _RESERVE_THREAD_LOCK
    except NameError:
        import threading
        _RESERVE_THREAD_LOCK = threading.Lock()
    if not _RESERVE_THREAD_LOCK.acquire(blocking=False):
        raise LaneUnavailable("本进程已有航道占位在进行，请稍后重试")
    try:
        lock = filelock.open_locked(repo / ".aurora" / RESERVATION_LOCK, blocking=True)
    except Exception:
        _RESERVE_THREAD_LOCK.release()
        raise
    try:
        profile = resource_profile(task)
        items = read_reservations(repo)
        # 父调度器的总航道预算优先：它已经按容量排好批，子进程不该再按负载重算。
        budget = _lane_budget()
        active = set(cap.get("running") or [])
        # 本卡若已在 active，下面只用于「是否重复占位」判断；资源扣减不能把旧死账算一遍。
        # 2026-11-29：--resume 的孤儿态归一化只改传入视图，而 running_cards 读盘。
        # 因此这里还要按**实际进程**排除本卡的旧状态：进程已死的 testing 不是在航，
        # ⛔ 不能让它把自己的续跑挡在门外。真活着的同卡进程仍由单写者锁与这里双挡。
        if task.get("state") == "stuck" and task.get("id") in active:
            if _run_process_alive(repo, task["id"]) is False:
                active.discard(task["id"])
        # 2026-12-01 实测（航道 1 条时 --resume 永远 lane_unavailable 0 条）：引擎在
        # 占位前就把本卡推进成 running／testing，于是「在航 1 张」里就有它自己，
        # 自己把自己挡在门外。本卡不能占自己的航道——去重靠单写者锁（同卡并发已经
        # run_locked），这里一律先把本卡从在航集合里摘掉再算账。
        _self_active = task.get("id") in active
        active.discard(task.get("id"))
        reserved = {x["task_id"] for x in items}
        # 预算口径的 free 必须在「本卡不算自己的在航」之后再算：否则本卡自己的旧
        # testing/running 残态会把自己挡在门外（2026-12-01 实测：--resume 连续两次
        # lane_unavailable 0 条，工作区里根本没有别的船）。
        if budget is not None:
            free = max(0, budget - len(active))
            reasons = list(reasons) + [
                "父调度器指定总航道 {} 条（在航 {} 张 ⇒ 空闲 {} 条）".format(
                    budget, len(active), free)]
        elif _self_active:
            # 没有父预算时 free 来自 lanes_adaptive（它把本卡也数进去了）；
            # 本卡摘掉后要把它占的那几条还回来，否则同样是「自己挡自己」。
            _back = resource_profile(task)["lanes"]
            free = free + _back
            reasons = list(reasons) + [
                "本卡此前计入在航（旧残态），摘掉后归还 {} 条航道 ⇒ 空闲 {} 条".format(
                    _back, free)]
        # state 已推进的在航卡由 running_cards 计；尚未推进的由占位账计，⛔ 不双算。
        pending_reservations = [x for x in items if x["task_id"] not in active]
        used = sum(resource_profile(_card_on_disk(repo, x["task_id"]))["lanes"]
                   for x in pending_reservations)
        exclusive_active = any(requires_exclusive(_card_on_disk(repo, tid)) for tid in active)
        exclusive_reserved = any(x.get("exclusive") for x in pending_reservations)
        wants_exclusive = requires_exclusive(task)
        why = None
        if task.get("id") in active or task.get("id") in reserved:
            why = "这张卡已有在航状态或占位，⛔ 不重复占位"
        elif wants_exclusive and (active or pending_reservations):
            why = "本卡要求独航，但已有航卡在航或已占位"
        elif (exclusive_active or exclusive_reserved) and active.union(reserved):
            # 2026-12-04 改文案：原话「已有独航卡占用全部航道」在 free=2 时是假话——
            # 航道没被占满，是独航卡在跑、别的卡按规矩必须等它跑完。
            # 人看到「占用全部航道」会去查航道数，查到 2 条空的更糊涂。点名是哪张卡。
            _who = sorted(active | reserved)
            why = "独航卡在跑，其他卡等它跑完：{}".format("、".join(_who[:3]) or "（未知）")
        elif profile["lanes"] > max(0, free - used):
            why = "空闲航道 {} 条，本卡需要 {} 条".format(max(0, free - used), profile["lanes"])
        if why is None and not wants_exclusive:
            # 声明的 memory/disk 是真实预算：当前卡之外的在航与占位先扣，再看本卡能否放入。
            other_ids = (active | reserved) - {task.get("id")}
            used_res = active_resource_usage(repo, other_ids)
            mem_left = cap.get("mem_avail_mb")
            disk_left = cap.get("disk_free_mb")
            if mem_left is None or disk_left is None:
                why = "本卡资源预算所需读数缺失，不能证明内存与磁盘可容纳"
            else:
                mem_left = mem_left - SYSTEM_MEM_RESERVE_MB - used_res["memory_mb"]
                disk_left = disk_left * DISK_HEADROOM - used_res["disk_mb"]
                if profile["memory_mb"] > mem_left or profile["disk_mb"] > disk_left:
                    why = "本卡声明资源超预算：需内存 {} MB／盘 {} MB，扣在航与系统预留后余 {}／{} MB".format(
                        profile["memory_mb"], profile["disk_mb"],
                        round(max(0, mem_left)), round(max(0, disk_left)))
        if why:
            raise LaneUnavailable(why, reasons=reasons)
        record = {"task_id": task["id"], "pid": os.getpid(), "created_at": time.time(),
                  "lanes": profile["lanes"], "memory_mb": profile["memory_mb"],
                  "disk_mb": profile["disk_mb"], "exclusive": wants_exclusive,
                  "source": profile["source"]}
        items.append(record)
        _write_reservations(repo, items)
        return record
    finally:
        # ⛔ 短持锁：写完账就放，别等任务结束（否则并发被压成串行）。
        filelock.release(lock)
        _RESERVE_THREAD_LOCK.release()


def release_lane(repo, record):
    """只释放自己那张占位；短锁内重写，⛔ 不误删别人的。"""
    repo = Path(repo)
    global _RESERVE_THREAD_LOCK
    try:
        _RESERVE_THREAD_LOCK
    except NameError:
        import threading
        _RESERVE_THREAD_LOCK = threading.Lock()
    _RESERVE_THREAD_LOCK.acquire(blocking=True)
    try:
        lock = filelock.open_locked(repo / ".aurora" / RESERVATION_LOCK, blocking=True)
    except Exception:
        _RESERVE_THREAD_LOCK.release()
        raise
    try:
        items = read_reservations(repo)
        items = [x for x in items if not (x.get("task_id") == record.get("task_id")
                                          and x.get("pid") == record.get("pid"))]
        _write_reservations(repo, items)
    finally:
        filelock.release(lock)
        _RESERVE_THREAD_LOCK.release()


def _card_on_disk(repo, task_id):
    try:
        return json.loads((Path(repo) / ".aurora" / "tasks" / str(task_id) / "task.json")
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"id": str(task_id)}


class LaneUnavailable(RuntimeError):
    def __init__(self, detail, reasons=None):
        super().__init__(detail)
        self.detail = detail
        self.reasons = reasons or []


def probe(repo, record_sample=False):
    """本机此刻的容量读数。每项都带来源，读不出的进 `unknown`，⛔ 不补零。

    调度路径显式 record_sample=True 才写连续采样；GUI／status 只读，不制造历史。
    """
    sample = patrol.system_sample(repo)
    facts = {k: v for k, v in sample.items() if k not in {"processes", "schema", "at"}}
    facts["mem_total_mb"], facts["mem_total_src"] = _mem_total_mb()
    facts["running"] = running_cards(repo)
    if record_sample:
        # 先算本档再落样本：下一埭才能读到 decision_total，避免「当前支持 4」被当成已采用 4。
        decision = adaptive_decision(repo, facts)
        sample["decision_total"] = decision["total"]
        patrol.append_sample(repo, sample)
    return facts


def _instant_capacity(cap):
    """单次采样的总槽位（不含在航扣减）；只供自适应窗口使用。"""
    lanes, _ = lanes_of(dict(cap, running=[]))
    return max(1, lanes)


def adaptive_decision(repo, cap, history=None, now=None):
    """全天候自适应：升档立即，降档立即；活动未知不据此调整。"""
    now = time.time() if now is None else now
    instant = _instant_capacity(cap)
    interaction = cap.get("interaction") or {"state": "unknown"}
    # 2026-12-01 教师令：交互降档只在「本来够宽」时让出一档，⛔ 不从 2 砍到 1。
    # 理由：人一动鼠标就 2→1、一停又 1→2，GUI 航道数一轮里跳四次，观感比少开一道更糟；
    # 2 道时让 1 道给手上活已经够用，再砍等于把机器按成单航——得不偿失。
    interaction_cut = interaction.get("state") == "active" and instant >= 3
    if interaction_cut:
        instant = max(1, instant - 1)
    rows = list(patrol.read_samples(repo) if history is None else history)
    rows = [x for x in rows if isinstance(x.get("at"), (int, float))
            and now - ADAPTIVE_HISTORY_S <= x["at"] <= now + 1]
    rows.append(dict(cap, at=now, decision_total=None))
    rows = rows[-ADAPTIVE_WINDOW:]
    capacities = []
    for row in rows:
        value = _instant_capacity(dict(row, running=[]))
        if (row.get("interaction") or {}).get("state") == "active" and value >= 3:
            value = max(1, value - 1)
        capacities.append(value)
    previous = rows[-2].get("decision_total") if len(rows) > 1 else None
    if not isinstance(previous, int) or previous < 1:
        # 没有 decision_total 的旧样本不能证明当时采用了几档；首埭用当前资源，
        # 下一埭样本带 decision_total 后立即跟随当前资源调档。
        previous = instant if len(rows) == 1 else 1
    # 历史行的 decision_total 是上一档；没有该字段的旧样本只能证明「当时资源支持几档」，
    # ⛔ 不能把「当时支持 4」误读成「上一档已经是 4」，否则旧样本会伪造一次跳档。
    target = min(previous, instant)
    reasons = ["全天候自适应：不看白天／夜晚，只看实时资源与交互证据"]
    if interaction_cut:
        reasons.append("检测到用户交互活动（空闲 {:.0f}s）⇒ 让出一档".format(
            interaction.get("idle_seconds") or 0))
    elif interaction.get("state") == "active":
        reasons.append("检测到用户交互活动（空闲 {:.0f}s），但当前只有 {} 档 ⇒ 不砍（临界不跳档）".format(
            interaction.get("idle_seconds") or 0, instant))
    elif interaction.get("state") == "unknown":
        reasons.append("用户活动未知 ⇒ 不谎称无人使用，也不据此调整")
    if instant < previous:
        reasons.append("当前资源／交互比上一档紧张 ⇒ 立即降档 {}→{}".format(previous, instant))
    elif instant > previous:
        target = instant
        reasons.append("当前资源／交互支持 {} 条 ⇒ 立即升档 {}→{}".format(instant, previous, target))
    total = max(1, min(MAX_LANES, target))
    running = list(cap.get("running") or [])
    free = max(0, total - len(running))
    reasons.append("自适应总航道 {} 条 · 在航 {} 张 ⇒ 空闲 {} 条".format(
        total, len(running), free))
    return {"total": total, "free": free, "instant": instant,
            "previous": previous, "window": capacities,
            "interaction": interaction, "reasons": reasons,
            "history_samples": len(rows) - 1}


def lanes_adaptive(repo, cap=None, record_sample=True):
    """调度唯一自适应入口；记录样本后计算，下一次才能使用本次证据。"""
    cap = probe(repo, record_sample=record_sample) if cap is None else cap
    return adaptive_decision(repo, cap)


def resource_fit_count(cap, tasks):
    """当前内存与磁盘最多还能容纳几张声明任务；不扣抽象槽位，逐张扣真实需求。"""
    if not tasks:
        return 0
    mem = cap.get("mem_avail_mb")
    disk = cap.get("disk_free_mb")
    if mem is None or disk is None:
        return 0
    mem_left = mem - SYSTEM_MEM_RESERVE_MB
    disk_left = disk * DISK_HEADROOM
    count = 0
    for task in sorted(tasks, key=lambda x: resource_profile(x)["memory_mb"]):
        profile = resource_profile(task)
        if mem_left < profile["memory_mb"] or disk_left < profile["disk_mb"]:
            break
        mem_left -= profile["memory_mb"]
        disk_left -= profile["disk_mb"]
        count += 1
    return count


def active_resource_usage(repo, running):
    """在航与已占位任务的声明资源合计；未知卡按缺省保守估算。"""
    ids = set(running)
    ids.update(x.get("task_id") for x in read_reservations(repo))
    profiles = [resource_profile(_card_on_disk(repo, tid)) for tid in ids if tid]
    return {"memory_mb": sum(x["memory_mb"] for x in profiles),
            "disk_mb": sum(x["disk_mb"] for x in profiles),
            "tasks": len(profiles)}


def _resource_lanes(cap, tasks=None):
    """按任务声明的 memory/disk 需求扣减；缺省任务才用激进估算。"""
    if not tasks:
        return None, []
    mem = cap.get("mem_avail_mb")
    disk = cap.get("disk_free_mb")
    if mem is None or disk is None:
        return 1, ["任务资源预算所需读数缺失 ⇒ 保守 1 条"]
    usable_mem = mem - SYSTEM_MEM_RESERVE_MB
    usable_disk = disk * DISK_HEADROOM
    count = 0
    for task in sorted(tasks, key=lambda x: resource_profile(x)["memory_mb"]):
        profile = resource_profile(task)
        if usable_mem < profile["memory_mb"] or usable_disk < profile["disk_mb"]:
            break
        usable_mem -= profile["memory_mb"]
        usable_disk -= profile["disk_mb"]
        count += 1
    return max(1, count), ["按任务声明 memory/disk 逐个扣预算 ⇒ 可容纳 {} 张（不是一律按 {} MB）".format(count, MEM_PER_LANE_MB)]


def _lanes_round(raw):
    """把连续容量折成整档：0.45 档以上算满一档（2026-12-01 教师令）。

    为什么不是 int()：可用内存、磁盘这类读数在阈值上下抖几十 MB，floor 会让档位
    在 2↔1 之间来回摆（VA 实测：一轮里 GUI 跳了四次），运行室的观感还不如少开一道。
    口径：raw=1.5 ⇒ 2 档；raw=1.4 ⇒ 1 档；⛔ 不做全局向上取整（1.1 也给 2 道是虚报）。
    """
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 1
    if value <= 0:
        return 1
    whole = int(value)
    return max(1, whole + (1 if value - whole >= LANE_ROUND_SLACK else 0))


def lanes_of(cap, tasks=None):
    """返回**空闲航道数**与限制理由；总容量＝空闲＋在航数。

    从最宽的一档往下削，削到不能再削为止；每一刀都留理由。没有任何读数时总容量取 1 道：
    ⛔ 「不知道」不等于「随便开」。在航卡占满时返回 0，⛔ 不再用 max(1) 虚报还有一条。
    """
    reasons = []
    cores = cap.get("cores") or 0
    lanes = MAX_LANES
    reasons.append("总航道上限 {} 条（并行放大的是假设，不是算力）".format(MAX_LANES))

    if cores:
        fit = max(1, cores // 2)
        if fit < lanes:
            reasons.append("核 {} ⇒ 总航道 ≤{} 条（一条航道按两核算）".format(cores, fit))
        lanes = min(lanes, fit)

    # 负载只当**提示**，⛔ 不再当砍档主判据（2026-12-02 教师令「全批」）。
    # 现场：本机 8 核、load1 常年 20～40，全部来自常开的 Electron 应用与后台 helper，
    # 跟本件毫无关系；而本件的卡在「等远端模型回话」时**不耗本地 CPU**（引擎常驻百 MB 级）。
    # 旧口径 load ≥ 12 就砍到 1 道 ⇒ 这台机器永远只有一条道。现在：
    #   load5 ≥ 核数×5  ⇒ 1 道（真的被压垮了）
    #   load5 ≥ 核数×3  ⇒ 2 道（很挤，留两条）
    #   其余            ⇒ 不因负载砍档，交给内存/磁盘/在航数
    # 用 load5 而不是 load1：1 分钟值被一次自检抖一下就翻倍，正是档位来回跳的来源。
    load1 = cap.get("load1")
    load5 = cap.get("load5", load1)
    try:
        _cut = float(os.environ.get("AURORA_LANE_LOAD_CUT") or LANE_LOAD_CUT)
    except (TypeError, ValueError):
        _cut = LANE_LOAD_CUT
    if load5 is None:
        reasons.append("负载读不出 ⇒ 总航道按保守档 2 条")
        lanes = min(lanes, 2)
    elif cores and load5 >= cores * (_cut * 2):
        reasons.append("5 分钟负载 {:.1f} ≥ 核数 {} 的 {:.1f} 倍 ⇒ 总航道限 1 条"
                       "（机器真的被压垮，不是本件造成的也要让路）"
                       .format(load5, cores, _cut * 2))
        lanes = 1
    elif cores and load5 >= cores * _cut:
        reasons.append("5 分钟负载 {:.1f} ≥ 核数 {} 的 {:.1f} 倍 ⇒ 总航道 ≤2 条"
                       "（负载含常驻应用，只降两层，⛔ 不再一刀砍到 1）"
                       .format(load5, cores, _cut))
        lanes = min(lanes, 2)
    elif load5 is not None:
        reasons.append("5 分钟负载 {:.1f} 未触发砍档门槛（核数 {} × {:.1f}）；"
                       "负载只作提示，真正占本地资源的是 build/test"
                       .format(load5, cores or 0, _cut))

    mem = cap.get("mem_avail_mb")
    if mem is None:
        reasons.append("可用内存读不出 ⇒ 总航道按保守档 1 条")
        lanes = min(lanes, 1)
    else:
        fit = _lanes_round((mem - SYSTEM_MEM_RESERVE_MB) / MEM_PER_LANE_MB)
        if fit < 1:
            reasons.append("可用内存 {:.1f} GB，扣除系统预留 {} MB 后不足一条航道的 {} MB 预算 ⇒ 总航道限 1 条".format(mem / 1024, SYSTEM_MEM_RESERVE_MB, MEM_PER_LANE_MB))
            lanes = 1
        elif fit < lanes:
            reasons.append("可用内存 {:.1f} GB，预留系统 {} MB、每条航道按 {} MB ⇒ 总航道 ≤{} 条"
                           .format(mem / 1024, SYSTEM_MEM_RESERVE_MB, MEM_PER_LANE_MB, fit))
            lanes = min(lanes, fit)

    free = cap.get("disk_free_mb")
    if free is None:
        reasons.append("空闲盘读不出 ⇒ 总航道按保守档 1 条")
        lanes = min(lanes, 1)
    elif free < LOW_DISK_MB:
        reasons.append("空闲盘 {:.1f} GB 已低于 {} GB ⇒ 总航道限 1 条，⛔ 不赌"
                       .format(free / 1024, LOW_DISK_MB // 1024))
        lanes = 1
    else:
        fit = _lanes_round(free * DISK_HEADROOM / MIN_LANE_DISK_MB)
        if fit < lanes:
            reasons.append("空闲盘 {:.1f} GB，只用 {:.0%}、每条至少 {} MB ⇒ 总航道 ≤{} 条".format(free / 1024, DISK_HEADROOM, MIN_LANE_DISK_MB, fit))
        lanes = min(lanes, max(1, fit))

    resource_fit, resource_reasons = _resource_lanes(cap, tasks)
    if resource_fit is not None:
        lanes = min(lanes, resource_fit)
        reasons.extend(resource_reasons)
    total_lanes = max(1, lanes)
    running = cap.get("running") or []
    if running:
        free_lanes = max(0, total_lanes - len(running))
        reasons.append("总航道 {} 条，已在航 {} 张（{}）⇒ 空闲 {} 条".format(
            total_lanes, len(running), "、".join(running), free_lanes))
    else:
        free_lanes = total_lanes
        reasons.append("没有在航卡 ⇒ 空闲航道 {} 条".format(free_lanes))
    return free_lanes, reasons


def allocated_bytes(path):
    """真实落盘字节；稀疏文件用 st_blocks，⛔ 不把 Docker.raw 的逻辑上限当占用。

    POSIX st_blocks 恒以 512 字节为单位（与文件系统块大小无关）。平台没有该字段时
    回退 st_size，并在 footprint 说明里标「逻辑大小」，不伪装成已识别稀疏。
    """
    stat = Path(path).stat()
    blocks = getattr(stat, "st_blocks", None)
    if isinstance(blocks, int) and blocks >= 0:
        return blocks * 512, True
    return stat.st_size, False


def footprint_mb(repo, paths):
    """一张卡要占的盘（MB）：把它声明的坞位量一遍。返回 (mb, 说明)。

    取样有上限：`.venv`／`node_modules` 那种一眼上万文件的目录，超了标 `≥`，
    ⛔ 不拿部分读数冒充全量（宁可少算也不假装算准）。
    """
    repo = Path(repo)
    total, capped, seen = 0, False, 0
    physical_known = True
    for raw in paths or []:
        path = Path(str(raw))
        if not path.is_absolute():
            path = repo / path
        try:
            if path.is_file():
                size, physical = allocated_bytes(path)
                total += size
                physical_known = physical_known and physical
                seen += 1
                continue
            if not path.is_dir():
                continue
            for root, dirs, files in os.walk(path):
                # 版本库与依赖目录不计入「这张卡要检出的量」——它们不进 worktree 的判定范围
                dirs[:] = [d for d in dirs if d not in {".git", ".aurora"}]
                for name in files:
                    try:
                        size, physical = allocated_bytes(Path(root) / name)
                        total += size
                        physical_known = physical_known and physical
                    except OSError:
                        continue
                    seen += 1
                    if seen >= SCAN_FILE_CAP:
                        capped = True
                        break
                if capped:
                    break
        except OSError:
            continue
        if capped:
            break
    mb = total / (1024 * 1024)
    suffix = "真实块占用" if physical_known else "逻辑大小（平台无 st_blocks）"
    return mb, ("≥{:.0f} MB（{}；取样 {:d} 个文件后封顶）".format(mb, suffix, SCAN_FILE_CAP) if capped
                else "~{:.0f} MB（{}）".format(mb, suffix))


_CHECKOUT_CACHE = {}


def checkout_mb(repo, cap_files=30000):
    """一份 worktree 实际要多少盘（MB）。

    ⚠️ 这是本件最容易被自己骗过去的一处：卡上 `allowed_paths` 常只是几个文件，
    看着 1 MB，而 worktree 是**整仓检出**——2026-11-27 实测一份约 278 MB。
    稀疏检出（aurora-refit-p1 的 B 组）落地前，每张卡都得付这一份钱，所以按整仓算。
    只读、有缓存、取样封顶；读不出返回 None（⛔ 不补零）。
    """
    key = str(repo)
    if key in _CHECKOUT_CACHE:
        return _CHECKOUT_CACHE[key]
    skip = {".git", ".aurora", ".venv", "node_modules", "__pycache__",
            ".pytest_cache", ".mypy_cache", "dist", "build"}
    total, seen = 0, 0
    try:
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in files:
                try:
                    total += allocated_bytes(Path(root) / name)[0]
                except OSError:
                    continue
                seen += 1
                if seen >= cap_files:
                    break
            if seen >= cap_files:
                break
    except OSError:
        _CHECKOUT_CACHE[key] = None
        return None
    mb = total / (1024 * 1024)
    if seen >= cap_files:
        mb = max(mb, 0)
    _CHECKOUT_CACHE[key] = mb
    return mb


def history_minutes(repo, windows=20):
    """同类卡的实测耗时中位数（分钟），只当旁证。

    来源是各卡 `evidence/receipt.json` 里各阶段的 `elapsed_seconds`——那是真跑出来的数。
    ⛔ 没有历史就返回 None（「不知道」不伪装成「很快」）。
    """
    samples = []
    for path in sorted((Path(repo) / ".aurora" / "tasks").glob("*/evidence/receipt.json")):
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        seconds = 0.0
        for stage in ("implementation", "build", "test"):
            block = body.get(stage) or {}
            if isinstance(block, dict) and isinstance(block.get("elapsed_seconds"), (int, float)):
                seconds += float(block["elapsed_seconds"])
        if seconds > 0:
            samples.append(seconds / 60)
    if not samples:
        return None
    samples.sort()
    return round(samples[len(samples) // 2], 1)


def is_self_edit(task):
    """这张卡是不是在改执行器本身（改了就边改边跑，必须独航）。

    两种写法都认，但都不许宽到误伤：
      · 点到文件：`…/scripts/aurora.py`
      · 点到本 skill 的 scripts 目录：`…/天明渡Aurora/scripts`（里头就有执行器）
    ⛔ 别的 skill 的 `scripts/` 不算——那是别人的货舱，不是这艘船的机舱。
    """
    for raw in task.get("allowed_paths") or []:
        text = str(raw).replace("\\", "/").rstrip("/")
        if any(text.endswith(hint) for hint in SELF_EDIT_HINTS):
            return True
        if text.endswith(SKILL_DIR_NAME + "/scripts"):
            return True
    return False


def requires_exclusive(task):
    """独航只来自真实执行约束：改执行器或卡上显式 exclusive。

    成本上限、总超时、白名单数量都不是资源需求，⛔ 不再冒充独航理由。
    """
    return bool(resource_profile(task)["exclusive"] or is_self_edit(task))


def is_heavy(task):
    """兼容旧调用名；语义已收窄为「是否必须独航」。"""
    return requires_exclusive(task)


def plan(repo, tasks, lanes, clusters=None, footprints=None, history=None, disk_free_mb=None,
         quota=None, order=None):
    """把这一批卡排成几批。

    排法（每条都为了「别把自己压沉」这一件事）：
      1. 改执行器本身的卡 → 独占一批（它跑起来时别的卡读到的是半旧的代码）。
      2. 重卡（成本上限 ≥6／超时 ≥2h／坞位 ≥5 处）→ 独占一批：它一跑就是两小时，
         跟别人挤一条道等于让别人排队两小时。
      3. 剩下的按同坞聚簇成队：一簇一队（队内串行，本来就不该并发）。
      4. 每批最多 `lanes` 队，且这一批的盘不得超空闲盘的 `DISK_HEADROOM`；
         单队就超了 ⇒ 不进批次，进 `refused` 并说清缺多少盘。
    5. 有额度轴（quota，1.30.39）时，同一层里分高的先发：pace＝剩余 ÷ 到重置小时数。
       ⛔ 额度轴只调次序，不动航道、不动盘预算、不拦卡——拦是闸的事，排序只为「别按错顺序花完额度」。
    只出方案：⛔ 不改卡、⛔ 不改 state。
    """
    history = history if history is not None else history_minutes(repo)
    lanes = max(1, int(lanes))
    footprints = footprints if footprints is not None else {}
    by_id = {task.get("id"): task for task in tasks}
    quota = quota or {}

    # 乘潮名次（2026-12-03，`tide.py` 给）：只压**次序**，⛔ 不动任何一条既有约束
    # （独航仍独航、同坞仍串行、盘不足仍 refused）。给了就排在最前，没给的按库内次序垫底。
    tide_rank = {str(k): int(v) for k, v in (order or {}).items()}
    store_index = {str(tid): pos for pos, tid in enumerate(by_id)}

    def orank(task):
        # ⛔ 没有乘潮名次时一律返回同一个中性值：否则「按库内次序」会压过额度轴，
        # 把既有的「额度多的先发」静悄悄顶掉（2026-12-03 自检抓到的回归）。
        if not tide_rank:
            return (0, 0)
        tid = str(task.get("id"))
        if tid in tide_rank:
            return (0, tide_rank[tid])
        return (1, store_index.get(tid, 10 ** 6))

    def qscore(task):
        """这张卡的额度分；没有就 None（⛔ 不给默认分，缺数据不许编一个 0.5）。"""
        try:
            import quota as _quota
        except Exception:  # 模块没装好也不许把排批带崩
            return None
        keys = [task.get("quota_key")] + _quota.keys_of(task.get("implement_command"))
        return _quota.score_of(quota, *keys)

    def qrank(task):
        """排序键：有分的排在没分的前面，分高的再靠前（元组的第二项是负分）。"""
        got = qscore(task)
        return (1, 0.0) if got is None else (0, -float(got))

    # 一份 worktree 的固定成本（整仓检出）：卡声明再小也省不下这一份（除非稀疏检出已落地）
    baseline = checkout_mb(repo) or 0.0

    def foot(task_id):
        if task_id not in footprints:
            task = by_id.get(task_id) or {}
            declared, note = footprint_mb(repo, task.get("allowed_paths"))
            footprints[task_id] = (max(declared, baseline), note)
        return footprints[task_id][0]

    # 队：一队内串行，队与队之间可并行
    queues, solo_batches = [], []
    assigned = set()

    def take_solo(task, why):
        solo_batches.append({"cards": [task], "berth": None, "kind": "solo", "why": why})

    for cluster in (clusters or {}).get("clusters") or []:
        members = [by_id[card] for card in cluster["cards"] if card in by_id]
        # 簇里混着改执行器的卡：那张必须单飞，不能跟同坞的卡排一队
        # （它一落地，同队后一张读到的是半旧的执行器）
        keep = []
        for task in members:
            if is_self_edit(task):
                take_solo(task, "改执行器本身，必须独航（不排进同坞队）")
                assigned.add(task.get("id"))
            else:
                keep.append(task)
        # 同坞队内：额度分高的先跑，同分再按成本降序（旧规则原样保留在后面）
        keep.sort(key=lambda t: (qrank(t), -(float(t.get("cost_ceiling") or 0))))
        if keep:
            queues.append({"cards": keep, "berth": cluster["berth"], "kind": "serial"})
            assigned.update(t.get("id") for t in keep)
    for task in tasks:
        if task.get("id") in assigned:
            continue
        queue = {"cards": [task], "berth": None, "kind": "solo"}
        if is_self_edit(task):
            take_solo(task, "改执行器本身，必须独航")
        elif resource_profile(task)["exclusive"]:
            take_solo(task, "卡上显式 exclusive=true ⇒ 独航；成本与超时不参与此判定")
        else:
            queues.append(queue)
        assigned.add(task.get("id"))

    free = disk_free_mb
    if free is None:
        free = (probe(repo).get("disk_free_mb"))
    budget_mb = free * DISK_HEADROOM if free else None

    def pack(queue):
        cost = sum(float(t.get("cost_ceiling") or 0) for t in queue["cards"])
        disk = sum(foot(t.get("id")) for t in queue["cards"])
        est = None
        if history is not None:
            est = round(history * len(queue["cards"]), 1)
        return {"cards": [t.get("id") for t in queue["cards"]], "queues": 1,
                "berth": queue.get("berth"), "why": queue.get("why"),
                # 队内成员（2026-12-03 乘潮）：`cards` 是扁平清单，队内先后只能从这里读；
                # ⛔ 不是新约束，只是把本来就算好的顺序写出来，供 tide-plan.json 的 queues[] 用。
                "members": [t.get("id") for t in queue["cards"]],
                "disk_mb": round(disk, 1), "cost_cap": round(cost, 2), "est_min": est}

    batches, refused = [], []
    # 独航批先排。次序两道：改执行器本身的先走（它一落地，后面下水的卡读到的是半旧执行器，
    # 越早改完越好），其余按成本降序（重活趁机器还干净）。
    # 独航批先排：改执行器的先走（它一落地，后面下水的卡读到的是半旧执行器）——
    # 这一条是既有口径，乘潮只在其内部按名次排，⛔ 不把它顶掉。
    solo_batches.sort(key=lambda q: (0 if is_self_edit(q["cards"][0]) else 1,
                                     orank(q["cards"][0]),
                                     qrank(q["cards"][0]),
                                     -float(q["cards"][0].get("cost_ceiling") or 0)))
    for queue in solo_batches:
        entry = pack(queue)
        entry["kind"] = "solo"
        entry.setdefault("queue_members", [entry["cards"]])
        if budget_mb is not None and entry["disk_mb"] > budget_mb:
            refused.append({"id": entry["cards"][0],
                            "why": "单独一张就要 {:.0f} MB，超过可用盘预算 {:.0f} MB（空闲盘 {:.0%}）"
                                   .format(entry["disk_mb"], budget_mb, DISK_HEADROOM)})
            continue
        batches.append(entry)

    # 剩下的装船：长的先装，避免最后一批拖尾
    queues.sort(key=lambda q: (min((orank(t) for t in q["cards"]), default=(1, 10 ** 6)),
                               min((qrank(t) for t in q["cards"]), default=-1.0),
                               -sum(float(t.get("cost_ceiling") or 0) for t in q["cards"])))
    current = []
    for queue in queues:
        trial = current + [queue]
        entry_disk = sum(foot(t.get("id")) for q in trial for t in q["cards"])
        over_lanes = len(trial) > lanes
        over_disk = budget_mb is not None and entry_disk > budget_mb and current
        if over_lanes or over_disk:
            if current:
                batches.append(_merge(current, pack))
            current = [queue]
        else:
            current = trial
    if current:
        batches.append(_merge(current, pack))

    # 单队一批仍超盘预算：不是「挤一挤」能解决的，直接不进批次并说清缺多少
    kept = []
    for entry in batches:
        if budget_mb is not None and entry["disk_mb"] > budget_mb and entry["queues"] == 1:
            refused.append({"id": entry["cards"][0],
                            "why": "单独一张就要 ~{:.0f} MB，超过可用盘预算 {:.0f} MB"
                                   "（空闲盘 {:.0%}）——先 clean 旧 worktree 再发"
                                   .format(entry["disk_mb"], budget_mb, DISK_HEADROOM)})
            continue
        kept.append(entry)
    batches = kept

    for index, entry in enumerate(batches, 1):
        entry["index"] = index
    return {
        "lanes": lanes,
        "batches": batches,
        "refused": refused,
        "unknown_footprint": [card for card, (mb, note) in footprints.items() if note.startswith("≥")],
        "history_min": history,
        "disk_budget_mb": budget_mb,
        "checkout_mb": round(baseline, 1),
        "total": len(tasks),
    }


def _merge(queues, pack):
    """把几条队并成一批（同一批内各队并行）。"""
    cards = [card for queue in queues for card in queue["cards"]]
    return {
        "cards": [t.get("id") for t in cards],
        "queues": len(queues),
        # 队内成员清单（乘潮用）：⛔ 不是新约束，只是把各队成员原样列出来
        "queue_members": [pack(q)["members"] for q in queues],
        "berth": "、".join(filter(None, (q.get("berth") for q in queues))) or None,
        "why": None,
        "disk_mb": round(sum(pack(q)["disk_mb"] for q in queues), 1),
        "cost_cap": round(sum(pack(q)["cost_cap"] for q in queues), 2),
        "est_min": None if any(pack(q)["est_min"] is None for q in queues)
        else round(max(pack(q)["est_min"] or 0 for q in queues), 1),
        "kind": "packed",
        "serial": [q["cards"][0].get("id") for q in queues if len(q["cards"]) > 1],
    }


def lane_board(repo, cap=None):
    """GUI／CLI 共用的航道账：灰＝策略限流，橙＝航卡占用，虚线＝空闲。

    这是调度槽位，不是物理 CPU 监控。超载不缩点，另记 over_capacity。
    """
    cap = cap or probe(repo)
    free, reasons = lanes_of(cap)
    running = list(cap.get("running") or [])
    total = free + len(running)
    reservations = read_reservations(repo)
    pending_reservations = [x for x in reservations if x.get("task_id") not in running]
    reserved_lanes = sum(int(x.get("lanes") or 1) for x in pending_reservations)
    free = max(0, free - reserved_lanes)
    total = max(total, len(running) + reserved_lanes + free)
    dots = []
    for tid in running:
        card = _card_on_disk(repo, tid)
        profile = resource_profile(card)
        exclusive = requires_exclusive(card)
        dots.append({"kind": "active", "task_id": tid, "lanes": profile["lanes"],
                     "exclusive": exclusive,
                     "title": "{} · 在航 · {} 条航道{}".format(
                         tid, profile["lanes"], " · 独航" if exclusive else "")})
    for item in pending_reservations:
        dots.append({"kind": "reserved", "task_id": item["task_id"],
                     "lanes": int(item.get("lanes") or 1),
                     "exclusive": bool(item.get("exclusive")),
                     "title": "{} · 已占位，等待推进".format(item["task_id"])})
    dots.extend({"kind": "free", "title": "空闲航道 · 可立即调度"} for _ in range(free))
    dots.extend({"kind": "limited", "title": "本机策略限流 · 不是某个外部 PID 的实测占用"}
                for _ in range(max(0, MAX_LANES - len(dots))))
    pending = []
    for path in sorted((Path(repo) / ".aurora" / "tasks").glob("*/task.json")):
        try:
            card = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if card.get("state") == "pending":
            pending.append(card.get("id") or path.parent.name)
    return {"limit": MAX_LANES, "capacity": total, "free": free,
            "active": len(running), "reserved": len(pending_reservations),
            "limited": max(0, MAX_LANES - total),
            "over_capacity": max(0, len(running) + reserved_lanes - total),
            "pending": pending, "dots": dots, "reasons": reasons,
            "unknown": cap.get("unknown") or [],
            "note": "调度槽位估算，不是物理 CPU 监控；灰点不指向特定外部进程"}


def render(cap, plan, lanes, reasons):
    """人读的容量与批次摘要（⛔ 不进 --json 的真值栏，只出给人看）。"""
    lines = ["—— 船坞容量（本机此刻）——"]
    bits = ["核 {}".format(cap.get("cores") or "?"),
            "负载 {}".format("{:.1f}".format(cap["load1"]) if cap.get("load1") is not None
                            else "读不出"),
            "可用内存 {}".format("{:.1f} GB".format(cap["mem_avail_mb"] / 1024)
                              if cap.get("mem_avail_mb") else "读不出"),
            "空闲盘 {}".format("{:.1f} GB".format(cap["disk_free_mb"] / 1024)
                             if cap.get("disk_free_mb") else "读不出")]
    lines.append("  " + " · ".join(bits))
    running = cap.get("running") or []
    lines.append("  在航 {} 张{}".format(len(running), "（{}）".format("、".join(running)) if running else ""))
    lines.append("  ⇒ 总航道 {} 条 · 已占用 {} 条 · 空闲 {} 条".format(
        lanes + len(running), len(running), lanes))
    if lanes == 0:
        lines.append("     航道已满：新卡应排队等在航卡收航；⛔ 不把总容量 1 条误读成还能再发 1 张")
    for reason in reasons:
        lines.append("     · " + reason)
    if cap.get("unknown"):
        lines.append("  读不出：{}（按保守档算，⛔ 不当成充裕）".format("、".join(cap["unknown"])))

    lines.append("")
    lines.append("—— 批次（{} 张卡分 {} 批）——".format(plan["total"], len(plan["batches"])))
    for batch in plan["batches"]:
        head = "  第 {} 批（{} 队）：{}".format(batch["index"], batch["queues"], "、".join(batch["cards"]))
        lines.append(head)
        tail = "      盘 {}　成本上限 {}".format(
            "{:.0f} MB".format(batch["disk_mb"]), batch["cost_cap"])
        if plan.get("checkout_mb"):
            tail += "（整仓检出约 {:.0f} MB／卡）".format(plan["checkout_mb"])
        if batch.get("est_min"):
            tail += "　估时 {} 分".format(batch["est_min"])
        lines.append(tail)
        if batch.get("why"):
            lines.append("      " + batch["why"])
        if batch.get("serial"):
            lines.append("      队内串行（同坞）：" + "、".join(batch["serial"]))
    for item in plan["refused"]:
        lines.append("  ✗ {} 不进批次：{}".format(item["id"], item["why"]))
    if plan.get("history_min") is None:
        lines.append("  （没有历史耗时样本，估时一栏空着——⛔ 不编一个数）")
    return lines


def summary(repo, tasks, lanes=None, clusters=None):
    """一步到位：探容量 → 定航道 → 排批次。给预检与并行器共用。"""
    cap = probe(repo)
    lanes, reasons = (lanes, ["显式指定 {} 道".format(lanes)]) if lanes else lanes_of(cap)
    result = plan(repo, tasks, lanes, clusters=clusters)
    return cap, lanes, reasons, result


if __name__ == "__main__":  # 手边一看：python3 scripts/aurora_capacity.py --repo .
    import argparse
    parser = argparse.ArgumentParser(description="看本机容量与批次建议（只读）")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--lanes", type=int, default=None)
    args = parser.parse_args()
    root = Path(args.repo).resolve()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import aurora as _core  # 卡集只认一份口径：索引 ∪ 盘上（⛔ 别在这里另写一份读法）
    pending = [card for card in _core.load_all_cards(root)
               if _core.state_of(root, card["id"]) == "pending"]
    try:
        import aurora_parallel as par
        clusters = par.berth_clusters(pending)
    except Exception as exc:
        clusters = {}
        print("同坞这轮没扫：{}".format(exc), file=sys.stderr)
    cap, lanes, reasons, result = summary(root, pending, lanes=args.lanes, clusters=clusters)
    print("\n".join(render(cap, result, lanes, reasons)))
