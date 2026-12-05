#!/usr/bin/env python3
"""乘潮序列（2026-12-03）：把排队从「人报顺序」变成「有依据的顺序」。

三件事，一件都不多：
  1. **给顺序**：硬边拓扑 → 关键路径长先 → 同层小卡先 → 稳定键。⛔ 不用哈希／时间戳打断并列。
  2. **查合理**：用户给了顺序就逐条比对硬边／独航／同坞，**只提醒不阻断**。
  3. **留证据**：`tide-plan.json`（batches／queues／edges／violations 四段），可复现可回查。

边的三级可信度（卡面口径，⛔ 不新增猜测）：
  A 硬边   —— 卡上 `depends_on`（航次码或 id）；参与拓扑强排，成环即报错。
  B 推断边 —— 卡面文本提到别的 pending 航次码／id（只扫 origin.note／known_gaps／
              acceptance／description／falsifier）；标 `inferred`，**只影响建议**，⛔ 不参与强排。
  C 隐含边 —— 同坞（allowed_paths 相交）＝必须串行但不定先后；改执行器／exclusive＝独航。
              这两条口径归 `aurora_capacity`（本件只照抄结论，⛔ 不另算一份）。

⛔ 不改 state、⛔ 不发船、⛔ 不合并卡、⛔ 不改容量判定与盘预算口径、⛔ 不把提醒升级为阻断。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SCHEMA = 1
HARD, INFERRED, IMPLIED = "A", "B", "C"
MODE_DEFAULT = "auto"
MODES = ("auto", "as-given", "mixed")

# 推断边只扫这几处正文：卡面给人看的字段，⛔ 不扫 acceptance 里的命令输出模板（噪声大）
TEXT_FIELDS = ("description", "acceptance", "known_gaps", "falsifier")
VOYAGE_RE = re.compile(r"^6\d{4}[A-Z]{2}$")


def _norm(item):
    """`depends_on` 的一项 → task id（认 str 与 {task: ...} 两种写法）。"""
    if isinstance(item, str):
        return item.strip() or None
    if isinstance(item, dict):
        got = item.get("task") or item.get("id")
        return str(got).strip() if got else None
    return None


def index_cards(tasks):
    """id → 卡；再补一张 voyage_code → id 的对照表（卡上可能用航次码写依赖）。"""
    by_id, by_code = {}, {}
    for task in tasks:
        tid = task.get("id")
        if not tid:
            continue
        by_id[str(tid)] = task
        code = task.get("voyage_code")
        if code:
            by_code[str(code)] = str(tid)
    return by_id, by_code


def hard_edges(tasks, by_id, by_code):
    """A 级硬边：卡上 `depends_on`。指向不存在的卡也算边（由 unresolved 说明，⛔ 静默丢）。"""
    edges = []
    for task in tasks:
        tid = str(task.get("id"))
        for raw in task.get("depends_on") or []:
            dep = _norm(raw)
            if not dep:
                continue
            dep_id = dep if dep in by_id else by_code.get(dep, dep)
            if dep_id == tid:
                continue  # 自依赖不构成边，也不算环
            edges.append({
                "source": HARD, "kind": "depends_on",
                "from": dep_id, "to": tid,
                "confidence": "hard" if dep_id in by_id else "dangling",
                "why": "卡上 depends_on 声明",
            })
    return edges


def _mentions(text, token):
    """`token` 在正文里出现，且两侧不是 id 字符（避免 `p1` 命中 `p10`）。"""
    if not text or not token:
        return False
    start = 0
    while True:
        pos = text.find(token, start)
        if pos < 0:
            return False
        before = text[pos - 1] if pos else ""
        after = text[pos + len(token)] if pos + len(token) < len(text) else ""
        ok_before = not (before.isalnum() or before in "_-")
        ok_after = not (after.isalnum() or after in "_-")
        if ok_before and ok_after:
            return True
        start = pos + 1


def _texts_of(task):
    bits = []
    note = (task.get("origin") or {}).get("note") if isinstance(task.get("origin"), dict) else None
    if note:
        bits.append(str(note))
    for field in TEXT_FIELDS:
        value = task.get(field)
        if isinstance(value, str):
            bits.append(value)
        elif isinstance(value, list):
            bits.extend(str(item) for item in value)
    return "\n".join(bits)


def inferred_edges(tasks, by_id, by_code, hard):
    """B 级推断边：正文提到别的卡。⛔ 只做建议，不参与拓扑。"""
    known = {(edge["from"], edge["to"]) for edge in hard}
    edges = []
    for task in tasks:
        tid = str(task.get("id"))
        text = _texts_of(task)
        for other in tasks:
            oid = str(other.get("id"))
            if oid == tid:
                continue
            tokens = [oid] + ([str(other["voyage_code"])] if other.get("voyage_code") else [])
            if not any(_mentions(text, token) for token in tokens):
                continue
            if (oid, tid) in known or (tid, oid) in known:
                continue  # 已有硬边，⛔ 不重复记一条更弱的
            edges.append({
                "source": INFERRED, "kind": "mentions",
                "from": oid, "to": tid, "confidence": "inferred",
                "why": "卡面正文提到对方的航次码／id（只建议先后，不成约束）",
            })
    return edges


def dock_edges(tasks, clusters):
    """C 级隐含边：同坞必须串行（不定先后）、改执行器／exclusive 必须独航。

    顺序只在库内既有次序上给一个确定方向（按 voyage_code／id 排），**只是为了可复现**，
    不代表「必须这张先」。`ordered=False` 写明这一点。
    """
    edges = []
    by_id = {str(t.get("id")): t for t in tasks}

    def stable(card_id):
        card = by_id.get(card_id) or {}
        return (str(card.get("voyage_code") or ""), card_id)

    for cluster in (clusters or {}).get("clusters") or []:
        members = sorted((str(c) for c in cluster.get("cards") or [] if c in by_id), key=stable)
        for left, right in zip(members, members[1:]):
            edges.append({
                "source": IMPLIED, "kind": "serial",
                "from": left, "to": right, "confidence": "implied",
                "ordered": False,
                "berth": cluster.get("berth"),
                "why": "同坞（{}）：必须串行，先后不定".format(cluster.get("berth")),
            })
    try:
        import aurora_capacity as capacity
    except Exception:
        capacity = None
    if capacity is not None:
        for task in tasks:
            if capacity.requires_exclusive(task):
                edges.append({
                    "source": IMPLIED, "kind": "exclusive",
                    "from": str(task.get("id")), "to": None, "confidence": "implied",
                    "ordered": False,
                    "why": "改执行器本身／卡上 exclusive ⇒ 独航（不与他人同批）",
                })
    return edges


def build_edges(tasks, clusters=None):
    by_id, by_code = index_cards(tasks)
    hard = hard_edges(tasks, by_id, by_code)
    return hard + inferred_edges(tasks, by_id, by_code, hard) + dock_edges(tasks, clusters)


def _hard_pairs(edges):
    return [(edge["from"], edge["to"]) for edge in edges
            if edge["source"] == HARD and edge["to"] and edge["from"] != edge["to"]]


def find_cycle(edges):
    """硬边成环 → 返回环上路经（含首尾重复），否则 None。"""
    preds = {}
    nodes = set()
    for left, right in _hard_pairs(edges):
        preds.setdefault(right, []).append(left)
        nodes.update((left, right))
    color, stack = {}, []

    def walk(node):
        color[node] = 1
        stack.append(node)
        for nxt in sorted(preds.get(node) or []):
            if color.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if color.get(nxt) is None:
                got = walk(nxt)
                if got:
                    return got
        stack.pop()
        color[node] = 2
        return None

    for node in sorted(nodes):
        if color.get(node) is None:
            got = walk(node)
            if got:
                return got
    return None


def _critical(edges, ids):
    """每张卡的「下游链长」（含自身）：越长越该先发，防一张卡卡住整批。"""
    succ = {i: [] for i in ids}
    for left, right in _hard_pairs(edges):
        if left in succ and right in succ:
            succ[left].append(right)
    memo = {}

    def depth(node):
        if node in memo:
            return memo[node]
        memo[node] = 1  # 环已在外层拦下；这里留一个保守值，⛔ 不递归爆栈
        memo[node] = 1 + max((depth(nxt) for nxt in succ[node]), default=0)
        return memo[node]

    return {node: depth(node) for node in ids}


def sort_key(task, crit):
    """稳定键（⛔ 不含输入次序、哈希、时间戳）：关键路径长 → 成本低 → 航次码／id。"""
    tid = str(task.get("id"))
    try:
        cost = float(task.get("cost_ceiling") or 0)
    except (TypeError, ValueError):
        cost = 0.0
    return (-crit.get(tid, 1), cost, str(task.get("voyage_code") or ""), tid)


def order_auto(tasks, edges):
    """全自动：硬边拓扑 + 稳定键。成环由调用方先拦。"""
    ids = [str(t.get("id")) for t in tasks]
    crit = _critical(edges, ids)
    key = {str(t.get("id")): sort_key(t, crit) for t in tasks}
    preds = {i: set() for i in ids}
    for left, right in _hard_pairs(edges):
        if left in preds and right in preds:
            preds[right].add(left)
    done, order = set(), []
    while len(order) < len(ids):
        ready = [i for i in ids if i not in done and preds[i] <= done]
        if not ready:
            # 只剩环（外层已拦，这里防的是 dangling 造成的死锁）⇒ 按稳定键收尾，⛔ 静默丢卡
            ready = [i for i in ids if i not in done]
            order.extend(sorted(ready, key=lambda i: key[i]))
            break
        pick = min(ready, key=lambda i: key[i])
        order.append(pick)
        done.add(pick)
    return order


def order_mixed(tasks, edges, given):
    """混合：已给段保持相对次序，其余位置由 auto 补排。"""
    ids = [str(t.get("id")) for t in tasks]
    crit = _critical(edges, ids)
    key = {str(t.get("id")): sort_key(t, crit) for t in tasks}
    preds = {i: set() for i in ids}
    for left, right in _hard_pairs(edges):
        if left in preds and right in preds:
            preds[right].add(left)
    fixed = [i for i in given if i in key]
    pointer, done, order = 0, set(), []
    while len(order) < len(ids):
        rest = [i for i in ids if i not in done]
        ready = [i for i in rest if preds[i] <= done]
        head = fixed[pointer] if pointer < len(fixed) and fixed[pointer] not in done else None
        if head is not None:
            # 已给段照用户次序出；它若违逆硬边也照出（违逆由 violations 单独记账），
            # ⛔ 不悄悄把用户给的那一段重排成 auto 的顺序
            pick = head
            pointer += 1
        else:
            pick = min(ready or rest, key=lambda i: key[i])
        order.append(pick)
        done.add(pick)
    return order


def _chunks(order, lanes):
    size = max(1, int(lanes or 1))
    return [order[i:i + size] for i in range(0, len(order), size)]


def violations(order, tasks, edges, clusters, lanes):
    """逐条比对用户顺序与硬边／独航／同坞。⛔ 只出声：不改顺序、不改批次、不改 state。"""
    by_id = {str(t.get("id")): t for t in tasks}
    out = []
    pos = {card: i for i, card in enumerate(order)}
    for left, right in _hard_pairs(edges):
        if left in pos and right in pos and pos[right] < pos[left]:
            out.append({
                "kind": "hard_order", "cards": [right, left],
                "message": "{} 排在 {} 前面，但 {} 声明依赖 {}（硬边）：会让 {} 读到 {} 落地前的基线"
                           .format(right, left, right, left, right, left),
            })
    try:
        import aurora_capacity as capacity
    except Exception:
        capacity = None
    solo = {cid for cid, card in by_id.items() if capacity is not None and capacity.requires_exclusive(card)}
    berth_of = {}
    for cluster in (clusters or {}).get("clusters") or []:
        for cid in cluster.get("cards") or []:
            berth_of.setdefault(str(cid), cluster.get("berth"))
    for chunk in _chunks(order, lanes):
        if len(chunk) < 2:
            continue
        bucket = {}
        for cid in chunk:
            berth = berth_of.get(cid)
            if berth:
                bucket.setdefault(berth, []).append(cid)
        for berth, group in bucket.items():
            if len(group) > 1:
                out.append({
                    "kind": "dock_same_batch", "cards": group[:2], "berth": berth,
                    "message": "{} 与 {} 都声明要动 {}，却排在同一批的并行位：实际会被压成一队串行，你想的并行跑不起来（⛔ 不改批次，只是先说一声）"
                               .format(group[0], group[1], berth),
                })
    # 独航卡：**排在一波中间**才算「塞进并发段」（前后都有人 ⇒ 你打算让它跟大家同波跑）。
    # 排在这一波的头或尾不算——那一波本来就以它为界，独航不吃亏。⛔ 不为了凑用例把合法排法算成违逆。
    if int(lanes or 1) > 1:
        for index, cid in enumerate(order):
            if cid not in solo:
                continue
            before = order[max(0, index - (int(lanes) - 1)):index]
            after = order[index + 1:index + int(lanes)]
            if before and after:
                out.append({
                    "kind": "solo_in_parallel", "cards": [cid, after[0]],
                    "message": "{} 是独航卡（改执行器本身／exclusive），却被排在 {} 与 {} 中间："
                               "它必须单独一批，这一波会因此被拆开，{} 与 {} 不会像你排的那样同波跑"
                               .format(cid, before[-1], after[0], before[-1], after[0]),
                })
                break
    return out


def prepare(tasks, mode=MODE_DEFAULT, lanes=2, clusters=None, given=None):
    """算一份乘潮方案（不落盘、不发船）。返回 {mode, order, edges, violations, cycle}。"""
    if mode not in MODES:
        raise ValueError("mode 只认 auto／as-given／mixed，收到 {!r}".format(mode))
    ids = [str(t.get("id")) for t in tasks]
    edges = build_edges(tasks, clusters)
    cycle = find_cycle(edges)
    if cycle:
        return {"schema": SCHEMA, "mode": mode, "order": [], "edges": edges,
                "violations": [], "cycle": cycle}
    given = [str(i) for i in (given or []) if str(i) in set(ids)]
    if mode == "as-given":
        order = given + [i for i in ids if i not in set(given)]
    elif mode == "mixed":
        order = order_mixed(tasks, edges, given)
    else:
        order = order_auto(tasks, edges)
    # auto 是引擎自己按约束排出来的，不存在「违逆用户顺序」这件事；
    # 只有用户给了顺序（as-given／mixed）才逐条比对。⛔ 不给 auto 编提醒。
    found = [] if mode == "auto" else violations(order, tasks, edges, clusters, lanes)
    return {"schema": SCHEMA, "mode": mode, "order": order, "edges": edges,
            "violations": found, "cycle": None}


def rank_of(prepared):
    """给容量排批用的名次表（id → 序）。"""
    return {card: index for index, card in enumerate(prepared.get("order") or [])}


def payload(prepared, plan, lanes):
    """拼 `tide-plan.json`：batches／queues／edges／violations 四段，外加下一潮与摘要。"""
    batches = []
    for entry in (plan or {}).get("batches") or []:
        batches.append({
            "index": entry.get("index"),
            "cards": list(entry.get("cards") or []),
            "queues": entry.get("queues"),
            "kind": entry.get("kind"),
            "disk_mb": entry.get("disk_mb"),
            "cost_cap": entry.get("cost_cap"),
            "why": entry.get("why"),
        })
    queues = []
    for entry in (plan or {}).get("batches") or []:
        for members in entry.get("queue_members") or []:
            queues.append({
                "cards": list(members),
                "berth": entry.get("berth"),
                "serial": len(members) > 1,
                "batch": entry.get("index"),
                "why": "同坞串行" if len(members) > 1 else "单卡独行",
            })
    next_tide = batches[1]["cards"] if len(batches) > 1 else []
    return {
        "schema": SCHEMA,
        "mode": prepared.get("mode"),
        "lanes": lanes,
        "order": prepared.get("order") or [],
        "batches": batches,
        "queues": queues,
        "edges": prepared.get("edges") or [],
        "violations": prepared.get("violations") or [],
        "next_tide": next_tide,
        "cycle": prepared.get("cycle"),
    }


def brief(data):
    """一行摘要（as-given 合理时 stdout 只该有这一行）。"""
    return "乘潮·{}：{} 张，{} 批，违逆 {} 条{}".format(
        data.get("mode"), len(data.get("order") or []), len(data.get("batches") or []),
        len(data.get("violations") or []),
        "；下一潮 " + "、".join(data.get("next_tide") or []) if data.get("next_tide") else "")


def write_plan(repo, data, path=None):
    """落 `.aurora/tide-plan.json`（可复现、可回查；⛔ 不进 tasks.json）。"""
    target = Path(path) if path else Path(repo) / ".aurora" / "tide-plan.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    return target
