#!/usr/bin/env python3
"""天明渡并行调度器（甲方案 2026-11-23）。

只做四件事：挑卡、派单前报同坞、按并发数起子进程、汇总结果。
⛔ 不产生任何裁决：ready 仍由 aurora.py 的固定代码路径给出；本文件只读 state 汇总。
⛔ 不碰 commit：并行只到 ready_to_commit，提交仍逐卡人工。
同坞（2026-11-27）：两卡都声明要动同一处就报一行，⛔ 只预警、不改批次。
成本（D1，2026-11-24）：⛔ 不再把「cost=0」当「成本闸开着」——每张卡自己声明 cost_ceiling，
子进程按它**逐轮**挡；卡没写上限（缺失或非正数）＝这张卡不成立，本件拒启（exit 3）。

用法：
  python3 scripts/aurora_parallel.py --repo . --jobs 2
  python3 scripts/aurora_parallel.py --repo . --jobs 2 --budget 3.0
  python3 scripts/aurora_parallel.py --repo . --jobs 2 --tasks a,b
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
AURORA = HERE / "aurora.py"
MAX_JOBS = 4
PRINT_LOCK = threading.Lock()
BUFFER = None  # as-given 静默用的输出缓冲；None = 直出


def load_store(repo):
    """卡集：索引 ∪ 盘上（2026-11-27）。⛔ 只信索引会静默漏卡（索引曾掉过三张，见 aurora.cards_on_disk）。"""
    path = repo / ".aurora" / "tasks.json"
    tasks = []
    if path.exists():
        body = json.loads(path.read_text(encoding="utf-8")).get("tasks")
        if not isinstance(body, list):
            raise ValueError("task file must contain a tasks list")
        tasks = body
    elif not (repo / ".aurora" / "tasks").exists():
        raise FileNotFoundError(f"task file not found: {path}")
    by_id = {t.get("id"): t for t in tasks if isinstance(t, dict) and t.get("id")}
    for record_path in sorted((repo / ".aurora" / "tasks").glob("*/task.json")):
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and record.get("id"):
            by_id.setdefault(str(record["id"]), record)
    return list(by_id.values())


def state_of(repo, task_id):
    path = repo / ".aurora" / "tasks" / task_id / "task.json"
    if not path.exists():
        return "pending"
    return json.loads(path.read_text(encoding="utf-8")).get("state", "pending")


def blocked_of(repo, task_id):
    """这张卡是被哪条闸拦下的（⛔ 没有就当没拦）。"""
    path = repo / ".aurora" / "tasks" / task_id / "evidence" / "receipt.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("blocked_reason")
    except (json.JSONDecodeError, ValueError, OSError):
        return None


def ceiling_of(task):
    """这张卡声明的成本上限；⛔ 缺了／不是正数＝没有上限（= 成本闸一直开着）。"""
    ceiling = task.get("cost_ceiling")
    if isinstance(ceiling, bool) or not isinstance(ceiling, (int, float)) or ceiling <= 0:
        return None
    return float(ceiling)


def emit(line):
    # as-given 的「合理即静默」：先攒着，等违逆查完再决定是原样倒出还是只留一行摘要。
    # ⛔ 不是丢日志：不合理时一条都不少，照原序全部倒出。
    if BUFFER is not None:
        BUFFER.append(line)
        return
    with PRINT_LOCK:
        print(line, flush=True)


def flush_buffer():
    """把攒下的行原样倒出（⛔ 不改字、不排序）。"""
    global BUFFER
    lines, BUFFER = BUFFER or [], None
    for line in lines:
        with PRINT_LOCK:
            print(line, flush=True)


def card_label(repo, task_id):
    """并行输出只加航次显示前缀；派单参数仍用原始 task id。"""
    sys.path.insert(0, str(HERE))
    import aurora as _core
    return _core.task_label(repo / _core.DEFAULT_STORE / "tasks" / task_id, task_id)


def _berth(raw):
    """把一个声明路径归一成坞位：去空白、`\\` 换 `/`、去 `./`、去尾部 `/`。"""
    text = str(raw or "").strip().replace("\\", "/")
    if text.startswith("./"):
        text = text[2:]
    return text.rstrip("/") or None


# ── 只追加账本（2026-12-02 教师令「反哺报账导致无法并发」）────────────────────
# 现场：31 张卡把 `反哺报账台账.md` 写进 allowed_paths（它是《反哺联动》要求的
# 「报账四件」落盘位，只追加、不改历史行）。于是 35 张卡被**一个文件**串成同一簇，
# 全库只剩 1 个聚簇——并发被一份共享账本堵死。
#
# 判据：这类文件是**共享追加账**，不是「同一处地盘」。两张卡都往同一本账里各写一行，
# 不构成「改同一批业务文件」的冲突；而把它们排成串行，代价是整批船全等。
# ⇒ 它们**不算坞位**（不参与撞坞聚簇），但**仍必须在 allowed_paths 里**
#    （白名单照旧逐路径查，⛔ 不是放开边界）。
#
# 怎么认：文件名以这些后缀结尾，且位于仓根（共享账本都在根上，不在某个业务目录里）。
# ⛔ 不用「路径里有『台账』二字」这种模糊判据——那会把业务目录里的真账本也豁免掉。
SHARED_APPEND_LEDGERS = ("反哺报账台账.md",)

# ── 只追加的变更记录（2026-12-02 同批）──────────────────────────────────
# `CHANGELOG.md` 与台账同构：**只在顶部加一节，不改历史行**。实测 8 张卡都声明
# `skills/天明渡Aurora/CHANGELOG.md`（171 个 `##` 段），它们是「各自记一笔自己的变更」，
# 不是「同时改同一段正文」。旧口径把它们排成一队，并发又被堵一层。
# ⇒ 同样不算坞位；仍在 allowed_paths 里，白名单照旧查。
# ⚠️ 只豁免**变更记录类**文件名：`README.md`／`SKILL.md` 不在此列——那两份是正本，
#    两张卡同时改同一段会真冲突，必须串行。
SHARED_APPEND_NAMES = ("CHANGELOG.md", "CHANGELOG.en.md")


def is_shared_append_ledger(path):
    """这条声明路径是不是「只追加共享账」（不占坞位，但仍受白名单约束）。"""
    text = str(path or "").strip().replace("\\", "/")
    if not text:
        return False
    name = text.rsplit("/", 1)[-1]
    return name in SHARED_APPEND_LEDGERS or name in SHARED_APPEND_NAMES


def berths_of(task):
    """这张卡声明要动的坞位（就是它自己的 `allowed_paths`，去掉只追加共享账本）。

    ⛔ 不从标题／描述里抽词猜路径：那类分词判冲突误报率不可控，而且卡上没那句话时
       它会静默返回空——空又被读成「没冲突」（禅院塔 §2.341 缺席式断言在空域上恒真）。
       只认卡上已经声明的字段；读不出来就返回 None（说不清），⛔ 不回落到「空」。

    2026-12-02：`反哺报账台账.md` 这类**只追加共享账本**不算坞位——31 张卡都写它，
    旧口径把 35 张卡串成一簇，并发被一份账本堵死。它们仍在 allowed_paths 里，
    白名单照旧逐路径查（见 `is_shared_append_ledger`）。
    """
    paths = task.get("allowed_paths")
    if not isinstance(paths, list):
        return None
    berths = [b for b in (_berth(item) for item in paths)
              if b and not is_shared_append_ledger(b)]
    return berths or None


def _same_berth(left, right):
    """同一坞位，或一方套在另一方里（`src/` 与 `src/search/` 算撞：后者的改动落在前者下）。

    2026-12-02 改（教师令「反哺报账导致无法并发」）：**目录级坞位不再与目录下的具体文件算撞**。

    现场：35 张反哺卡都写 `skills/禅院塔Zojuta/references/`（整目录），而另一些卡写
    `references/某个文件.md`。旧口径下「目录裹住文件」一律算撞 ⇒ 35 张卡被串成一簇，
    全库只剩 1 个聚簇，并发被堵死。

    为什么旧口径在这里是错的：**写整目录 ≠ 要改目录里每一个文件**。反哺卡的意思是
    「我可能往这个目录里添／改某几份」，两张卡往同一个目录里各加自己的文件，
    并不冲突；真正冲突的是**同一份文件**被两张卡改。

    新口径（三档）：
      ① 完全相同 ⇒ 撞（两边都点名同一个文件／同一个目录）
      ② 两边都是目录，且一方套在另一方里 ⇒ 撞（`references/` 与 `references/sub/`）
      ③ 一边是目录、一边是目录里的文件 ⇒ **不算撞**（写整目录不占目录下每份文件）
    ⛔ 不把 ③ 读成「没冲突」：它仍是「可能撞」，由 `berth_overlaps` 单独归一类预警。
    """
    if left == right:
        return True
    left_nested = left.startswith(right + "/")
    right_nested = right.startswith(left + "/")
    if not (left_nested or right_nested):
        return False
    # 嵌套时：只有「两边都是目录」才算撞；目录 vs 文件不算
    # ⚠️ 子目录也算目录（`references/` 与 `references/sub/` 必须撞——后者整块落在前者里）
    return _is_dir_berth(left) and _is_dir_berth(right)


def _is_dir_berth(berth):
    """这条坞位是不是一个**目录**（而不是具体文件）。

    三把尺，任一成立即算目录：
      ① 声明形态以 `/` 结尾（卡上写 `references/` 就是「整目录」意图）；
      ② 磁盘上确实是目录；
      ③ 路径最后一段**没有文件后缀**（`references/sub` 这种）。

    为什么要 ③：子目录可能尚未创建（新目录还没种 `.gitkeep`），
    只看磁盘会把「目录 vs 子目录」误判成「目录 vs 文件」⇒ 该撞的不撞。
    ⛔ 不靠猜内容：只看最后一段有没有 `.xxx` 形态的后缀。
    """
    text = str(berth or "").strip()
    if not text:
        return False
    if text.endswith("/"):
        return True
    try:
        if Path(text).is_dir():
            return True
    except OSError:
        pass
    last = text.rsplit("/", 1)[-1]
    # 有后缀（`.` 后面还有字符）⇒ 当文件；无后缀 ⇒ 当目录
    return "." not in last.lstrip(".")


def _nests(xs, ys):
    """`xs` 里每一条坞位都落在 `ys` 某一条里（整组被裹住）。

    口径是**有向**的：相等，或 `x` 在 `y/` 之下。⛔ 不用 `_same_berth` 那种双向包含——
    双向都算会让「同一处」与「借一角」分不开（2026-11-30 实测自测即踩）。空组恒 False——
    ⛔ 空列表不许被读成「都落在里面」（禅院塔 §2.341 缺席式断言在空域上恒真）。
    """
    if not xs or not ys:
        return False
    return all(any(x == y or x.startswith(y + "/") for y in ys) for x in xs)


def berth_overlaps(selected):
    """派单前的同坞预警：哪两张卡都声明要动同一处。

    三态分开记，⛔ 不把「没扫到」当成「没冲突」（禅院塔 §2.386 零条目不算通过）：
      scanned   —— 真看过几张卡；`scanned=0` 与 `conflicts=0` 不是一回事
      conflicts —— `(甲, 乙, 坞位)`，一对卡只报一处（首个命中）
      unknown   —— `allowed_paths` 读不出的卡；⛔ 不进「无冲突」那一栏

    只出预警：不改批次、不改 `stage`、不改 `state`、不进裁决。
    要真串行就卡上显式写 `resource_group`（那是运行时锁），这条只是让人先看见。
    """
    berths, unknown = {}, []
    for task in selected:
        paths = berths_of(task)
        if paths is None:
            unknown.append(task.get("id"))
            continue
        berths[task.get("id")] = paths
    conflicts = []
    ids = list(berths)
    for index, left in enumerate(ids):
        for right in ids[index + 1:]:
            hit = next(
                (a if len(a) >= len(b) else b
                 for a in berths[left] for b in berths[right] if _same_berth(a, b)),
                None,
            )
            if hit:
                conflicts.append((left, right, hit))
    return {"scanned": len(berths), "conflicts": conflicts, "unknown": unknown}


def _union_find_components(ids, edges):
    """把两两撞坞的边并成连通分量。嵌套坞位（`src/` 裹住 `src/search/`）因此自然归成一簇。"""
    parent = {item: item for item in ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for left, right in edges:
        a, b = find(left), find(right)
        if a != b:
            parent[a] = b
    groups = {}
    for item in ids:
        groups.setdefault(find(item), []).append(item)
    return [members for members in groups.values() if len(members) > 1]


def _coverage(candidate, path_lists):
    """有多少张卡的坞位与 candidate 同一处（含嵌套）。用来给一簇挑最像「那一处」的名字。"""
    return sum(1 for paths in path_lists if any(_same_berth(candidate, item) for item in paths))


def _acceptance_fp(task):
    """卡上「判什么算过」的指纹（借 aurora.py 那一份，⛔ 不在这里另算一份）。"""
    try:
        sys.path.insert(0, str(HERE))
        import aurora as _core
    except Exception as exc:
        return None, "aurora.py 读不进来：{}".format(exc)
    try:
        return _core.acceptance_fingerprint(task), ""
    except Exception as exc:
        return None, "指纹算不出来：{}".format(exc)


def berth_clusters(selected, overlaps=None, file_level_only=False):
    """把撞坞按「处」聚成簇（1.30.7）。

    为什么：13 张卡里 12 张都声明同一个文件时，两两清单是 66 行——同一个问题被报 66 次，
    报一次就够了。聚簇只改**报告的形状**：⛔ 不改批次、⛔ 不改裁决、⛔ 不改卡。
    一簇里给出三段人可执行的东西（都只是建议，本件一条都不替人做）：
      group  —— 可粘贴的 `resource_group`（同簇各卡写同一段字符串 ⇒ 运行时串行）
      merges —— 「疑似同一件事」候选：同簇内 acceptance 指纹相同且真撞同一处（并卡由人定）
    单卡簇不出现（没有撞坞就没有簇）；unknown 仍单列，⛔ 不当「没冲突」。

    `file_level_only=True`（2026-12-02 加）：**只按文件级坞位建冲突图**。
    为什么要这个模式：整簇是「目录级坞位」连出来的，而目录级只是「可能碰」——
    18 张反哺卡都写同一个 `references/`，它们被串成一簇；但簇里真正会改同一份文件的
    只有 8 张（`SKILL.md` 5 张、`README.md` 3 张）。按整簇串行 ⇒ 39 张全排一队；
    按文件级串行 ⇒ 只有那 8 张需要排队，其余 31 张可并行。
    """
    hit = overlaps if overlaps is not None else berth_overlaps(selected)
    conflicts = hit.get("conflicts") or []
    by_id = {task.get("id"): task for task in selected}
    if file_level_only:
        # 只保留「文件级坞位」的冲突边；目录级边全丢掉（它们只预警）。
        #
        # ⚠️ 2026-12-02 实测踩到：`berth_overlaps` 每对卡**只记首个命中**，而它按
        # `allowed_paths` 顺序扫——若卡先写目录、后写文件，记下的就是目录边，
        # 文件级边被盖住 ⇒ `file_level_only` 把真冲突也剔了（12 张同文件被拆成 0 簇）。
        # 修法：不靠那份「首个命中」的边，**自己按文件级坞位重建**。
        file_paths = {}
        for task in selected:
            paths = berths_of(task)
            if paths is None:
                continue
            file_paths[task.get("id")] = [b for b in paths
                                          if not _is_dir_berth(b)
                                          and not is_shared_append_ledger(b)]
        conflicts = []
        ids = list(file_paths)
        for index, left in enumerate(ids):
            for right in ids[index + 1:]:
                hit_path = next((a if len(a) >= len(b) else b
                                 for a in file_paths[left] for b in file_paths[right]
                                 if _same_berth(a, b)), None)
                if hit_path:
                    conflicts.append((left, right, hit_path))
    components = _union_find_components(list(by_id), [(a, b) for a, b, _ in conflicts])
    clusters = []
    for members in components:
        # 2026-12-02：`file_level_only` 下簇标签也必须取**文件级**坞位——
        # 否则标签会印成 `references/`（目录），而实际串行理由是 `SKILL.md`，
        # 读的人会以为「又因为目录排队了」。
        if file_level_only:
            path_lists = [[b for b in (berths_of(by_id[item]) or [])
                           if not _is_dir_berth(b) and not is_shared_append_ledger(b)]
                          for item in members]
        else:
            path_lists = [berths_of(by_id[item]) or [] for item in members]
        candidates = sorted({berth for paths in path_lists for berth in paths})
        # 覆盖数相同就取更长的那一处：12 张卡既声明了目录也声明了目录里的那个文件时，
        # 「那个文件」才是人真正要看的名字（`src/` 与 `src/search/` 同覆盖时也取更具体的一处）。
        berth = max(candidates, key=lambda item: (_coverage(item, path_lists), len(item), item)) if candidates else "?"
        cards = sorted(str(item) for item in members)
        pairs = sum(1 for left, right, _ in conflicts if left in members and right in members)
        merges, merge_error = [], ""
        fps = {}
        for item in members:
            fp, error = _acceptance_fp(by_id[item])
            if error:
                merge_error = error
                break
            fps.setdefault(fp, []).append(str(item))
        if not merge_error:
            for fp, group in fps.items():
                if len(group) < 2:
                    continue
                shared = any(
                    _same_berth(a, b)
                    for one in group for other in group if one != other
                    for a in (berths_of(by_id[one]) or []) for b in (berths_of(by_id[other]) or [])
                )
                if shared:
                    merges.append(sorted(group))
        clusters.append({
            "berth": berth,
            "cards": cards,
            "pairs": pairs,
            "group": "berth-" + hashlib.sha1(berth.encode("utf-8")).hexdigest()[:8],
            "merges": merges,
            "merge_error": merge_error,
        })
    clusters.sort(key=lambda item: (-len(item["cards"]), item["berth"]))
    return {
        "scanned": int(hit.get("scanned") or 0),
        "clusters": clusters,
        "pairs": len(conflicts),
        "conflicts": conflicts,
        "unknown": hit.get("unknown") or [],
    }


def tide_wait_decide(lanes_out, force_all=False, running=None):
    """航道为零时的收场（2026-12-03）：返回 (exit_code, message)；exit_code 为 None 表示照常发船。

    ⛔ 不许带着 0 起线程池（实测 ValueError 直接崩），也不许按点名硬发把占位踩乱。
    """
    if lanes_out and lanes_out > 0:
        return None, ""
    if force_all:
        return None, ("⚠️ --force-all：航道为 0（在航卡占满）仍按一条航道硬发——"
                      "子进程会互相抢占位，出事自己担")
    who = "、".join(running or []) or "在航卡"
    return 0, "航道已满，排队等待下一潮，等 " + who + " 收航；本轮一张都不发（⛔ 不是失败）"


def worker(repo, task, group_locks, results):
    group = task.get("resource_group")
    label = card_label(repo, task["id"])
    started = time.time()
    lock = group_locks.get(group) if group else None
    if lock is not None:
        emit(f"[{label}] waiting on resource_group={group}")
        lock.acquire()
    try:
        # ⛔ 不传 `--cost 0`：那等于把「不知道花了多少」写成「花了 0」（规则 16：未知成本不伪装成零）。
        #    成本闸现在由子进程自己按**卡上的 cost_ceiling 逐轮**挡（D1）：并行器传不传 0 都不影响它。
        child_env = dict(os.environ)
        child_env["AURORA_VIEW"] = "0"  # 父调度器只开一页；子进程不各自弹窗。
        # 父排批已经按本机容量算过航道；子进程若再按同一台机器重探，会把父放行的卡
        # 又拒掉（高负载时 lanes_of 只给 1 条 ⇒ 两张卡被压成串行）。把总航道传下去。
        if getattr(worker, "lane_budget", None) is not None:
            child_env["AURORA_LANE_BUDGET"] = str(worker.lane_budget)
        if getattr(worker, "force_all", False):
            child_env["AURORA_FORCE_ALL"] = "1"
        proc = subprocess.Popen(
            [sys.executable, str(AURORA), "--repo", str(repo), "run", "--task", task["id"]],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=child_env,
        )
        for line in proc.stdout:
            emit(f"[{label}] {line.rstrip()}")
        code = proc.wait()
        # 完成通报只进公开航务板；state 仍由子进程固定裁决路径写。
        import coordination
        final_state = state_of(repo, task["id"])
        coordination.post(repo, task["id"], ["coordinator", "@all"], "completed",
                          "航次结束：{}；exit={}".format(final_state, code), task_id=task["id"],
                          evidence_refs=[".aurora/tasks/{}/evidence/receipt.json".format(task["id"])])
    finally:
        if lock is not None:
            lock.release()
    results[task["id"]] = {"exit": code, "elapsed": round(time.time() - started, 1)}
    return code


def main():
    parser = argparse.ArgumentParser(description="Aurora parallel dispatcher (pending tasks only)")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--jobs", type=int, default=None,
                        help="显式指定航道数（默认按本机现状算：核／负载／可用内存／空闲盘／在航卡）")
    parser.add_argument("--budget", type=float, default=None,
                        help="本次总预算上限；只做『上限之和』预检，不是真实计量")
    parser.add_argument("--tasks", default=None, help="逗号分隔的 task id，缺省=全部 pending")
    parser.add_argument("--plan-only", dest="plan_only", action="store_true",
                        help="只印容量与批次建议，不发船（⛔ 只读）")
    parser.add_argument("--batch", type=int, default=None, help="只发第 N 批（按计划编号）")
    parser.add_argument("--next", action="store_true", help="发下一批还没发过的（= 计划里的第一批待发）")
    parser.add_argument("--force-all", dest="force_all", action="store_true",
                        help="强制一次发全部：无视航道与分批（用户明确要求时才用；会警告）")
    parser.add_argument("--no-auto-serial", dest="no_auto_serial", action="store_true",
                        help="关掉「撞同一处的卡自动串行」（默认开；只在本进程内分组，⛔ 不写回卡）")
    parser.add_argument("--verbose", action="store_true",
                        help="撞坞另印旧的两两清单（默认只按处聚簇；⛔ 两者都不改批次）")
    parser.add_argument("--no-view", action="store_true",
                        help="本次不自动打开只读航海日志 GUI（等价于 AURORA_VIEW=0）")
    parser.add_argument("--watch", action="store_true",
                        help="持续自适应调度：每批后重采样，自动续发下一批；只到 ready，不 commit")
    parser.add_argument("--interval", type=float, default=30.0,
                        help="--watch 的批次间隔秒数（默认 30，最小 5）")
    parser.add_argument("--max-batches", type=int, default=0,
                        help="--watch 最多发几批；0=直到没有 pending")
    parser.add_argument("--order", choices=("auto", "as-given", "mixed"), default="auto",
                        help="乘潮排序：auto=按依赖与容量自动排（默认）；"
                             "as-given=照你给的顺序并逐条查合理性（合理静默、不合理一条软提醒）；"
                             "mixed=已给段保序、其余自动补排")
    parser.add_argument("--tide-json", dest="tide_json", default=None,
                        help="乘潮方案落盘位置（缺省 .aurora/tide-plan.json）")
    args = parser.parse_args()
    global BUFFER
    if args.order == "as-given":
        BUFFER = []  # 合理即静默：先攒着，查完再决定倒不倒
    if args.watch:
        if args.interval < 5:
            parser.error("--interval 至少 5 秒")
        if args.max_batches < 0:
            parser.error("--max-batches 不能为负")
        # 持续调度自己逐批循环；单埭仍走下面的既有裁决与发船路径。
        args.next = True

    repo = Path(args.repo).resolve()
    try:
        tasks = load_store(repo)
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.tasks:
        wanted = [item.strip() for item in args.tasks.split(",") if item.strip()]
        unknown = [item for item in wanted if item not in {t["id"] for t in tasks}]
        if unknown:
            print("unknown task: " + ", ".join(unknown), file=sys.stderr)
            return 2
        # 点名就按**用户写的次序**取卡（乘潮的 as-given 要拿这个顺序当输入；
        # 旧写法按库内次序重排，用户给的先后等于被悄悄抹掉）
        by_id_store = {t["id"]: t for t in tasks}
        candidates = [by_id_store[item] for item in wanted]
    else:
        candidates = list(tasks)

    # 硬边成环是卡面配置错误：与在航、等待无关，先拒发（2026-12-03 乘潮）。
    # ⛔ 不因为「反正它们会被 waiting 挡掉」就把环静默吞了——环会让人以为依赖已经安排好。
    try:
        import tide as _tide_early
        _cycle = _tide_early.find_cycle(_tide_early.build_edges(candidates))
    except Exception:
        _cycle = None
    if _cycle:
        emit("乘潮：硬边成环 " + " → ".join(_cycle) + "；⛔ 不发船（先改卡上的 depends_on）")
        flush_buffer()
        return 2

    selected, skipped = [], []
    import coordination
    dependency_state = coordination.waiting_report(repo, tasks)
    blocked_dependents = {x["dependent"] for x in dependency_state["waiting"] + dependency_state["unresolved"]}
    for task in candidates:
        state = state_of(repo, task["id"])
        if state == "pending" and task["id"] in blocked_dependents:
            # 显式依赖未满足 ⇒ waiting，不占航道、不烧模型；满足后由巡狩恢复 pending。
            current = json.loads((repo / ".aurora" / "tasks" / task["id"] / "task.json").read_text(
                encoding="utf-8")) if (repo / ".aurora" / "tasks" / task["id"] / "task.json").exists() else dict(task)
            import aurora as _core
            _core.save_task(repo, current, "waiting")
            coordination.post(repo, "coordinator", [task["id"]], "blocked",
                              "显式依赖未满足，进入 waiting；满足后自动唤醒", task_id=task["id"])
            skipped.append((task["id"], "waiting"))
        elif state == "pending" and task.get("implementer") == "host":
            # 2026-12-04：implementer: host 的卡要人等在那儿写代码，水手席不上场。
            # 以前只提示不跳过 ⇒ `--next` 挑中它就等于空转一批（实测 12 秒停）。
            # 这类卡不进并行计划：它们不是「跑得慢」，是「等不到人就不动」。
            skipped.append((task["id"], "host_implement"))
        elif state == "pending":
            selected.append(task)
        else:
            skipped.append((task["id"], state))

    for task_id, state in skipped:
        if state == "host_implement":
            emit(f"[{card_label(repo, task_id)}] skip: 声明 implementer=host"
                 "（要人等在那儿写代码，水手席不上场；⛔ 不是卡坏了）")
        else:
            emit(f"[{card_label(repo, task_id)}] skip: state={state}（只有 pending 可进 run）")

    if not selected:
        emit("nothing to run")
        return 0

    # —— 船坞容量与批次（1.30.16）——
    # 用户说「全部开航」时，默认**不是**把 pending 全压下去，而是先问本机此刻能吃几条航道，
    # 再按批发。强制要全发得明写 --force-all（用户明确要求时才用）。
    sys.path.insert(0, str(HERE))
    try:
        import aurora_capacity as capacity
        have_capacity = True
    except Exception as exc:  # 算不出来就退回老行为，但要出声
        have_capacity = False
        emit(f"容量这轮没算：{exc}（⛔ 没算 ≠ 够用，按 --jobs 或默认 2 道发）")

    scheme, lanes, cap_facts, lanes_reasons = None, None, {}, []
    quiet = False  # as-given 合理时只留一行摘要；容量没算出来也保持 False（⛔ 不吞日志）
    all_pending_mode = not (args.tasks or args.batch or args.next or args.plan_only)
    if have_capacity:
        # 轻巡狩先拓宽：只清死占位／收终态干净 worktree／唤醒满足依赖的卡。
        # 执行失败只留账，不伪称资源已释放；容量随后重新采样。
        try:
            import patrol
            widened = patrol.widen(repo, patrol.reservation_report(repo, patrol.process_snapshot()))
            for action in widened:
                emit("[轻巡狩] " + json.dumps(action, ensure_ascii=False))
        except Exception as exc:
            emit(f"[轻巡狩] 安全拓宽未完成：{exc}（不据此虚增航道）")
        cap_facts = capacity.probe(repo, record_sample=True)
        adaptive = capacity.adaptive_decision(repo, cap_facts)
        resource_cap = dict(cap_facts)
        used_resources = capacity.active_resource_usage(repo, cap_facts.get("running") or [])
        if cap_facts.get("mem_avail_mb") is not None:
            resource_cap["mem_avail_mb"] = max(0, cap_facts["mem_avail_mb"] - used_resources["memory_mb"])
        if cap_facts.get("disk_free_mb") is not None:
            resource_cap["disk_free_mb"] = max(0, cap_facts["disk_free_mb"] - used_resources["disk_mb"])
        resource_fit = capacity.resource_fit_count(resource_cap, selected)
        if args.jobs is not None:
            # --jobs 指定的是**总航道**，与 lanes_of 返回的空闲航道分开；在航占用仍要扣。
            total_requested = max(1, min(int(args.jobs), capacity.MAX_LANES))
            running_count = len(cap_facts.get("running") or [])
            lanes = max(0, total_requested - running_count)
            lanes_reasons = [f"显式 --jobs {args.jobs} ⇒ 总航道 {total_requested} 条；"
                             f"在航 {running_count} 张 ⇒ 空闲 {lanes} 条"]
        else:
            lanes = min(adaptive["free"], resource_fit)
            lanes_reasons = adaptive["reasons"] + [
                "在航／占位声明资源已扣：内存 {} MB、磁盘 {} MB；本批还可容纳 {} 张".format(
                    used_resources["memory_mb"], used_resources["disk_mb"], resource_fit)]
        # --no-auto-serial 就是「别替我把撞坞的卡排成一队」，批次展示也要跟着诚实：
        # 否则计划栏印「队内串行」而实际并着跑，读的人会以为自己没关掉。
        # 2026-12-02：计划与执行用**同一个粒度**（文件级）——否则计划栏把 39 张排一队，
        # 实际只串 5 张，读的人同样会被骗。
        clusters_for_plan = ({"clusters": []} if args.no_auto_serial
                             else berth_clusters(selected, file_level_only=True))
        # 额度轴（1.30.39）：只影响「先跑哪张」。读不到就当场说出来，⛔ 不静默当成有分。
        quota_scores, quota_note = {}, ""
        try:
            import quota as quota_mod
            quota_scores, quota_note = quota_mod.read(repo)
        except Exception as exc:  # 读崩了也不许把排批带崩
            quota_note = f"额度轴读崩：{exc}"
        # 乘潮序列（2026-12-03）：先定次序与违逆，再让容量按这个名次装船。
        # ⛔ 只动「谁先谁后」：独航、同坞串行、盘预算、refused 一条都不改（口径仍在 capacity）。
        try:
            import tide as tide_mod
        except Exception as exc:
            tide_mod = None
            emit(f"乘潮这轮没算：{exc}（⛔ 没算 ≠ 顺序有据，按库内次序发）")
        tide_data, tide_path, quiet = None, None, False
        if tide_mod is not None:
            given = [t["id"] for t in selected]
            prepared = tide_mod.prepare(selected, mode=args.order, lanes=max(1, lanes or 1),
                                        clusters=clusters_for_plan, given=given)
            if prepared.get("cycle"):
                emit("乘潮：硬边成环 " + " → ".join(prepared["cycle"]) + "；⛔ 不发船（先改卡上的 depends_on）")
                flush_buffer()
                BUFFER = None
                return 2
            scheme = capacity.plan(repo, selected, lanes, clusters=clusters_for_plan,
                                   disk_free_mb=cap_facts.get("disk_free_mb"),
                                   quota=quota_scores, order=tide_mod.rank_of(prepared))
            tide_data = tide_mod.payload(prepared, scheme, lanes)
            try:
                tide_path = tide_mod.write_plan(repo, tide_data, args.tide_json)
            except OSError as exc:
                emit(f"乘潮方案没落盘：{exc}（⛔ 不影响本轮次序）")
            quiet = (args.order == "as-given" and not tide_data["violations"])
        else:
            scheme = capacity.plan(repo, selected, lanes, clusters=clusters_for_plan,
                                   disk_free_mb=cap_facts.get("disk_free_mb"),
                                   quota=quota_scores)
        if quiet:
            BUFFER = None  # 合理：下面只留一行摘要
            emit(tide_mod.brief(tide_data) + "；方案 " + str(tide_path))
        else:
            flush_buffer()
            BUFFER = None
            if tide_data:
                for violation in tide_data["violations"]:
                    emit("乘潮提醒：" + violation["message"])
                if tide_data["violations"]:
                    emit("乘潮：{} 条提醒，仍按你给的顺序发（⛔ 不阻断、不改批次、不改 state）；方案 {}"
                         .format(len(tide_data["violations"]), tide_path))
                else:
                    emit(tide_mod.brief(tide_data) + "；方案 " + str(tide_path))
        if not quiet:
            if quota_scores:
                top = sorted(quota_scores.items(), key=lambda kv: -kv[1])[:3]
                emit("额度轴：" + "、".join(f"{k} 分 {v}" for k, v in top)
                     + f"（{quota_note}；pace＝剩余÷到重置小时数，大的先发）")
            else:
                emit("额度轴：" + (quota_note or "缺席") + "——本轮按负载与成本排，序同 1.30.16")
            for line in capacity.render(cap_facts, scheme, lanes, lanes_reasons):
                emit(line)

    if BUFFER is not None:
        # 容量没算出来时 as-given 也会走到这里：把攒下的行原样倒出，⛔ 不静默吞掉
        flush_buffer()

    if args.plan_only:
        if scheme and len(scheme["batches"]) > 1 and not quiet:
            emit("")
            emit("续发：`--next` 发下一批；`--batch N` 指定批次；`--force-all` 一次全发（⛔ 不推荐）")
        return 0

    # 挑这一轮真正下水的卡
    if args.tasks:
        dispatched = selected
        held = []
    elif scheme is None or not scheme["batches"]:
        dispatched, held = selected, []
    elif args.force_all:
        dispatched, held = selected, []
        emit(f"⚠️ --force-all：无视 {lanes} 条航道与分批，{len(selected)} 张一起发——"
             "内存、空闲盘与在航进程都可能是瓶颈，出事自己担")
    elif args.batch:
        index = int(args.batch)
        if index < 1 or index > len(scheme["batches"]):
            emit(f"没有第 {index} 批：计划里只有 {len(scheme['batches'])} 批")
            return 2
        wanted = set(scheme["batches"][index - 1]["cards"])
        dispatched = [t for t in selected if t["id"] in wanted]
        held = [t for t in selected if t["id"] not in wanted]
    else:
        # 默认（含 --next）：只发第一批。⛔ 不是「少发了」，余下的在批次里排着。
        wanted = set(scheme["batches"][0]["cards"])
        dispatched = [t for t in selected if t["id"] in wanted]
        held = [t for t in selected if t["id"] not in wanted]

    if scheme and len(scheme["batches"]) > 1:
        for batch in scheme["batches"]:
            mark = "← 本轮" if set(batch["cards"]) == {t["id"] for t in dispatched} else ""
            emit(f"  第 {batch['index']} 批（{batch['queues']} 队）："
                 + "、".join(batch["cards"]) + (f" {mark}" if mark else ""))
    if held:
        emit(f"[分批] 本轮发 {len(dispatched)} 张，余 {len(held)} 张留待下一批："
             + "、".join(t["id"] for t in held)
             + "（续发 `--next`；⛔ 不是失败，是排队）")
    if not dispatched:
        emit("本轮没有可发的卡（计划里都进了 refused，见上面磁盘理由）")
        return 0
    host_cards = [t["id"] for t in dispatched if t.get("implementer") == "host"]
    if host_cards:
        emit(f"[宿主模式] {len(host_cards)}/{len(dispatched)} 张声明 implementer: host，"
             "本轮不会叫水手——它们跑到实现阶段就停下等宿主写 "
             ".aurora/tasks/<id>/evidence/implement.done.json，再 run --resume")
    selected = dispatched

    if args.budget is not None:
        ceiling_sum = sum(float(t.get("cost_ceiling", 0)) for t in selected)
        if ceiling_sum > args.budget:
            emit(
                f"budget_refused: 所选 {len(selected)} 卡的 cost_ceiling 之和 {ceiling_sum} "
                f"超过总预算 {args.budget}；请减卡或提预算（本件只做上限预检，不做真实计量）"
            )
            return 3

    # 成本上限缺失（D1）：⛔ 别把「没写上限」当成「无限」。
    # 以前并行器一律传 cost=0，等于成本闸一直开着——并行跑得越多，花得越多没人拦。
    # 现在没有上限＝这张卡不成立：要么写一个数，要么别进并行。
    no_ceiling = [t["id"] for t in selected if ceiling_of(t) is None]
    if no_ceiling:
        emit(
            "cost_ceiling_unset: 这些卡没有成本上限（cost_ceiling 缺失或不是正数）"
            f"⇒ 成本闸等于一直开着：{', '.join(no_ceiling)}；请给每张卡写一个大于 0 的 cost_ceiling"
        )
        return 3

    # 同坞预警（2026-11-27）：并行放大的是「任务真的互不干扰」这一假设。
    # `resource_group` 是运行时锁，只管卡上显式声明的那一份资源；这里补一条**静态**判定：
    # 两张卡都声明要动同一处 ⇒ 大概率改同一个文件，先让人看见。
    # ⛔ 只预警：不改批次、不改 state、不进裁决（要真串行还是靠 resource_group）。
    # 1.30.7：默认按「处」聚簇（同一个问题只报一次）；旧的两两清单留在 --verbose。
    berths = berth_clusters(selected)
    if args.verbose:
        for left, right, berth in berths["conflicts"]:
            emit(f"[同坞] {left} 与 {right} 都声明要动 {berth}：并行会撞同一处")
    for cluster in berths["clusters"]:
        emit(f"[同坞] {cluster['berth']} 被 {len(cluster['cards'])} 张卡声明"
             f"（{cluster['pairs']} 对两两撞）：" + "、".join(cluster["cards"]))
        emit("[同坞]   默认自动串行（本进程内排一队，⛔ 不写回卡）；想自己钉死分组就写 "
             f"\"resource_group\": \"{cluster['group']}\"，想一起发不管顺序用 --no-auto-serial")
        for group in cluster["merges"]:
            shown = "、".join(group[:4]) + ("等 {} 张".format(len(group)) if len(group) > 4 else "")
            emit("[同坞]   疑似同一件事（acceptance 指纹相同，且真撞同一处）："
                 + shown + " —— 要不要并成一张由人定（⛔ 本件不并）")
        if cluster["merge_error"]:
            emit("[同坞]   同卡候选这轮没算：" + cluster["merge_error"])
    # 拆卡候选（1.32.x 教师令 2026-11-30）：一张卡声明的坞位**全都被另一张卡裹住**，
    # 说明它只是借了别人的一角（例：bili 卡的 H 组要改浮龟/九山/矮凳桥的 references）。
    # ⛔ 不并卡、不写回卡、不动批次：只给一行候选，拆项/并卡由人定，拆完记 lineage.split_from。
    _byid = {task.get("id"): task for task in selected}
    for cluster in berths["clusters"]:
        for sub in cluster["cards"]:
            psub = berths_of(_byid.get(sub) or {})
            for host in cluster["cards"]:
                if host == sub:
                    continue
                phost = berths_of(_byid.get(host) or {})
                if _nests(psub, phost) and not _nests(phost, psub):
                    shown = "、".join(psub[:2]) + ("…" if len(psub) > 2 else "")
                    emit(f"[同坞] 拆卡候选：{sub} 只借了 {host} 的一角（{shown}）——"
                         f"若它的验收项本属 {host} 的事务，考虑并入（记 lineage.split_from；⛔ 本件不并、不改批次）")
                    break

    # 自动串行（1.30.9，用户令）：撞同一处的卡默认**串着发**，⛔ 不并卡、⛔ 不写回卡。
    # 分组只活在本进程的 task 字典里：`resource_group` 是运行时锁，写进卡等于替人改了边界，
    # 而串行只是排个队——同一批货换个顺序，证据、指纹、签字范围一个字都不动。
    #
    # 2026-12-02（教师令「反哺报账导致无法并发」）：**串行粒度降到「同一份文件」**。
    # 旧版按整簇串行 ⇒ 39 张卡被一个 `references/` 目录串成一队；实际只有 8 张会改同一份文件。
    # 现在用 `file_level_only=True` 重建冲突图：只有「同一份文件被两张卡声明」才排队，
    # 目录级坞位只预警。⛔ 不是关掉串行，是把它从「可能碰」收紧到「确实撞」。
    serialled = []
    dir_only_warned = []
    if not args.no_auto_serial:
        selected = [dict(task) for task in selected]
        by_id = {task.get("id"): task for task in selected}
        file_clusters = berth_clusters(selected, file_level_only=True)["clusters"]
        for cluster in file_clusters:
            free = [by_id[card] for card in cluster["cards"]
                    if not (by_id[card].get("resource_group"))]
            if len(free) < 2:
                continue
            for task in free:
                task["resource_group"] = cluster["group"]
            serialled.append((cluster["berth"], cluster["group"], [t["id"] for t in free]))
        # 目录级簇（整簇只靠目录连成）只预警
        file_card_ids = {cid for c in file_clusters for cid in c["cards"]}
        for cluster in berths["clusters"]:
            rest = [cid for cid in cluster["cards"] if cid not in file_card_ids]
            if len(rest) >= 2:
                dir_only_warned.append((cluster["berth"], rest))
        for berth, group, cards in serialled:
            emit(f"[同坞] 自动串行：{berth} 上的 " + "、".join(cards)
                 + f" 排成一队（本进程内 resource_group={group}，⛔ 不写回卡）")
        for berth, cards in dir_only_warned:
            emit(f"[同坞] 只预警不串行：{berth} 上的 " + "、".join(cards)
                 + " 都写这个**目录**（不是同一份文件）⇒ 不排队；"
                 "真撞同一份文件时它们会各自被白名单与指纹拦下")

    if berths["unknown"]:
        emit("[同坞] allowed_paths 读不出，⛔ 不当「没冲突」："
             + ", ".join(str(item) for item in berths["unknown"]))
    emit(f"[同坞] 扫了 {berths['scanned']} 张卡：{berths['pairs']} 对撞坞"
         f"，聚成 {len(berths['clusters'])} 处"
         + (f"，{len(berths['unknown'])} 张说不清（未计入无冲突）" if berths["unknown"] else "")
         + "（⛔ 只预警：批次与裁决都不动；旧的两两清单用 --verbose）")

    # 并行只开一个只读页面；子进程继承 AURORA_VIEW=0，启动失败不阻断发船。
    if not args.no_view:
        try:
            from aurora_view import ensure_view
            ensure_view(repo, selected[0]["id"])
        except Exception as exc:
            emit(f"航海日志 GUI 未启动（不影响本次 run）：{exc}")

    # lanes=0 是「总航道已被在航卡占满」，⛔ 不能 else 2 偷偷变成两条。
    # 2026-12-03（乘潮·等潮）：航道为零时**不许**带着 0 去起线程池（实测抛 ValueError 直接崩），
    # 也不许按点名硬发——那只会让子进程在占位那一步互相踩。正确收场是「等潮」：说清等谁，退出码 0。
    lanes_out = lanes if lanes is not None else 2
    wait_code, wait_msg = tide_wait_decide(lanes_out, args.force_all,
                                           (cap_facts or {}).get("running") or [])
    if wait_code is not None:
        if BUFFER is not None:
            flush_buffer()
        emit(wait_msg)
        return wait_code
    if wait_msg:
        lanes_out = 1
        emit(wait_msg)
    emit(f"dispatch: {len(selected)} task(s), lanes={lanes_out}"
         + ("（按本机现状）" if lanes else "")
         + (f", budget={args.budget}" if args.budget is not None else ""))

    group_locks = {}
    for task in selected:
        group = task.get("resource_group")
        if group and group not in group_locks:
            group_locks[group] = threading.Lock()

    results = {}
    started = time.time()
    with ThreadPoolExecutor(max_workers=lanes_out) as pool:
        worker.force_all = bool(args.force_all)
        # 子进程占位要用父排批的航道预算，⛔ 不让它按高负载重算把并发压成串行。
        #
        # 2026-12-04 订正：这里以前传 lanes_out（=「本批还能用几条」），而
        # aurora_capacity._lane_budget() 把它当**总航道**再减一次在航
        # （free = budget - len(active)）⇒ 重复扣。
        # 实测：已有 2 张在跑、--jobs 4 ⇒ lanes_out=2，子进程看到 budget=2、
        # active=2 ⇒ free=0 ⇒ 全部 lane_unavailable 退回 pending，一批白排。
        # 正确口径：传**总航道**（在航 + 本批），子进程自己减在航才是对的。
        _running_now = len((cap_facts or {}).get("running") or [])
        worker.lane_budget = max(1, _running_now + lanes_out)
        list(pool.map(lambda t: worker(repo, t, group_locks, results), selected))

    emit("")
    emit("summary")
    host_waiting = []
    for task in selected:
        info = results.get(task["id"], {})
        state = state_of(repo, task["id"])
        blocked = blocked_of(repo, task["id"])
        # exit=3 ＝ 卡把实现权交回宿主（implementer: host 的既定停法），⛔ 不是失败。
        # 以前这里只印裸 exit=3，一轮六张全 exit=3 时人第一眼读成「全灭」。
        note = ""
        if info.get("exit") == 3 and state == "implementing":
            note = "  ← 等宿主动手（implementer: host；写 implement.done.json 后 run --resume）"
            host_waiting.append(task["id"])
        emit(f"  {card_label(repo, task['id'])}: exit={info.get('exit')} state={state} elapsed={info.get('elapsed')}s"
             + (f" blocked={blocked}" if blocked else "") + note)
    ready = sum(1 for t in selected if state_of(repo, t["id"]) == "ready_to_commit")
    emit(f"  ready_to_commit {ready}/{len(selected)}，总耗时 {round(time.time() - started, 1)}s")
    if host_waiting:
        emit(f"  等宿主 {len(host_waiting)} 张：" + "、".join(host_waiting)
             + "（这些卡声明了 implementer: host，水手席这一轮没上场）")
    if held:
        emit(f"  下一批 {len(held)} 张：" + "、".join(t["id"] for t in held)
             + "（`--next` 续发；⛔ 是排队不是失败）")
    emit("  ⛔ commit 未执行：逐卡人工确认后跑 aurora.py commit")
    if args.watch:
        # 递归只重走既有 main：每批重新读卡、采样、算冲突与容量，⛔ 不另写调度裁决。
        # max-batches 是测试与人工限窗口；默认直到 pending 清空。失败批次保留证据并停等，
        # 不在无人值守时无限烧钱重试同一批。
        remaining = [t for t in load_store(repo) if state_of(repo, t["id"]) == "pending"]
        waiting = [t for t in load_store(repo) if state_of(repo, t["id"]) == "waiting"]
        if not remaining and waiting:
            # 等待不是结束：轻巡狩只唤醒依赖已满足的卡；未满足则睡眠一轮，不烧模型。
            emit("[watch] 无 pending，{} 张在等依赖；{}s 后只读复核".format(len(waiting), args.interval))
            time.sleep(args.interval)
            next_args = [sys.executable, str(Path(__file__).resolve()), "--repo", str(repo),
                         "--watch", "--interval", str(args.interval)]
            if args.max_batches:
                next_args += ["--max-batches", str(args.max_batches)]
            if args.no_view:
                next_args.append("--no-view")
            return subprocess.run(next_args, env=dict(os.environ), check=False).returncode
        if not remaining:
            emit("[watch] 没有 pending／waiting 卡，持续调度结束")
            return 0 if ready == len(selected) else 1
        if args.max_batches and args.max_batches <= 1:
            emit("[watch] 已达本埭批数上限；余 {} 张留待下一次".format(len(remaining)))
            return 0 if ready == len(selected) else 1
        if ready != len(selected):
            emit("[watch] 本批未全部 ready ⇒ 停在这里等复核，不自动重试同一批")
            return 1
        emit("[watch] {}s 后重采样并续发下一批；当前余 {} 张".format(args.interval, len(remaining)))
        time.sleep(args.interval)
        next_args = [sys.executable, str(Path(__file__).resolve()), "--repo", str(repo),
                     "--watch", "--interval", str(args.interval)]
        if args.max_batches:
            next_args += ["--max-batches", str(args.max_batches - 1)]
        if args.jobs is not None:
            next_args += ["--jobs", str(args.jobs)]
        if args.no_auto_serial:
            next_args.append("--no-auto-serial")
        if args.no_view:
            next_args.append("--no-view")
        return subprocess.run(next_args, env=dict(os.environ), check=False).returncode
    return 0 if ready == len(selected) else 1


if __name__ == "__main__":
    sys.exit(main())
