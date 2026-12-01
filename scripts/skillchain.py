"""连锁触发（1.30.11）：把「这张卡该读哪几卷技能」算出来，递到实现器手里。

⛔ 本件只递位置，不读技能正文、不进 `ready` 合取——技能是参考资料，证据才是裁决。

三种关系（⛔ 别压成一张扁平清单，否则一条卡会挂上一堆无关卷）：
  `touches` 卡要改这个技能的地盘（`allowed_paths` 落在 `skills/<X>/` 里）——
            该挂的是**这个技能自己的自检**，不是它的排版／设计正文；
  `applies` 卡里点名了这个技能（“按罗蛇规范排”）——挂正文；
  `mentions` 只是名字出现过而无从判断用途——本版并入 `applies`，但 `why` 写清是「卡里提到」。

匹配只做两件确定的事：路径前缀、名字命中。⛔ 不做关键词猜“产出物类型”——
那需要模型判断，属于 opt-in 的另一档，误报代价不对称（多带一卷＝几千 token＋把实现器带偏，
漏带＝它自己也会翻技能目录）。

技能的索引来自**磁盘**（`skills/*/SKILL.md` 的 front matter），或一份随发布包走的
`chain.manifest.json`。⛔ 白名单不是常量：加一个技能目录＝自动进索引，不用改代码。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

MANIFEST_NAME = "chain.manifest.json"
MAX_CHAIN = 3  # 一次最多挂三件：够用，且不会把实现器的上下文灌成技能目录

# 这些名字就算卡里提到也不挂：本件自身（改自己不需要“再去读自己”），以及只做路由的目录
SKIP_NAMES = {"天明渡Aurora"}


def _front_matter(text: str) -> dict:
    """取 SKILL.md 头部那段 `---` 里的 name／description。⛔ 不引 yaml 依赖，容错优先。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    body = []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        body.append(line)
    out, key = {}, None
    for line in body:
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m:
            key = m.group(1)
            value = m.group(2).strip()
            out[key] = value
            continue
        if key and line.startswith((" ", "\t")):
            out[key] = (out.get(key, "") + " " + line.strip()).strip()
    for k, v in list(out.items()):
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            out[k] = v[1:-1]
    return out


def aliases_of(name: str, directory: str) -> list[str]:
    """`来雪亭Lesciotia` → 来雪亭 / Lesciotia / 来雪亭Lesciotia。

    中文段按「首个非 ASCII 串」取，拉丁段取剩下的连续 ASCII 词——这是本库的双名制约定。
    """
    cand = {name, directory}
    cjk = re.findall(r"[\u4e00-\u9fff·]+", directory)
    latin = re.findall(r"[A-Za-z][A-Za-z0-9-]*", directory)
    cand.update(part for part in cjk if len(part) >= 2)
    cand.update(part for part in latin if len(part) >= 3)
    return sorted({item for item in cand if item})


def _entry_of(path: Path, skills_root: Path) -> dict | None:
    skill_md = path / "SKILL.md"
    if not skill_md.exists():
        return None
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    meta = _front_matter(text)
    name = (meta.get("name") or path.name).strip()
    desc = (meta.get("description") or "").strip()
    # 卡上的路径写法是 `<技能库目录名>/<技能目录>`（本库即 `skills/来雪亭Lesciotia`）。
    rel = "{}/{}".format(skills_root.name, path.name)
    return {
        "name": name,
        "dir": path.name,
        "path": rel,
        "kind": "skill",
        "description": desc,
        "aliases": aliases_of(name, path.name),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
    }


def scan(skills_root: Path) -> list[dict]:
    """扫一层 `skills/*/SKILL.md`。⛔ 不下钻：技能目录就是一层。"""
    skills_root = Path(skills_root)
    if not skills_root.is_dir():
        return []
    entries, seen = [], set()
    for child in sorted(skills_root.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        # ⛔ 跳过符号链接：本库里有 `agent-playbook -> 禅院塔Zojuta` 这类别名，
        # 顺着扫会把同一个技能算成两件（名字还跟目录对不上）。
        if child.is_symlink():
            continue
        real = child.resolve()
        if real in seen:
            continue
        seen.add(real)
        entry = _entry_of(child, skills_root)
        if entry:
            entries.append(entry)
    return entries


def load_manifest(where: Path) -> list[dict]:
    """读随发布包走的清单（`chain.manifest.json`）。坏清单直接拒，⛔ 不静默空跑。"""
    data = json.loads(Path(where).read_text(encoding="utf-8"))
    items = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("{}：清单里没有 skills 列表".format(where))
    out = []
    for item in items:
        if not isinstance(item, dict) or not item.get("name") or not item.get("path"):
            raise ValueError("{}：每条至少要 name 与 path".format(where))
        out.append({
            "name": item["name"],
            "dir": item.get("dir") or Path(item["path"]).name,
            "path": item["path"],
            "kind": item.get("kind") or "skill",
            "description": item.get("description") or "",
            "aliases": item.get("aliases") or aliases_of(item["name"], Path(item["path"]).name),
            "sha256": item.get("sha256") or "",
        })
    return out


def index(skills_root: Path, mode: str = "scan") -> list[dict]:
    """`scan`＝扫本地库；`manifest`＝只认清单（公开版）；`off`＝空。"""
    skills_root = Path(skills_root)
    if mode == "off":
        return []
    if mode == "manifest":
        manifest = skills_root / MANIFEST_NAME
        if manifest.exists():
            return load_manifest(manifest)
        return scan(skills_root)  # 清单缺了就按磁盘来，并在调用侧说明边界
    return scan(skills_root)


def _text_of(task: dict) -> str:
    parts = [str(task.get("id") or ""), str(task.get("description") or "")]
    parts += [str(item) for item in (task.get("acceptance") or [])]
    parts += [str(item) for item in (task.get("forbidden") or [])]
    return "\n".join(parts)


def match(task: dict, entries: list[dict], limit: int = MAX_CHAIN) -> list[dict]:
    """算这张卡该挂哪几件。返回 [{name, path, relation, why}]，最多 limit 件。

    ⛔ 只做确定的事：路径前缀（touches）、名字命中（applies）。
    ⛔ 不猜「产出物类型该用哪卷」——那要模型判断，误报代价不对称。
    """
    text = _text_of(task)
    hits, seen = [], set()
    for entry in entries:
        if entry["name"] in SKIP_NAMES:
            continue
        name, rel = entry["name"], entry["path"]
        # touches：卡要动的路径落在这个技能目录里
        for allowed in task.get("allowed_paths") or []:
            allowed_s = str(allowed).strip().lstrip("./")
            if not allowed_s:
                continue
            # 按「目录段」命中：`skills/X/scripts/a.py`、`./skills/X`、`X/a.py` 都算撞进 X 的地盘。
            # ⛔ 不用裸子串（`X` 会误吃 `XX`），两边都补斜杠再比。
            if allowed_s == rel or allowed_s.startswith(rel.rstrip("/") + "/") \
                    or ("/" + entry["dir"] + "/") in ("/" + allowed_s + "/"):
                hits.append({"name": name, "path": rel, "relation": "touches",
                             "why": "卡要动 {} 的地盘".format(allowed_s)})
                seen.add(name)
                break
        if name in seen:
            continue
        # applies：卡里点了名（中文名、拉丁名、整名都算）
        for alias in entry["aliases"]:
            if alias and alias in text:
                hits.append({"name": name, "path": rel, "relation": "applies",
                             "why": "卡里提到「{}」".format(alias)})
                seen.add(name)
                break
    hits.sort(key=lambda item: 0 if item["relation"] == "applies" else 1)
    return hits[:limit]


def gates_of(skill_dir: Path) -> list[str]:
    """这个技能自带的闸（touches 时给人看的那几条命令）。⛔ 只列存在的，不代跑。"""
    found = []
    scripts = Path(skill_dir) / "scripts"
    for name, label in (("check_limits.py", "体量闸"), ("selftest.py", "自检"),
                        ("check_skill.py", "结构闸"), ("selftest_view.py", "视图自检")):
        if (scripts / name).exists():
            found.append("{}（{}）".format(name, label))
    return found


def env_lines(chain: list[dict]) -> str:
    """`$AURORA_SKILLS` 的形状：一行一件 `名字｜路径｜关系｜为什么`。⛔ 不塞正文。"""
    return "\n".join("{}｜{}｜{}｜{}".format(item["name"], item["path"],
                                            item["relation"], item.get("why") or "")
                     for item in chain)


def build_manifest(skills_root: Path, extra: list[dict] | None = None,
                   note: str = "") -> dict:
    """打包时用：把本包带出去的技能扫成一份清单。加技能＝重跑本函数，⛔ 不改匹配器代码。"""
    entries = scan(skills_root)
    for item in extra or []:
        entries.append({
            "name": item["name"], "dir": item.get("dir") or Path(item["path"]).name,
            "path": item["path"], "kind": item.get("kind") or "cli",
            "description": item.get("description") or "",
            "aliases": item.get("aliases") or aliases_of(item["name"], Path(item["path"]).name),
            "sha256": item.get("sha256") or "",
        })
    return {
        "note": note or "本清单由 scripts/skillchain.py --build 生成；加技能请重跑，⛔ 手改易漂",
        "skills": [{key: entry[key] for key in
                    ("name", "dir", "path", "kind", "description", "aliases", "sha256")}
                   for entry in entries],
    }


def _cli(argv=None):
    import argparse
    import sys
    here = Path(__file__).resolve().parent
    default_root = here.parent.parent          # skills/ 目录（本技能的上上一层）
    ap = argparse.ArgumentParser(description="技能连锁索引：扫库／出清单／看匹配")
    ap.add_argument("--root", default=str(default_root), help="技能库根目录（默认本技能所在库）")
    ap.add_argument("--build", action="store_true", help="扫库并写 chain.manifest.json")
    ap.add_argument("--extra", default=None, help="额外条目 JSON（如 CLI 类），与扫到的合并")
    ap.add_argument("--list", action="store_true", help="列出索引（名字／别名／路径）")
    ap.add_argument("--card", default=None, help="给一张卡 JSON 文件，打印它会挂哪几件")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if args.build:
        extra = json.loads(Path(args.extra).read_text(encoding="utf-8")) if args.extra else None
        data = build_manifest(root, extra=extra)
        target = root / MANIFEST_NAME
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("WROTE {}（{} 条）".format(target, len(data["skills"])))
    if args.list:
        for entry in index(root, "scan"):
            print("{}\t{}\t{}".format(entry["name"], entry["dir"], entry["kind"]))
    if args.card:
        task = json.loads(Path(args.card).read_text(encoding="utf-8"))
        for item in match(task, index(root, "scan")):
            print("{}｜{}｜{}｜{}".format(item["name"], item["path"], item["relation"], item["why"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
