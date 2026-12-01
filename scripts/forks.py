#!/usr/bin/env python3
"""有限二叉树（2026-11-26 按教师令加）——口径未定时的「自己往下走」机制。

问题：船长遇到「这条注释该按教师原话写，还是按现行 CSS 数值写」这种口径二选一，
用户不在场。旧做法是停下等指令（船停摆），或者随手选一个（赌运气）。
新做法：把它当一次**有限分叉**——两边都做、都留证据，用默认臂继续推进不阻塞，
最后把整棵树摊开交给用户挑。

⛔ 为什么是「有限」：分叉是指数增长，2^k 很快吃掉预算。
本件把上限钉死在代码里，⛔ 不给 CLI 开后门（`--depth 9` 之类一律拒）：
    - 二叉（每点两臂）
    - 深度 ≤ 2（1+2+4，最多 4 个叶子）
    - 每张卡最多 3 棵分叉树
    - 每个叶子最多 2 轮尝试（超过即该臂判「做不出来」，落成证据而不是继续烧）

判据边界（⛔ 不在本件里再写一份）：
    - 什么算「可自决继续」、什么必须上呈：`references/crew.md` §决策权在船内
    - 默认臂怎么挑：结构化的分数函数 `score_leaf()`，人可覆盖但⛔ 不可无证据覆盖
"""
from __future__ import annotations

import json
import time
from pathlib import Path

MAX_DEPTH = 2          # 根 + 两层；叶最多 4 个
MAX_LEAVES = 4
MAX_FORKS_PER_TASK = 3
MAX_LEAF_ATTEMPTS = 2
BINARY = 2


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class ForkError(Exception):
    def __init__(self, message, fix=""):
        super().__init__(message)
        self.message = message
        self.fix = fix

    def render(self):
        return self.message + (f"\n  fix：{self.fix}" if self.fix else "")


def forks_root(repo, task_id):
    if not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
        raise ForkError(f"invalid task id: {task_id!r}")
    return Path(repo) / ".aurora" / "tasks" / task_id / "forks"


def list_forks(repo, task_id):
    root = forks_root(repo, task_id)
    if not root.exists():
        return []
    return sorted(p for p in root.glob("*.json"))


def load(repo, task_id, fork_id):
    path = forks_root(repo, task_id) / f"{fork_id}.json"
    if not path.exists():
        raise ForkError(
            f"没有这棵分叉树：{fork_id}",
            fix=f"先 `aurora forks plan --task {task_id} --slug {fork_id} --question \"…\"`",
        )
    return path, json.loads(path.read_text(encoding="utf-8"))


def save(path, fork):
    fork["updated_at"] = _now()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fork, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def children(fork, node_id):
    return [n for n in fork["nodes"] if n["parent"] == node_id]


def leaves(fork):
    """叶子＝没当过别人的 parent。根单独处理：还没分叉的根不算叶子（它是问题，不是选择）。"""
    parents = {n["parent"] for n in fork["nodes"] if n["parent"]}
    return [n for n in fork["nodes"] if n["id"] not in parents and n["id"] != "R"]


def plan(repo, task_id, slug, question, depth_cap=MAX_DEPTH):
    """开一棵树。根节点是「要拍的口径问题」，此时还没分叉。"""
    if depth_cap > MAX_DEPTH:
        raise ForkError(
            f"深度的上限就是 {MAX_DEPTH}，⛔ 不能开到 {depth_cap}",
            fix="要更细的拆分请先拆成两张卡，别在一棵树里堆指数",
        )
    existing = list_forks(repo, task_id)
    if len(existing) >= MAX_FORKS_PER_TASK:
        raise ForkError(
            f"这张卡已经有 {len(existing)} 棵分叉树，到上限 {MAX_FORKS_PER_TASK} 了",
            fix="先 `aurora forks close` 收掉一棵，再开新的——同时挂着几棵树等于没有树",
        )
    if not slug or "/" in slug:
        raise ForkError("slug 只能用文件名安全的短串，例如 `comment-wording`")
    path = forks_root(repo, task_id) / f"{slug}.json"
    if path.exists():
        raise ForkError(f"这棵树已经存在：{slug}", fix="换 slug，或 `aurora forks status` 看现状")
    fork = {
        "id": slug,
        "task": task_id,
        "question": question,
        "created": _now(),
        "caps": {"depth": depth_cap, "leaves": MAX_LEAVES, "attempts": MAX_LEAF_ATTEMPTS},
        "nodes": [{"id": "R", "parent": None, "question": question, "status": "undecided",
                   "note": "", "attempts": 0, "cost": 0.0}],
        "decision": None,
    }
    save(path, fork)
    return path, fork


def split(repo, task_id, fork_id, node_id, option_a, option_b, tags_a="", tags_b=""):
    """把一个节点分成两臂。只允许二叉、只允许在深度上限内。"""
    path, fork = load(repo, task_id, fork_id)
    node = next((n for n in fork["nodes"] if n["id"] == node_id), None)
    if node is None:
        raise ForkError(f"没有节点 {node_id}")
    if children(fork, node_id):
        raise ForkError(f"{node_id} 已经分过叉了", fix="要在更深一层分，就指定新的节点 id")
    # 深度按段数：R=0，"1"=1，"1.1"=2，"1.1.1"=3。
    # ⛔ 别用 count(".")——"1.1" 只有一个点，会被算成第 1 层，深度闸就形同虚设（自检抓出来过）。
    depth = 0 if node_id == "R" else len(node_id.split("."))
    if depth + 1 > fork["caps"]["depth"]:
        raise ForkError(
            f"{node_id} 已到深度上限 {fork['caps']['depth']}，⛔ 再分就破界",
            fix="这一臂就按现状做完；两臂都做不出来的问题该回到卡上重写验收，不是继续分",
        )
    if len(leaves(fork)) - 1 + BINARY > fork["caps"]["leaves"]:
        raise ForkError(f"叶子会超过 {fork['caps']['leaves']} 个，⛔ 拒绝分叉")
    if not option_a or not option_b:
        raise ForkError("两臂都要有名字（就成了两个可比较的方案）")
    if option_a == option_b:
        raise ForkError("两臂同名＝没分叉", fix="两臂必须是真的两种做法")
    for label, text, tags in (("1", option_a, tags_a), ("2", option_b, tags_b)):
        nid = node_id if node_id != "R" else ""
        child_id = f"{nid}.{label}" if nid else label
        fork["nodes"].append({
            "id": child_id, "parent": node_id, "question": text, "status": "pending",
            "note": "", "attempts": 0, "cost": 0.0,
            "tags": [t.strip() for t in str(tags).replace("，", ",").split(",") if t.strip()],
        })
    node["status"] = "split"
    save(path, fork)
    return path, fork


def set_leaf(repo, task_id, fork_id, node_id, state, note="", cost=0.0, attempts=None):
    """记一臂的结果。state：pending／gates_pass／gates_warn／gates_fail／infeasible。"""
    allowed = {"pending", "gates_pass", "gates_warn", "gates_fail", "infeasible"}
    if state not in allowed:
        raise ForkError(f"未知状态 {state}", fix="用 " + "／".join(sorted(allowed)))
    path, fork = load(repo, task_id, fork_id)
    node = next((n for n in fork["nodes"] if n["id"] == node_id), None)
    if node is None:
        raise ForkError(f"没有节点 {node_id}")
    if children(fork, node_id):
        raise ForkError(f"{node_id} 不是叶子（它已经分叉了）", fix="结果记在叶子上，不记在中间节点")
    node["status"] = state
    node["note"] = note
    node["cost"] = float(cost or 0.0)
    node["attempts"] = MAX_LEAF_ATTEMPTS if attempts is None else int(attempts)
    if node["attempts"] >= MAX_LEAF_ATTEMPTS and state in ("pending", "gates_fail"):
        node["status"] = "infeasible"      # 预算用完即判「这臂做不出来」，⛔ 不再烧
        node["note"] = (node["note"] + "（尝试预算用尽，判不可行）").strip()
    save(path, fork)
    return path, fork


def _warn_weight(state):
    return {"gates_pass": 0, "gates_warn": 1, "gates_fail": 3, "infeasible": 5}.get(state, 4)


def score_leaf(node):
    """默认臂的分数（越小越好）。⛔ 只读证据字段，不看「我觉得哪个好」。"""
    return (
        _warn_weight(node["status"]),
        int(node.get("attempts", 0)),
        round(float(node.get("cost", 0.0)), 3),
        node["id"].count("."),
        node["id"],
    )


def pick_default(fork):
    pool = [n for n in leaves(fork) if n["status"] in ("gates_pass", "gates_warn")]
    if not pool:
        raise ForkError(
            "没有一臂过闸，挑不出默认臂",
            fix="两臂都红／不可行＝这个口径问题本身没解，停下来把题面交回用户，别硬选",
        )
    best = min(pool, key=score_leaf)
    return best


def render_tree(fork):
    lines = [f"分叉 {fork['id']} · 卡 {fork['task']} · 问：{fork['question']}",
             f"  上限：深 {fork['caps']['depth']}／叶 {fork['caps']['leaves']}／每臂 {fork['caps']['attempts']} 轮"]
    by_parent = {}
    for n in fork["nodes"]:
        by_parent.setdefault(n["parent"], []).append(n)
    mark = {"undecided": "?", "split": "├", "pending": "…", "gates_pass": "✅",
            "gates_warn": "⚠️", "gates_fail": "❌", "infeasible": "⛔"}

    def walk(node, prefix):
        kids = by_parent.get(node["id"], [])
        tag = mark.get(node["status"], "?")
        tail = ""
        if node["status"] not in ("split", "undecided"):
            tail = f"  {node['status']}"
            if node.get("note"):
                tail += f" · {node['note']}"
            if node.get("cost"):
                tail += f" · {node['cost']:.2f}"
        lines.append(f"  {prefix}{tag} {node['id']} {node['question']}{tail}")
        for kid in sorted(kids, key=lambda k: k["id"]):
            walk(kid, prefix + "   ")

    walk(fork["nodes"][0], "")
    if fork.get("decision"):
        d = fork["decision"]
        lines.append(f"  ⇒ 已定：{d['arm']}（{d['by']}：{d['reason']}）")
    else:
        lines.append("  ⇒ 未定：用户未选，等 close 时按默认臂继续")
    return "\n".join(lines)


def choose(repo, task_id, fork_id, arm=None, by="user", reason="", redo=False):
    path, fork = load(repo, task_id, fork_id)
    if fork.get("decision") and not redo:
        raise ForkError(
            f"这棵树已经定了：{fork['decision']['arm']}",
            fix="要换臂加 `--redo` 并写明理由（改判留痕，⛔ 不许静默覆盖）",
        )
    if fork.get("decision") and redo and not reason:
        raise ForkError("改判必须写理由", fix="`--reason \"原臂在 X 上不成立\"`")
    if arm is None:
        node = pick_default(fork)
        arm, by = node["id"], "crew-default"
        reason = reason or "按 score_leaf 自动挑：过闸优先、告警少、预算省"
    else:
        node = next((n for n in fork["nodes"] if n["id"] == arm), None)
        if node is None:
            raise ForkError(f"没有这一臂：{arm}")
        if children(fork, arm):
            raise ForkError(f"{arm} 不是叶子", fix="只能选叶子")
    prev = fork.get("decision") or {}
    fork["decision"] = {"arm": node["id"], "by": by, "reason": reason, "ts": _now(),
                        "state": node["status"], "note": node.get("note", "")}
    save(path, fork)
    if by == "user":
        # 只记「人真的选了」的这一半；默认臂那一步不记，否则改判率会被自己灌水
        prev_arm = prev.get("arm")
        prev_node = next((n for n in fork["nodes"] if n["id"] == prev_arm), None) if prev_arm else None
        append_stat(repo, {
            "ts": _now(), "task": task_id, "fork": fork_id,
            "question": fork.get("question", ""),
            "default_arm": prev_arm, "chosen_arm": node["id"], "by": "user",
            "default_tags": (prev_node or {}).get("tags", []),
            "chosen_tags": node.get("tags", []),
            "predicted_arm": (fork.get("prediction") or {}).get("arm"),
            "predicted_why": (fork.get("prediction") or {}).get("why"),
        })
    return path, fork


def close(repo, task_id, fork_id, reason=""):
    """收束：用户没选就按默认臂继续，并把「待用户复核的选择题」摊开。

    ⛔ 收束不等于定案：`decision.by` 会写成 crew-default，出口必须带一张选择题。
    """
    path, fork = load(repo, task_id, fork_id)
    if not fork.get("decision"):
        choose(repo, task_id, fork_id, arm=None, by="crew-default",
               reason=reason or "用户未决策，按船内默认臂继续（可随时改判）")
        path, fork = load(repo, task_id, fork_id)
    d = fork["decision"]
    arms = [n for n in leaves(fork)]
    if not fork.get("prediction"):
        arm, why = predict(fork, prior_scores(repo))
        if arm:
            fork["prediction"] = {"arm": arm, "why": why, "at": _now()}
            save(path, fork)
    choice_block = [f"这棵树已按默认臂 {d['arm']} 继续，全树在此，供你复核："]
    for n in arms:
        tag = {"gates_pass": "过闸", "gates_warn": "有告警", "gates_fail": "未过闸",
               "infeasible": "判不可行", "pending": "未做"}.get(n["status"], n["status"])
        choice_block.append(
            f"  {n['id']}　{n['question']}　→ {tag}"
            + (f"（{n['note']}）" if n.get("note") else "")
        )
    # 被放弃的那一臂要点名（A·#8，2026-11-27 加）：只改输出文本，
    # ⛔ score_leaf 与 decision.by 语义不动。为什么要点名：人复核时最想知道的是
    # 「另一条路为什么没走」，而不是「还有几条路」。
    losers = [n for n in arms if n["id"] != d["arm"]]
    if losers:
        choice_block.append("被放弃的臂（点名，带理由与当时预判）：")
        pred = fork.get("prediction") or {}
        for n in losers:
            tag = {"gates_pass": "过闸", "gates_warn": "有告警", "gates_fail": "未过闸",
                   "infeasible": "判不可行", "pending": "未做"}.get(n["status"], n["status"])
            why = f"；当时预判：{pred['why']}" if pred.get("why") else "；当时未预登记"
            choice_block.append(
                f"  ✗ {n['id']}　{n['question']}　→ {tag}"
                + (f"（{n['note']}）" if n.get("note") else "")
                + why
            )
    if fork.get("prediction"):
        choice_block.append("预判（已预登记，事后⛔ 不改）：" + fork["prediction"]["why"])
    choice_block.append(f"要换臂：`aurora forks choose --task {task_id} --fork {fork_id} --arm <id> --redo --reason \"…\"`")
    return fork, "\n".join(choice_block)


def summary(repo, task_id):
    out = []
    for path in list_forks(repo, task_id):
        fork = json.loads(path.read_text(encoding="utf-8"))
        d = fork.get("decision")
        out.append({
            "fork": fork["id"], "question": fork["question"],
            "leaves": [{"id": n["id"], "state": n["status"], "note": n.get("note", "")}
                       for n in leaves(fork)],
            "decision": d["arm"] if d else None,
            "decided_by": d["by"] if d else None,
        })
    return out

# ─────────────────────────────────────────────────────────────────────────────
# 费效比与预判（2026-11-26 第二版：参照禅院塔 §2.141／§2.197 与教院塔的「预登记→隔期对账」）
#
# 为什么要有这一段：分叉不是免费的。两臂都能跑，但闸要跑两遍、评审要坐两席、上下文要读两遍。
# 如果单臂本来就有 90% 的概率一次过闸，分叉是拿确定的成本换一点点保险——不划算。
# 反过来，若「选错」这事的代价远大于一臂的成本（比如口径落在家长可见的文案里、错了要整份重做），
# 那分叉就是便宜的保险。**这条边界必须用数字判，不能凭感觉。**
#
# 参照：
#   - 禅院塔 §2.141：探测按「信息增益 ÷ 代价」排序，拿到证据就停——分叉也是一种「探另一条路」的探测。
#   - 禅院塔 §2.197：比价要比「做完一件事的总开销」，含返工，⛔ 不比单价。
#   - 教院塔：预测是**预登记**，先写下来再兑现；事后改口不算数，只能隔期对账。
# ─────────────────────────────────────────────────────────────────────────────

STATS_NAME = "forks.json"


def stats_path(repo):
    return Path(repo) / ".aurora" / STATS_NAME


def load_stats(repo):
    path = stats_path(repo)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except ValueError:
        return []


def append_stat(repo, record):
    rows = load_stats(repo)
    rows.append(record)
    path = stats_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def override_rate(repo):
    """历史里「用户最终没按默认臂走」的比例。样本不足时返回 None，⛔ 不拿 1 次就定率。"""
    rows = [r for r in load_stats(repo) if r.get("by") == "user" and r.get("default_arm")]
    if len(rows) < 3:
        return None, len(rows)
    overrides = sum(1 for r in rows if r.get("chosen_arm") != r.get("default_arm"))
    return overrides / len(rows), len(rows)


def advise(repo, p=None, cost_arm=1.0, rework=None, book=0.15, silent=True, budget=None):
    """回一个「这次该分叉还是单臂直接走」，并给出算式，⛔ 不给结论不给数。

    p＝单臂会选错（口径不合用户的意）的概率；rework＝选错后返工的总开销（以单臂成本为单位）；
    book＝分叉的簿记成本（树文件、日志、选择题），很小但不是零。

    算式口径是 禅院塔 §2.197 判据⑤（公式正本归塔，本处只执行）；§2.197 ④＋§2.394 判据④要求
    **每个参数都写明来源**：p 与返工倍数各自标「实测」还是「假定」，⛔ 拿数字躺在算式里冒充实测。
    """
    if p is None:
        measured, n = override_rate(repo)
        p = measured if measured is not None else 0.5
        p_src = (f"历史改判率 {p:.2f}（n={n}）" if measured is not None
                 else "历史样本不足，按 0.5 先假定")
    else:
        p_src = "命令行给定"
    if rework is None:
        rework, rework_src = 2.0, "未实测，按 2.0 假定"
    else:
        rework_src = "命令行给定"
    if not silent:
        # 能被闸当场抓住的错，返工只是一轮重跑：代价小，分叉几乎总是不划算
        if rework > 1.0:
            rework_src += "（闸能抓住，压到 1）"
        rework = min(rework, 1.0)
    cost_single = 1.0 + p * rework
    cost_fork = BINARY + book
    verdict = "分" if cost_fork < cost_single else "不分"
    why = f"临界 p＝{(cost_fork - 1.0) / rework:.2f}，低于它就别分"
    broke = budget is not None and budget < cost_fork * cost_arm
    if broke:
        verdict = "不分"          # 预算不够时，禁币结论必须覆盖算式结论，⛔ 不能两句并存
        why = f"⛔ 预算 {budget:g} 不够两臂（需要 {cost_fork * cost_arm:.2f}）；算式上本可"
    lines = [
        f"算式（单位＝单臂成本 {cost_arm:g}）：",
        f"  单臂总开销 = 1 + p×返工 = 1 + {p:.2f}×{rework:g} = {cost_single:.2f}",
        f"  分叉总开销 = {BINARY} + 簿记 = {BINARY} + {book:g} = {cost_fork:.2f}",
        f"  p 来源：{p_src}；返工倍数 {rework:g} 来源：{rework_src}"
        f"；错能被闸抓住？{'否（静默错）' if silent else '是'}",
    ]
    if broke:
        lines.append(f"⇒ 不分（{why}）")
    else:
        lines.append(f"⇒ {verdict}（{why}）")
    if verdict == "不分":
        lines.append("做法：走「最可能被你留下」的那一臂，出口写一句「另一条路是 X，一句话就能改回来」——"
                     "⛔ 不假装自己分叉过。")
    return verdict, "\n".join(lines)


def prior_scores(repo):
    """按标签学「用户倾向」：把每次用户亲手改判的目标标签记一分，分母是该标签出现次数。

    ⛔ 这不叫偏好模型，叫**历史计数**。样本少就平滑，⛔ 不许拿 1 次改判推出「你喜欢 X」。
    """
    rows = [r for r in load_stats(repo) if r.get("by") == "user"]
    hit, seen = {}, {}
    for r in rows:
        # 分母＝该标签「在两臂上出现过」的次数，分子＝「用户选了带它的那一臂」的次数。
        # ⛔ 只数默认臂会把分母算小、命中率虚高到 2.5（自检抓出来过）。
        for tag in set(r.get("default_tags", [])) | set(r.get("chosen_tags", [])):
            seen[tag] = seen.get(tag, 0) + 1
        for tag in r.get("chosen_tags", []):
            hit[tag] = hit.get(tag, 0) + 1
    return {tag: ((hit.get(tag, 0) + 0.5) / (seen.get(tag, 0) + 1.0), seen.get(tag, 0))
            for tag in sorted(seen)}


def predict(fork, prior=None):
    """预判用户会选哪一臂。⛔ 只作 tie-break：闸结果永远优先，先验不许把红的说成绿的。"""
    pool = [n for n in leaves(fork) if n["status"] in ("gates_pass", "gates_warn")]
    if not pool:
        return None, "没有过闸的臂，⛔ 不预判（先解决题面，别猜人会选哪个烂的）"
    if not prior:
        return None, "没有历史标签，⛔ 不硬猜；想让我学，就在 split 时给两臂打标签（--ta／--tb）"
    def prior_score(n):
        tags = n.get("tags") or []
        if not tags:
            return 0.0
        return max(prior.get(t, (0.5, 0))[0] for t in tags)
    best = max(pool, key=lambda n: (prior_score(n), -_warn_weight(n["status"])))
    tags = best.get("tags") or []
    why = "、".join(f"{t}（历史 {prior.get(t, (0.5, 0))[1]} 次，命中率 {prior.get(t, (0.5, 0))[0]:.2f}）"
                  for t in tags) or "无标签"
    return best["id"], f"预判你会选 {best['id']}「{best['question']}」——依据：{why}"


def audit(repo):
    """隔期对账：预登记过的预判准不准，攒够样本再谈「我懂你」。"""
    rows = [r for r in load_stats(repo) if r.get("by") == "user"]
    judged = [r for r in rows if r.get("predicted_arm")]
    hits = [r for r in judged if r["predicted_arm"] == r.get("chosen_arm")]
    default_kept = [r for r in rows if r.get("chosen_arm") == r.get("default_arm")]
    return {
        "decisions": len(rows),
        "default_kept": len(default_kept),
        "override_rate": round(1 - len(default_kept) / len(rows), 3) if rows else None,
        "predicted": len(judged),
        "predicted_hit": len(hits),
        "predicted_hit_rate": round(len(hits) / len(judged), 3) if judged else None,
        "tag_prior": {t: round(v[0], 2) for t, v in prior_scores(repo).items()},
    }
