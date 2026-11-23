#!/usr/bin/env python3
"""天明渡 · 首次接入向导（setup wizard）。

骨架照文林箧 setup.sh（5 段：体检 / 采集 / 探测 / 落地 / 下一步），两条硬规矩照抄：
  · **取值走命名参数，不按问答顺序**：插一问就会让管道喂进来的答案静默错位。
    所以每个必填项都有对应 flag；`--yes` 完全不提问；非 TTY 自动等同 `--yes` 并明说一句。
  · **先探测再落盘**：git / 路径 / 卡结构先验，失败给分层判据；`--dry-run` 的闸在
    真正写文件的那一层，并打印前后计数验收。

⛔ 本向导不收集任何凭据、不写 token、不跑外部实现命令。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
try:
    import aurora  # 复用同一套卡校验，避免两处判据漂移
except Exception:  # pragma: no cover
    aurora = None

STORE = ".aurora"
DEMO_ID = "hello-aurora"


def hdr(text):
    print(f"\n── {text} ─────────────────────────────")


def ok(text):
    print(f"  ✓ {text}")


def no(text):
    print(f"  ✗ {text}")


def warn(text):
    print(f"  ! {text}")


def dim(text):
    print(f"    {text}")


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=str(repo), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, timeout=30)


def demo_card(allowed, protected, implement=None):
    return {
        "id": DEMO_ID,
        "name": "Hello Aurora",
        "description": "接入演示卡：写一个文件，让它真的走完一次航次。跑通后可删。",
        "acceptance": ["worktree 内出现 aurora-demo.txt，且内容是 done"],
        "allowed_paths": allowed,
        "protected_paths": protected,
        "goal": "一次完整航次结束在 ready_to_commit，并且你能在 receipt 里读到四条证据。",
        "goal_check": "python3 -c \"import pathlib,sys; sys.exit(0 if pathlib.Path('aurora-demo.txt').read_text().strip()=='done' else 1)\"",
        "implement_command": implement or (
            "python3 -c \"from pathlib import Path; Path('aurora-demo.txt').write_text('done\\n')\""),
        "build_command": "python3 -c \"print('build ok')\"",
        "test_command": "python3 -c \"import pathlib,sys; sys.exit(0 if pathlib.Path('aurora-demo.txt').exists() else 1)\"",
        "review_commands": ["python3 -c \"print('review ok')\""],
        "max_attempts": 3,
        "timeout_seconds": 120,
        "cost_ceiling": 1.0,
    }


def stub_gaps(card):
    """草卡还缺哪几格（1.8.1 加）。

    首航问话问不到「你的仓库怎么编译」，所以 build/test/acceptance 只能留 TODO。
    问题是这三格一扫眼看不出来：卡长得齐、字段全有，一 init 就被拒才发现。
    这里把缺口当场点出来，⛔ 不猜命令该怎么写。
    """
    gaps = []
    for field in ("build_command", "test_command"):
        if "TODO" in str(card.get(field, "")):
            gaps.append(f"{field} 还是 TODO")
    for item in card.get("acceptance", []):
        if "TODO" in str(item):
            gaps.append("acceptance 还是 TODO（要写成可观察结果）")
            break
    if int(card.get("max_attempts", 1)) > 1 and not card.get("fix_command"):
        gaps.append("没有 fix_command ⇒ max_attempts 实际只跑 1 次")
    return gaps


def card_from_roles(allowed, protected, sailor, captain, sailor_fix=None, mate=None,
                    second=None, goal_check=None, goal=None, task_id="first-sail", note_commands=None):
    """把「水手／船长／大副／二副」翻译成卡字段（2026-11-23 加）。

    硬边界：**只有船长进 `review_commands`（有通过权）**；大副二副只进 `panel_commands`
    （分歧闸触发时才开、只检测不裁决）。三席全塞进 review 会让每张卡都要求三方全过——
    更慢更贵，且不等于更可靠。
    水手必须给「首轮实现」；`sailor_fix` 可空，空则 max_attempts 实际只跑一次。
    """
    if not sailor:
        raise ValueError("水手（implement_command）必填")
    if not captain:
        raise ValueError("船长（review_commands[0]）必填：没他就 reviews_pass 恒 False")
    panel = [item for item in (mate, second) if item]
    if len(panel) > 2:
        raise ValueError("大副二副最多各一席（panel_commands 最多 3 席含扩展位）")
    card = {
        "id": task_id,
        "name": "First sail",
        "description": "首航卡：由首航问话生成，字段名即角色。保存前把 build/test 换成真命令。",
        "acceptance": ["TODO：写成可观察结果，不要写「命令 exit 0」"],
        "allowed_paths": allowed,
        "protected_paths": protected,
        "implement_command": sailor,
        "build_command": "TODO：编译或静态检查命令",
        "test_command": "TODO：能覆盖 acceptance 的测试命令",
        "review_commands": [captain],
        "max_attempts": 3,
        "timeout_seconds": 1800,
        "cost_ceiling": 5.0,
    }
    if sailor_fix:
        card["fix_command"] = sailor_fix
    if panel:
        card["panel_commands"] = panel
    if goal:
        card["goal"] = goal
    if goal_check:
        if not goal:
            raise ValueError("给了 goal_check 就要给 goal（两者同时存在）")
        card["goal_check"] = goal_check
    if note_commands:
        card["_role_note"] = note_commands
    return card


def first_run_doc(repo, cards, jobs):
    lines = [
        "# 天明渡 · 首次接入说明",
        "",
        "本文件由 `scripts/setup.py` 生成，说明这台仓库上 `.aurora/` 是什么、接下来怎么用。",
        "",
        "## 已接入的东西",
        "",
        f"- 仓库根：`{repo}`",
        f"- 任务集：`.aurora/tasks.json`（{len(cards)} 张卡）",
        "- 卡目录：`.aurora/tasks/<id>/`（state 真源是 `task.json`，证据在 `evidence/`）",
        "",
        "## 卡上只留这几件事",
        "",
        "1. `acceptance` 写成**可观察结果**，不要写「命令 exit 0」。",
        "2. 声明了 `goal` 就必须给 `goal_check`，否则停在 `missing_check`。",
        "3. `allowed_paths` 之外的任何写入都会阻断 `ready_to_commit`。",
        "4. `feedback_command` 只收建议，不进裁决；它的产物是 `evidence/feedback.md`。",
        "",
        "## 三条命令",
        "",
        "```bash",
        f"python3 scripts/aurora.py --repo {repo} dry-run",
        f"python3 scripts/aurora.py --repo {repo} run --task {DEMO_ID}",
        f"python3 scripts/aurora.py --repo {repo} status --task {DEMO_ID}",
        "```",
        "",
        "多张互不干扰的卡可并行（只到 `ready_to_commit`，提交仍逐卡人工）：",
        "",
        "```bash",
        f"python3 scripts/aurora_parallel.py --repo {repo} --jobs {jobs}",
        "```",
        "",
        "## 装不进来看这三样",
        "",
        "1. `python3 scripts/selftest.py` —— 离线 48 例，不联网、不改你的仓库。",
        "2. `python3 scripts/aurora.py --repo <repo> dry-run` —— 只读，列出卡与状态。",
        "3. `.aurora/tasks/<id>/loop.log` —— 每次航次一行，卡住时从这里看最后一句。",
        "",
        "⛔ 本向导不写凭据、不跑你的实现命令；`implement_command` 由你自己填。",
        "",
    ]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description="Aurora first-run setup wizard")
    p.add_argument("--repo", default=".", help="仓库根（默认当前目录）")
    p.add_argument("--from", dest="source", default=None, help="从已有 tasks.json 导入卡片")
    p.add_argument("--no-tasks", action="store_true", help="只建目录与说明，不写卡")
    p.add_argument("--implement", default=None, help="演示卡的实现命令（默认写一个文件）")
    p.add_argument("--allow", default=None, help="allowed_paths，逗号分隔（默认 aurora-demo.txt）")
    p.add_argument("--protect", default="", help="protected_paths，逗号分隔")
    p.add_argument("--jobs", type=int, default=2, help="并行说明里建议的并发数（默认 2）")
    p.add_argument("--yes", action="store_true", help="不提问；缺项直接报错")
    p.add_argument("--dry-run", action="store_true", help="只打印计划，不写文件")
    p.add_argument("--no-probe", action="store_true", help="跳过探测")
    p.add_argument("--no-selftest", action="store_true", help="跳过自检")
    p.add_argument("--force", action="store_true", help="已接入时仍重跑（保留你自己加的卡）")
    p.add_argument("--interview", action="store_true",
                   help="跑「首航问话」：按角色问水手/船长/大副/二副，生成 .aurora/first-sail.json 草卡")
    p.add_argument("--sailor", default=None, help="水手：首轮实现命令（implement_command）")
    p.add_argument("--sailor-fix", default=None, help="水手：修自己上一轮的命令（fix_command，可空）")
    p.add_argument("--captain", default=None, help="船长：主评审命令（review_commands[0]，有通过权）")
    p.add_argument("--mate", default=None, help="大副：次评审命令（panel_commands[0]，无通过权）")
    p.add_argument("--second-mate", dest="second_mate", default=None,
                   help="二副：第三席命令（panel_commands[1]，无通过权）")
    p.add_argument("--goal-check", dest="goal_check", default=None, help="靠岸验货：goal_check 命令（需同时给 --goal）")
    p.add_argument("--goal", default=None, help="靠岸验货的人类可读终局描述（与 --goal-check 成对）")
    args = p.parse_args()

    assume_yes = args.yes
    if not sys.stdin.isatty() and not assume_yes:
        warn("stdin 不是终端：按 --yes 处理（缺的必填项会直接报错，不写空值）")
        assume_yes = True

    repo = Path(args.repo).resolve()
    print("\n天明渡 · 首次接入向导  （Aurora）")
    dim("本向导只做三件事：体检依赖、采集卡与路径、写配置并验证。")
    dim("⛔ 不收集凭据，不跑你的实现命令。")

    # ── 1/5 体检 ─────────────────────────────────────────────
    hdr("1/5 体检")
    blockers = []
    py = "%d.%d" % sys.version_info[:2]
    if sys.version_info[:2] >= (3, 8):
        ok(f"python3 {py}")
    else:
        no(f"python3 {py} 太旧（要 ≥3.8）")
        blockers.append("python3 版本太旧")

    if shutil.which("git"):
        ok("git " + (git(repo, "--version").stdout.strip().replace("git version ", "") or "?"))
    else:
        no("找不到 git（本件全部工作都在 worktree 里）")
        blockers.append("缺 git")

    top = git(repo, "rev-parse", "--show-toplevel")
    if top.returncode == 0:
        toplevel = Path(top.stdout.strip())
        ok(f"git 仓库：{toplevel}")
        if toplevel != repo:
            warn(f"--repo 给的是子目录，worktree 会建在 {toplevel}；建议直接用仓库根")
    else:
        no("这里不是 git 仓库（或不在工作区内）")
        dim("判据：git -C <路径> rev-parse --show-toplevel / git status --short")
        blockers.append("不是 git 仓库")

    initialized = (repo / STORE / "tasks.json").exists()
    if initialized:
        ok(f"已接入过：{repo / STORE / 'tasks.json'}")
        if not args.force:
            no("重复接入会覆盖卡集。确认要重配就加 --force（会保留你自己加的卡）。")
            return 3
    else:
        ok("还没接入过（本向导会新建 .aurora/）")

    if blockers:
        print()
        no("还差前置条件，先修再跑：")
        for item in blockers:
            dim(f"- {item}")
        return 2

    # ── 2/5 采集 ─────────────────────────────────────────────
    hdr("2/5 采集")
    allowed = [p.strip() for p in (args.allow or "aurora-demo.txt").split(",") if p.strip()]
    protected = [p.strip() for p in args.protect.split(",") if p.strip()]
    if not allowed:
        no("--allow 为空：卡必须有 allowed_paths")
        return 2
    ok(f"allowed_paths: {', '.join(allowed)}")
    ok(f"protected_paths: {', '.join(protected) if protected else '（空）'}")
    if repo.joinpath(*allowed[0].split("/")).exists() and args.allow is None:
        ok("演示目标文件已存在；演示卡会覆盖它，跑通后可以删掉这张卡")
    dim("卡是 JSON；字段清单见 .aurora/FIRST_RUN.md（落地后生成）")

    for tool, note in (("magpie", "网关接口：命令侧可用 $AURORA_MODEL_GROUP 按阶段选组"),
                       ("claude", "可作 implement_command 的外部执行器"),
                       ("codex", "可作 implement_command 的外部执行器")):
        path = shutil.which(tool)
        if path:
            ok(f"{tool} → {path}（{note}）")

    # ── 3/5 探测 ─────────────────────────────────────────────
    hdr("3/5 探测")
    if args.dry_run or args.no_probe:
        dim("（跳过探测）")
    else:
        status = git(repo, "status", "--porcelain")
        if status.returncode == 0 and status.stdout.strip():
            dirty = len(status.stdout.strip().splitlines())
            warn(f"工作区有 {dirty} 个未提交改动；航次从 HEAD 检出，这些不会进 worktree")
        elif status.returncode == 0:
            ok("工作区干净（航次从 HEAD 检出）")
        wt = repo / STORE / "worktrees"
        if not args.dry_run:
            wt.mkdir(parents=True, exist_ok=True)
            ok(f"worktree 目录可写：{wt}")
        if not args.no_selftest and not args.dry_run:
            r = subprocess.run([sys.executable, str(HERE / "selftest.py")],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            tail = [ln for ln in r.stdout.splitlines() if ln.startswith("SUMMARY")]
            if r.returncode == 0 and tail:
                ok(f"离线自检通过：{tail[-1]}")
            else:
                warn("自检没过——多半是环境问题，先把 selftest 修好再上真卡")
                dim("python3 scripts/selftest.py")

    # ── 3.5 首航问话（可选）── 把角色翻成卡字段，产出草卡，⛔ 不直接塞进 tasks.json
    hdr("3.5 首航问话")
    role_card = None
    if args.interview or any([args.sailor, args.captain, args.mate, args.second_mate, args.sailor_fix, args.goal_check]):
        dim("问之前先说四件事：")
        dim("  ① 角色是一条命令，不是模型名（model_group 只是原样交给网关的标签）")
        dim("  ② 只有船长有通过权（进 review_commands）；大副二副只进分歧席，只在分歧闸开、不裁决")
        dim("  ③ 水手要给两条：首次实现 + 修自己上一轮（只给一条，max_attempts 等于白设）")
        dim("  ④ 每问都能跳过；缺船长这张卡永远到不了 ready")
        missing = [flag for flag, val in (("--sailor", args.sailor), ("--captain", args.captain)) if not val]
        if assume_yes and missing:
            # 非交互时必填题没有默认可给：以前这里落到 ValueError 上一句「没填全」，
            # 用户既不知道缺哪项也不知道怎么补。现在直接说清，且不产半张卡。（1.8.1）
            no(f"非交互环境（--yes 或非 TTY）答不了必填题，缺：{', '.join(missing)}")
            dim("要生成草卡，用命名参数一次给全：")
            dim(f"  python3 scripts/setup.py --repo {repo} --interview --sailor \"<首次实现命令>\" "
                "--captain \"<评审命令>\" [--sailor-fix ...] [--mate ...] [--second-mate ...]")
            role_card = None
        else:
            def _ask(question, default=None, allow_empty=True):
                if assume_yes:
                    return default
                suffix = f"（回车＝{default}）" if default else "（回车＝不要）"
                try:
                    answer = input(f"  {question} {suffix}").strip()
                except EOFError:
                    return default
                if not answer:
                    if allow_empty:
                        return default
                    no("这一项必填，不能空着")
                    return _ask(question, default, allow_empty)
                return answer

            sailor = args.sailor or _ask("Q1 水手：首轮实现命令？", allow_empty=False)
            sailor_fix = args.sailor_fix if args.sailor_fix is not None else _ask("Q1b 水手：它自己上一轮没过时怎么修？")
            captain = args.captain or _ask("Q2 船长：主评审命令？（只看退出码）", allow_empty=False)
            mate = args.mate if args.mate is not None else _ask("Q3 大副：分歧时第二眼？")
            second_mate = args.second_mate if args.second_mate is not None else _ask("Q4 二副：第三席？")
            goal = args.goal
            goal_check = args.goal_check
            if not goal and not goal_check and not assume_yes:
                goal = _ask("Q5 靠岸验货：这条改动在真实用户路径上怎么算生效（人读描述）？")
                if goal:
                    goal_check = _ask("Q5b 验货命令？")
            try:
                role_card = card_from_roles(allowed, protected, sailor, captain, sailor_fix,
                                            mate, second_mate, goal_check, goal)
                ok("角色已翻成卡字段：水手→implement/fix，船长→review_commands（唯一通过权），大副二副→panel_commands")
            except ValueError as exc:
                no(f"角色没填全：{exc}")
                role_card = None
    else:
        dim("（跳过；要按角色生成首航卡就加 --interview）")

    # ── 4/5 落地 ─────────────────────────────────────────────
    hdr("4/5 写配置")
    store = repo / STORE
    target = store / "tasks.json"
    existing = {"tasks": []}
    if target.exists():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            warn("现有 tasks.json 解析失败；会先备份再重写")
            existing = {"tasks": []}
    old_cards = existing.get("tasks") or []
    old_ids = {c.get("id") for c in old_cards}

    if args.no_tasks:
        new_cards = []
    elif args.source:
        src = Path(args.source)
        if not src.is_absolute():
            src = repo / src
        if not src.exists():
            no(f"导入文件不存在：{src}")
            return 2
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
            new_cards = data.get("tasks") if isinstance(data, dict) else data
        except Exception as exc:
            no(f"导入文件不是合法 JSON：{exc}")
            return 2
        if not isinstance(new_cards, list) or not new_cards:
            no("导入文件里没有 tasks 列表")
            return 2
    else:
        new_cards = [demo_card(allowed, protected, args.implement)]

    merged, replaced, skipped = [], [], []
    for card in new_cards:
        if not isinstance(card, dict):
            no("卡片不是对象，跳过一张")
            continue
        cid = card.get("id")
        if cid in old_ids:
            if args.force:
                merged = [c for c in merged if c.get("id") != cid]
                replaced.append(cid)
            else:
                skipped.append(cid)
                continue
        merged.append(card)
    kept = [c for c in old_cards if c.get("id") not in {m.get("id") for m in merged}]
    final_cards = merged + kept

    if aurora is not None:
        for card in final_cards:
            try:
                aurora.validate_task(card)
            except Exception as exc:
                no(f"卡 {card.get('id')} 未通过校验：{exc}")
                return 2
        ok(f"{len(final_cards)} 张卡通过结构校验")

    if role_card is not None:
        stub = store / "first-sail.json"
        if args.dry_run:
            dim(f"将写入草卡 {stub}（{role_card['id']}，字段名即角色）")
        else:
            store.mkdir(parents=True, exist_ok=True)
            stub.write_text(json.dumps({"tasks": [role_card]}, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")
            ok(f"已写草卡 {stub}：把 build/test/acceptance 的 TODO 换成真命令，再 init --file")
            gaps = stub_gaps(role_card)
            if gaps:
                warn(f"这张草卡现在还缺 {len(gaps)} 格，直接 init 会被前置预检拒：")
                for gap in gaps:
                    dim(f"  - {gap}")
            print(f"     python3 scripts/aurora.py --repo {repo} init --file .aurora/first-sail.json")

    if args.dry_run:
        dim(f"将写入 {target}：{len(old_cards)} → {len(final_cards)} 张卡")
        for card in final_cards:
            dim(f"- {card.get('id')}: {card.get('description', '')[:40]}")
        dim("将写入 .aurora/FIRST_RUN.md")
        dim("干跑结束，什么都没改。去掉 --dry-run 再跑一次即落地。")
        return 0

    store.mkdir(parents=True, exist_ok=True)
    if target.exists():
        bak = target.with_name(f"tasks.json.bak-{time.strftime('%Y%m%d%H%M%S')}")
        shutil.copy2(target, bak)
        dim(f"已备份旧卡集 → {bak}")
    tmp = target.with_name(f"tasks.json.tmp.{os.getpid()}")
    tmp.write_text(json.dumps({"tasks": final_cards}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(target)
    if replaced:
        ok(f"按 --force 替换：{', '.join(replaced)}")
    if skipped:
        warn(f"跳过同名卡（要改就加 --force）：{', '.join(skipped)}")
    ok(f"任务集：{len(old_cards)} → {len(final_cards)} 张卡 → {target}")

    (store / "FIRST_RUN.md").write_text(first_run_doc(repo, final_cards, args.jobs), encoding="utf-8")
    ok("已写 .aurora/FIRST_RUN.md")

    # ── 5/5 下一步 ───────────────────────────────────────────
    hdr("5/5 下一步")
    if final_cards:
        print(f"  发车前先看    python3 scripts/aurora.py --repo {repo} dry-run")
        print(f"  跑演示卡      python3 scripts/aurora.py --repo {repo} run --task {DEMO_ID}")
        print(f"  看状态真源    python3 scripts/aurora.py --repo {repo} status --task {DEMO_ID}")
        print(f"  多卡并行      python3 scripts/aurora_parallel.py --repo {repo} --jobs {args.jobs}")
        if role_card is not None:
            print(f"  首航草卡      .aurora/first-sail.json（改掉 TODO 后 init --file）")
    else:
        print("  已建目录与说明，没写卡；把自己写的 tasks.json 放进 .aurora/ 后跑 dry-run")
    print("\n  装不进来看这三样：")
    print("    1) python3 scripts/selftest.py            离线 43 例")
    print("    2) .aurora/FIRST_RUN.md                   卡字段与命令清单")
    print("    3) .aurora/tasks/<id>/loop.log             卡住时看最后一行")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
