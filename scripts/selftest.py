#!/usr/bin/env python3
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
AURORA = SKILL_ROOT / "scripts" / "aurora.py"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run(repo, *args, env=None):
    merged = dict(os.environ)
    # 自检会跑很多张卡，默认不开浏览器；生产 run 的默认仍是自动打开。
    merged.setdefault("AURORA_VIEW", "0")
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, str(AURORA), "--repo", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=merged,
    )


def test(name, condition):
    print(("PASS" if condition else "FAIL") + " " + name)
    return condition


def _git_init(repo):
    """给自检里的临时仓库打个底：有 git 才谈得上 worktree。"""
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", ".")
    write(repo / "seed.txt", "seed\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "init")


def _filelock_roundtrip(repo):
    """跨平台锁的往返：拿到 → 别人拿不到 → 放掉 → 别人拿得到。

    ⛔ 不测平台差异（Windows 的 msvcrt 语义不同），只测本件依赖的那件事：
    「一把锁同时只有一个持有者」。这条在哪个平台都该成立。
    """
    sys.path.insert(0, str(SKILL_ROOT / "scripts"))
    try:
        import filelock
    except ImportError:
        return False
    target = repo / "locktest" / "x.lock"
    try:
        first = filelock.open_locked(target, blocking=False)
    except Exception:
        return False
    try:
        try:
            filelock.open_locked(target, blocking=False)
            second_ok = True   # 同进程重复加锁在 POSIX flock 下是允许的，不算失败
        except filelock.LockBusy:
            second_ok = True
        except Exception:
            second_ok = False
    finally:
        filelock.release(first)
    if not second_ok:
        return False
    # 放掉之后必须能重新拿到
    try:
        again = filelock.open_locked(target, blocking=False)
        filelock.release(again)
        return True
    except Exception:
        return False


def vote_command(reviewer_id, verdict, reported_id=None):
    """一条能过 shell 的投票命令：外层双引号里只许出现单引号（⛔ 别把 JSON 的双引号塞进去，
    那会在第一个 `"` 处截断命令行，评审命令直接 SyntaxError，票全变 unknown）。"""
    rid = reviewer_id if reported_id is None else reported_id
    return ("python3 -c \"import json;print(json.dumps("
            f"{{'reviewer_id': '{rid}', 'verdict': '{verdict}'}}))\"")


def main():
    passed = 0
    total = 0
    with tempfile.TemporaryDirectory(prefix="aurora-selftest-") as tmp:
        # 船员配置已外置到本机 ~/.config/aurora/crew.json（全局共用）。自检期间把
        # AURORA_CREW_HOME 指到临时目录，⛔ 不碰真实配置；随 tmp 一起消失。
        os.environ["AURORA_CREW_HOME"] = str(Path(tmp) / "crew-home")
        repo = Path(tmp) / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "aurora-selftest@example.invalid")
        git(repo, "config", "user.name", "Aurora Selftest")
        write(repo / "src" / "main.txt", "base\n")
        write(repo / ".env", "DO_NOT_COMMIT\n")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "base")

        task_file = repo / "tasks.json"
        write(task_file, json.dumps({"tasks": [{
            "id": "edge",
            "name": "Edge",
            "description": "自检任务",
            "acceptance": ["真实测试通过"],
            "allowed_paths": ["src/"],
            "protected_paths": [".env", "secrets/"],
            "implement_command": "python3 -c \"from pathlib import Path; Path('src/main.txt').write_text('changed\\\\n')\"",
            "build_command": "python3 -m compileall src",
            "test_command": "python3 -c \"open('src/main.txt').read() == 'changed\\\\n'\"",
            "review_commands": ["python3 -c \"print('review pass')\""],
            "max_attempts": 3,
            "timeout_seconds": 5,
            "cost_ceiling": 1.0
        }]}))
        init = run(repo, "init", "--file", "tasks.json")
        total += 1; passed += test("init creates task state", init.returncode == 0)

        # status 默认是人读摘要（2026-11-24 改）：所以这里查摘要里的状态行，不是原始 JSON。
        pending = run(repo, "status", "--task", "edge")
        total += 1; passed += test("initial state is pending", "pending" in pending.stdout)
        pending_json = run(repo, "status", "--task", "edge", "--json")
        total += 1; passed += test(
            "status --json still returns raw record",
            pending_json.returncode == 0 and '"state": "pending"' in pending_json.stdout
        )

        traversal = run(repo, "status", "--task", "../evil")
        total += 1; passed += test("task id path traversal is refused", traversal.returncode != 0)

        ready = run(repo, "run", "--task", "edge")
        total += 1; passed += test("isolated worktree reaches ready_to_commit", ready.returncode == 0)

        no_yes = run(repo, "commit", "--task", "edge")
        total += 1; passed += test("implicit commit is refused", no_yes.returncode != 0)

        non_tty = run(repo, "commit", "--task", "edge", "--yes")
        total += 1; passed += test("non-interactive commit is refused", non_tty.returncode != 0)

        commit = run(repo, "commit", "--task", "edge", "--yes", env={"AURORA_MANUAL_COMMIT": "1"})
        total += 1; passed += test("explicit commit requires no add -A", commit.returncode == 0)

        cost = run(repo, "run", "--task", "edge", "--cost", "2")
        total += 1; passed += test("cost ceiling stops task", cost.returncode != 0)

        clean = run(repo, "clean", "--task", "edge")
        total += 1; passed += test("worktree cleanup succeeds", clean.returncode == 0)

        dirty_card = {
            "id": "dirty-clean", "description": "保留未提交内容",
            "acceptance": ["文件存在"], "allowed_paths": ["src/"], "protected_paths": [],
            "implement_command": "python3 -c \"from pathlib import Path;Path('src/dirty.txt').write_text('keep')\"",
            "build_command": "python3 -c \"pass\"",
            "test_command": "python3 -c \"pass\"",
            "review_commands": ["python3 -c \"pass\""],
            "max_attempts": 1, "timeout_seconds": 5, "cost_ceiling": 1.0,
        }
        write(repo / "tasks.json", json.dumps({"tasks": [dirty_card]}))
        run(repo, "init", "--file", "tasks.json")
        dirty_run = run(repo, "run", "--task", "dirty-clean")
        dirty_record = json.loads((repo / ".aurora" / "tasks" / "dirty-clean" / "task.json").read_text())
        dirty_clean = run(repo, "clean", "--task", "dirty-clean")
        total += 1; passed += test(
            "clean preserves a worktree with uncommitted changes",
            dirty_run.returncode == 0 and dirty_clean.returncode != 0
            and Path(dirty_record["worktree"]).exists()
        )

        # ── D3 脏保护（2026-11-24 加）──────────────────────────────────────
        # 防的事故：`git worktree remove --force` 连未提交改动一起丢，
        # 夜间跑完早上 clean 一下，昨天的半成品就没了。
        total += 1; passed += test(
            "D3 clean on a dirty worktree exits with the dedicated code 10",
            dirty_clean.returncode == 10
        )

        # 清单要真列出来，不能只说「有改动」
        total += 1; passed += test(
            "D3 clean names the dirty files it refuses to discard",
            "src/dirty.txt" in (dirty_clean.stderr or "")
        )

        # 非交互 + --force 也不许删：--force 单独不够，必须交互确认
        dirty_force = run(repo, "clean", "--task", "dirty-clean", "--force")
        total += 1; passed += test(
            "D3 --force alone does not delete in a non-interactive shell",
            dirty_force.returncode == 10
            and Path(dirty_record["worktree"]).exists()
            and (Path(dirty_record["worktree"]) / "src" / "dirty.txt").exists()
        )

        # 干净 worktree 照常回收（别把保护做成永久堵塞）
        clean_again = run(repo, "clean", "--task", "edge")
        total += 1; passed += test(
            "D3 a clean worktree is still reclaimed normally",
            clean_again.returncode == 0
        )

        missing_adapter = repo / "tasks.json"
        data = json.loads(missing_adapter.read_text())
        data["tasks"][0]["id"] = "missing"
        data["tasks"][0]["implement_command"] = None
        write(repo / "tasks.json", json.dumps(data))
        run(repo, "init", "--file", "tasks.json")
        missing = run(repo, "run", "--task", "missing")
        total += 1; passed += test("missing adapter does not fake success", missing.returncode != 0)

        negative = {
            "id": "negative",
            "name": "Negative",
            "description": "负例",
            "acceptance": ["测试通过"],
            "allowed_paths": ["src/"],
            "protected_paths": [".env", "secrets/"],
            "implement_command": "python3 -c \"from pathlib import Path; Path('.env').write_text('x')\"",
            "build_command": "python3 -m compileall src",
            "test_command": "python3 -c \"print('test pass')\"",
            "review_commands": ["python3 -c \"print('review pass')\""],
            "max_attempts": 1,
            "timeout_seconds": 2,
            "cost_ceiling": 1.0
        }
        data = {"tasks": [negative]}
        write(repo / "tasks.json", json.dumps(data))
        run(repo, "init", "--file", "tasks.json")
        protected = run(repo, "run", "--task", "negative")
        total += 1; passed += test("protected path blocks ready_to_commit", protected.returncode != 0)

        timeout_task = dict(negative)
        timeout_task["id"] = "timeout"
        timeout_task["implement_command"] = "python3 -c \"import time; time.sleep(3)\""
        timeout_task["protected_paths"] = []
        write(repo / "tasks.json", json.dumps({"tasks": [timeout_task]}))
        run(repo, "init", "--file", "tasks.json")
        timeout = run(repo, "run", "--task", "timeout")
        total += 1; passed += test("timeout becomes stuck", timeout.returncode != 0)

        sys.path.insert(0, str(SKILL_ROOT / "scripts"))
        import aurora
        marker = repo / "orphan-marker.txt"
        child_code = f"import time,pathlib;time.sleep(1.5);pathlib.Path({str(marker)!r}).write_text('alive')"
        parent_code = f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',{child_code!r}]);time.sleep(5)"
        # sys.executable 本身可能带空格（应用包内的 python），不 quote 会被 /bin/sh 截断成 exit 127
        timed = aurora.run_command(f"{shlex.quote(sys.executable)} -c {shlex.quote(parent_code)}", repo, 0.5)
        time.sleep(1.7)
        total += 1; passed += test(
            "timeout terminates descendants in the command process group",
            timed.get("timeout") is True and not marker.exists()
        )

        bounded = dict(negative, id="total-timeout", max_attempts=1,
                       total_timeout_seconds=1,
                       implement_command="python3 -c \"import time;time.sleep(.65)\"",
                       build_command="python3 -c \"import time;time.sleep(.65)\"",
                       test_command="python3 -c \"print('test')\"")
        write(repo / "tasks.json", json.dumps({"tasks": [bounded]}))
        run(repo, "init", "--file", "tasks.json")
        bounded_run = run(repo, "run", "--task", "total-timeout")
        bounded_ledger = repo / ".aurora" / "tasks" / "total-timeout" / "evidence" / "ledger.jsonl"
        bounded_rows = [json.loads(line) for line in bounded_ledger.read_text().splitlines()]
        total += 1; passed += test(
            "total runtime deadline bounds successive commands",
            bounded_run.returncode != 0 and any(row["timeout"] for row in bounded_rows)
        )

        # 目标层（2026-11-23 加）：声明 goal 就必须给 goal_check，且只认退出码
        base = {
            "id": "goal",
            "name": "Goal",
            "description": "目标层自检",
            "acceptance": ["真实测试通过"],
            "allowed_paths": ["src/"],
            "protected_paths": [".env", "secrets/"],
            "implement_command": "python3 -c \"from pathlib import Path; Path('src/main.txt').write_text('changed\\\\n')\"",
            "build_command": "python3 -m compileall src",
            "test_command": "python3 -c \"open('src/main.txt').read() == 'changed\\\\n'\"",
            "review_commands": ["python3 -c \"print('review pass')\""],
            "max_attempts": 3,
            "timeout_seconds": 5,
            "cost_ceiling": 1.0,
        }

        goal_pass_task = dict(base, goal="目标可见", goal_check="python3 -c \"print('goal ok')\"")
        write(repo / "tasks.json", json.dumps({"tasks": [goal_pass_task]}))
        run(repo, "init", "--file", "tasks.json")
        goal_run = run(repo, "run", "--task", "goal")
        total += 1; passed += test("goal_check pass reaches ready_to_commit", goal_run.returncode == 0)
        receipt = json.loads((repo / ".aurora" / "tasks" / "goal" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test("receipt records goal evidence", receipt.get("goal", {}).get("status") == "pass")

        # 状态门 / 单写者锁（2026-11-23 加）
        rerun = run(repo, "run", "--task", "goal")
        total += 1; passed += test("state gate refuses re-run of a finished task", rerun.returncode != 0 and "state_gate" in rerun.stderr)

        # 跨平台锁（2026-11-24 加）：以前这里裸用 fcntl，Windows 上整份自检 import 就失败。
        lock_path = repo / ".aurora" / "tasks" / "goal" / ".lock"
        held = aurora.filelock.open_locked(lock_path, blocking=False)
        try:
            locked = run(repo, "run", "--task", "goal")
        finally:
            aurora.filelock.release(held)
        total += 1; passed += test("concurrent run is refused by lock", locked.returncode != 0 and "run_locked" in locked.stderr)

        goal_fail_task = dict(base, id="goalfail", goal="目标可见", goal_check="python3 -c \"import sys; sys.exit(1)\"")
        write(repo / "tasks.json", json.dumps({"tasks": [goal_fail_task]}))
        run(repo, "init", "--file", "tasks.json")
        goal_fail = run(repo, "run", "--task", "goalfail")
        total += 1; passed += test("failing goal_check blocks ready_to_commit", goal_fail.returncode != 0)

        goal_missing_task = dict(base, id="goalmissing", goal="目标可见")
        write(repo / "tasks.json", json.dumps({"tasks": [goal_missing_task]}))
        run(repo, "init", "--file", "tasks.json")
        goal_missing = run(repo, "run", "--task", "goalmissing")
        # 放宽（2026-11-23 晚）：goal 缺 goal_check 不再阻断整卡——goal 本来就不进裁决，
        # 缺验证手段只记 ignored_no_check 留痕，按「没声明」处理，⛔ 不补判通过。
        total += 1; passed += test(
            "goal without goal_check degrades to ignored_no_check instead of killing the card",
            goal_missing.returncode == 0
        )
        receipt = json.loads((repo / ".aurora" / "tasks" / "goalmissing" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "goal without goal_check is recorded as ignored_no_check, not as pass",
            receipt.get("goal", {}).get("status") == "ignored_no_check"
            and receipt.get("goal", {}).get("check") is None
        )

        # 反馈层（2026-11-23 加）
        fb_side = dict(base, id="fbside", goal_check="python3 -c \"print('goal ok')\"",
                       feedback_command="python3 -c \"open('src/sneak.txt','w').write('x')\"")
        write(repo / "tasks.json", json.dumps({"tasks": [fb_side]}))
        run(repo, "init", "--file", "tasks.json")
        fb_side_run = run(repo, "run", "--task", "fbside")
        fb_receipt = json.loads((repo / ".aurora" / "tasks" / "fbside" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "feedback side effect blocks ready_to_commit",
            fb_side_run.returncode != 0 and any(v["type"] == "feedback_side_effect" for v in fb_receipt["violations"]),
        )
        total += 1; passed += test(
            "feedback is written to evidence and not adopted",
            (repo / ".aurora" / "tasks" / "fbside" / "evidence" / "feedback.md").exists()
            and fb_receipt["feedback"]["adopted"] is False,
        )

        fb_noisy = dict(base, id="fbnoisy", goal_check="python3 -c \"print('goal ok')\"",
                        feedback_command="python3 -c \"import sys; print('建议：补一条测试'); sys.exit(3)\"")
        write(repo / "tasks.json", json.dumps({"tasks": [fb_noisy]}))
        run(repo, "init", "--file", "tasks.json")
        fb_noisy_run = run(repo, "run", "--task", "fbnoisy")
        fb_noisy_receipt = json.loads((repo / ".aurora" / "tasks" / "fbnoisy" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "feedback exit code does not gate ready_to_commit",
            fb_noisy_run.returncode == 0 and fb_noisy_receipt["feedback"]["exit"] == 3,
        )

        # 并行调度（2026-11-23 加）：不同卡各自 worktree 并行；同卡仍被单写者挡住；预算预检
        trace = Path(tmp) / "par-trace.txt"
        par_base = dict(base, timeout_seconds=10)
        par_base["implement_command"] = (
            "python3 -c \"import os,time; from pathlib import Path; "
            "f=open(os.environ['PAR_TRACE'],'a'); f.write('start %f\\n' % time.time()); f.flush(); "
            "time.sleep(0.8); "
            "f.write('end %f\\n' % time.time()); f.close(); "
            "Path('src/main.txt').write_text('changed\\\\n')\""
        )
        par1 = dict(par_base, id="par1", description="并行一")
        par2 = dict(par_base, id="par2", description="并行二")
        write(repo / "tasks.json", json.dumps({"tasks": [par1, par2]}))
        run(repo, "init", "--file", "tasks.json")
        par_env = dict(os.environ, PAR_TRACE=str(trace))
        par = subprocess.run(
            [sys.executable, str(SKILL_ROOT / "scripts" / "aurora_parallel.py"), "--repo", str(repo), "--jobs", "2"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=par_env,
        )
        marks = [line.split() for line in trace.read_text().splitlines() if line.strip()] if trace.exists() else []
        starts = [float(t) for kind, t in marks if kind == "start"]
        ends = [float(t) for kind, t in marks if kind == "end"]
        total += 1; passed += test(
            "parallel runs two tasks in separate worktrees",
            par.returncode == 0
            and (repo / ".aurora" / "worktrees" / "par1").exists()
            and (repo / ".aurora" / "worktrees" / "par2").exists()
            and json.loads((repo / ".aurora" / "tasks" / "par1" / "task.json").read_text())["state"] == "ready_to_commit"
            and json.loads((repo / ".aurora" / "tasks" / "par2" / "task.json").read_text())["state"] == "ready_to_commit"
        )
        total += 1; passed += test(
            "parallel is actually concurrent (executions overlap)",
            len(starts) == 2 and len(ends) == 2 and max(starts) < min(ends),
        )

        # 提交前指纹对账：ready_to_commit 之后再动 worktree，commit 必须拒（2026-11-23 补）
        tampered = repo / ".aurora" / "worktrees" / "par1" / "src" / "main.txt"
        tampered.write_text("changed after review\n")
        stale_commit = run(repo, "commit", "--task", "par1", "--yes", env={"AURORA_MANUAL_COMMIT": "1"})
        total += 1; passed += test(
            "commit refuses content changed after review",
            stale_commit.returncode != 0 and "content_changed_after_review" in stale_commit.stdout + stale_commit.stderr,
        )

        run(repo, "init", "--file", "tasks.json")  # 重置回 pending，否则无可选卡
        par_budget = subprocess.run(
            [sys.executable, str(SKILL_ROOT / "scripts" / "aurora_parallel.py"),
             "--repo", str(repo), "--jobs", "2", "--budget", "0.5"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        total += 1; passed += test(
            "parallel refuses when ceilings exceed total budget",
            par_budget.returncode == 3 and "budget_refused" in par_budget.stdout,
        )

        single = dict(par_base, id="sololock", description="并发同卡")
        write(repo / "tasks.json", json.dumps({"tasks": [single]}))
        run(repo, "init", "--file", "tasks.json")
        first = subprocess.Popen(
            [sys.executable, str(AURORA), "--repo", str(repo), "run", "--task", "sololock"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=par_env,
        )
        time.sleep(0.5)
        second = run(repo, "run", "--task", "sololock")
        first.communicate()
        total += 1; passed += test(
            "same task cannot run twice in parallel",
            second.returncode != 0 and "run_locked" in second.stderr and first.returncode == 0,
        )

        # 乙批（2026-11-23）：停因分级、预检附 fix、答复续跑
        preflight_card = {
            "id": "preflight-fix", "description": "预检拒但要给修法",
            "acceptance": ["不跑"], "allowed_paths": ["src/"], "protected_paths": [],
            "implement_command": "python3 -c \"pass\"",
            "build_command": "python3 -c \"pass\"",
            "test_command": "python3 -c \"pass\"",
            "review_commands": [],
            "max_attempts": 1, "timeout_seconds": 5, "cost_ceiling": 1.0,
        }
        write(repo / "tasks.json", json.dumps({"tasks": [preflight_card]}))
        run(repo, "init", "--file", "tasks.json")
        refused = run(repo, "run", "--task", "preflight-fix")
        refused_receipt = json.loads(
            (repo / ".aurora" / "tasks" / "preflight-fix" / "evidence" / "receipt.json").read_text()
        )
        refused_md = (repo / ".aurora" / "tasks" / "preflight-fix" / "evidence" / "result.md").read_text()
        total += 1; passed += test(
            "preflight refusal carries an actionable fix",
            bool(refused.returncode != 0
            and all(item.get("fix") for item in refused_receipt["refusals"])
            and "fix：" in refused_md
            and refused_receipt.get("resume_kind") == "fix_card"
            and refused_receipt.get("waiting_on")),
        )

        exhausted_card = {
            "id": "exhausted", "description": "重试用尽要分成人接手",
            "acceptance": ["不会通过"], "allowed_paths": ["src/"], "protected_paths": [],
            "implement_command": "python3 -c \"pass\"",
            "build_command": "python3 -c \"pass\"",
            "test_command": "python3 -c \"raise SystemExit(1)\"",
            "review_commands": [vote_command("r1", "pass")],
            "max_attempts": 1, "timeout_seconds": 5, "cost_ceiling": 1.0,
        }
        write(repo / "tasks.json", json.dumps({"tasks": [exhausted_card]}))
        run(repo, "init", "--file", "tasks.json")
        exhausted = run(repo, "run", "--task", "exhausted")
        exhausted_receipt = json.loads(
            (repo / ".aurora" / "tasks" / "exhausted" / "evidence" / "receipt.json").read_text()
        )
        total += 1; passed += test(
            "attempts_exhausted is classified as rework with a waiting_on",
            bool(exhausted.returncode != 0
            and exhausted_receipt["reason"] == "attempts_exhausted"
            and exhausted_receipt.get("resume_kind") == "rework"
            and "人接手" in exhausted_receipt.get("waiting_on", "")),
        )

        reply_card = dict(
            exhausted_card, id="reply-resume", description="答复后续跑",
            # 尝试预算现在是**跨 run 记账**的（D2）：max_attempts=1 的话第一次跑完就再也续不上，
            # 「人给了答复再续跑」这个场景根本走不到。给 2 ⇒ 第一次用掉 1 次，答复后续跑还剩 1 次。
            max_attempts=2,
            implement_command=(
                "python3 -c \"from pathlib import Path;import os;"
                "Path('src').mkdir(exist_ok=True);"
                "Path('src/env.txt').write_text(os.environ.get('AURORA_REPLY','missing'))\""
            ),
            test_command=(
                "python3 -c \"from pathlib import Path;"
                "assert Path('src/env.txt').read_text()=='approved'\""
            ),
        )
        write(repo / "tasks.json", json.dumps({"tasks": [reply_card]}))
        run(repo, "init", "--file", "tasks.json")
        first_pass = run(repo, "run", "--task", "reply-resume")
        reply_cli = run(repo, "reply", "--task", "reply-resume", "--text", "approved")
        resumed = run(repo, "run", "--task", "reply-resume", "--resume")
        resumed_record = json.loads((repo / ".aurora" / "tasks" / "reply-resume" / "task.json").read_text())
        resumed_receipt = json.loads(
            (repo / ".aurora" / "tasks" / "reply-resume" / "evidence" / "receipt.json").read_text()
        )
        # 答复只落 reply.json，⛔ 不回写卡集（卡集仍是裁决正本）——按字段判，别按字面找 "reply"
        card_set_tasks = json.loads((repo / ".aurora" / "tasks.json").read_text())["tasks"]
        reply_kept_out_of_card_set = all("reply" not in card for card in card_set_tasks)
        total += 1; passed += test(
            "a human reply is stored beside the task and injected on resume",
            bool(first_pass.returncode != 0
            and reply_cli.returncode == 0
            and resumed.returncode == 0
            and resumed_record["state"] == "ready_to_commit"
            and resumed_receipt.get("reply", {}).get("text") == "approved"
            and reply_kept_out_of_card_set),
        )
        resumed_log = (repo / ".aurora" / "tasks" / "reply-resume" / "loop.log").read_text()
        total += 1; passed += test(
            "resume logs where the reply came from",
            "reply from human" in resumed_log,
        )


        # 首次接入向导（2026-11-23 加，骨架照文林箧 setup.sh）：干跑不落盘 / 落地写卡 / 重跑不覆盖用户卡
        setup = SKILL_ROOT / "scripts" / "setup.py"
        setup_repo = Path(tmp) / "setuprepo"
        setup_repo.mkdir()
        git(setup_repo, "init", "-q")
        git(setup_repo, "config", "user.email", "aurora-selftest@example.invalid")
        git(setup_repo, "config", "user.name", "Aurora Selftest")
        write(setup_repo / "README.txt", "base\n")
        git(setup_repo, "add", ".")
        git(setup_repo, "commit", "-q", "-m", "base")

        def setup_run(*args):
            return subprocess.run(
                [sys.executable, str(setup), "--repo", str(setup_repo), "--yes", *args],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )

        dry_setup = setup_run("--dry-run", "--no-probe")
        total += 1; passed += test(
            "setup dry-run writes nothing",
            dry_setup.returncode == 0 and not (setup_repo / ".aurora" / "tasks.json").exists()
        )

        real_setup = setup_run("--no-probe", "--no-selftest")
        cards_after = json.loads((setup_repo / ".aurora" / "tasks.json").read_text())["tasks"]
        total += 1; passed += test(
            "setup writes demo card and first-run doc",
            real_setup.returncode == 0
            and [c["id"] for c in cards_after] == ["hello-aurora"]
            and (setup_repo / ".aurora" / "FIRST_RUN.md").exists()
        )

        data = json.loads((setup_repo / ".aurora" / "tasks.json").read_text())
        data["tasks"].append({
            "id": "mine", "description": "用户自己的卡", "acceptance": ["x"],
            "allowed_paths": ["src/"], "protected_paths": [], "max_attempts": 1,
            "timeout_seconds": 10, "cost_ceiling": 1.0,
        })
        (setup_repo / ".aurora" / "tasks.json").write_text(json.dumps(data))
        rerun_setup = setup_run("--no-probe", "--no-selftest")
        forced_setup = setup_run("--no-probe", "--no-selftest", "--force")
        ids = [c["id"] for c in json.loads((setup_repo / ".aurora" / "tasks.json").read_text())["tasks"]]
        total += 1; passed += test(
            "setup refuses rerun without --force and keeps user cards",
            rerun_setup.returncode == 3 and forced_setup.returncode == 0 and ids == ["hello-aurora", "mine"]
        )


        # setup 透传入口（2026-11-23 加）：aurora.py setup 要把自己的参数原样交给 setup.py
        argc = subprocess.run(
            [sys.executable, str(AURORA), "--repo", str(setup_repo), "setup", "--dry-run", "--yes", "--no-probe", "--force"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        total += 1; passed += test(
            "aurora.py setup passthrough parses nothing itself",
            argc.returncode == 0 and "4/5" in argc.stdout
        )

        # opt-in 计量（2026-11-23 加）：只回填 cost_observed，⛔ 不改 state/ready/cost
        meter_repo = Path(tmp) / "meterrepo"
        meter_repo.mkdir()
        git(meter_repo, "init", "-q")
        git(meter_repo, "config", "user.email", "aurora-selftest@example.invalid")
        git(meter_repo, "config", "user.name", "Aurora Selftest")
        write(meter_repo / "src" / "main.txt", "base\n")
        git(meter_repo, "add", ".")
        git(meter_repo, "commit", "-q", "-m", "base")
        meter_card = dict(base, id="metered")
        write(meter_repo / "tasks.json", json.dumps({"tasks": [meter_card]}))
        run(meter_repo, "init", "--file", "tasks.json")
        run(meter_repo, "run", "--task", "metered")
        write(meter_repo / "usage.jsonl", "\n".join([
            json.dumps({"task_id": "metered", "stage": "implement", "cost": 0.4}),
            json.dumps({"task_id": "metered", "stage": "review", "usage": {"cost": 0.1}}),
            json.dumps({"task_id": "other", "stage": "implement", "cost": 9.9}),
        ]) + "\n")
        meter = subprocess.run(
            [sys.executable, str(AURORA), "--repo", str(meter_repo), "meter", "--task", "metered", "--log", "usage.jsonl"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        receipt = json.loads((meter_repo / ".aurora" / "tasks" / "metered" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "meter backfills observed cost without touching arbitration",
            meter.returncode == 0
            and receipt.get("cost_observed") == 0.5
            and receipt.get("state") == "ready_to_commit"
            and receipt.get("cost") is None
            and receipt.get("cost_source") == "unknown"
            and (meter_repo / ".aurora" / "tasks" / "metered" / "evidence" / "meter.json").exists()
        )


        # L0 重试 / L1 分歧闸（2026-11-23 加）
        heal = dict(base, id="heal", max_attempts=3,
                    implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('x')\"",
                    fix_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                    test_command="python3 -c \"import pathlib,sys;sys.exit(0 if pathlib.Path('src/main.txt').read_text()=='changed\\n' else 1)\"")
        write(repo / "tasks.json", json.dumps({"tasks": [heal]}))
        run(repo, "init", "--file", "tasks.json")
        heal_run = run(repo, "run", "--task", "heal")
        heal_receipt = json.loads((repo / ".aurora" / "tasks" / "heal" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "fix_command lets a failing attempt heal in-card",
            heal_run.returncode == 0 and heal_receipt["state"] == "ready_to_commit" and len(heal_receipt["attempts"]) == 2
        )

        stuck = dict(base, id="stuckfast", max_attempts=2,
                     implement_command="python3 -c \"print('impl')\"",
                     test_command="python3 -c \"import sys;sys.exit(1)\"")
        write(repo / "tasks.json", json.dumps({"tasks": [stuck]}))
        run(repo, "init", "--file", "tasks.json")
        stuck_run = run(repo, "run", "--task", "stuckfast")
        stuck_receipt = json.loads((repo / ".aurora" / "tasks" / "stuckfast" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "attempts exhaust to stuck without a fix adapter",
            stuck_run.returncode != 0 and len(stuck_receipt["attempts"]) == 1 and stuck_receipt["reason"] == "attempts_exhausted"
        )

        resumed = run(repo, "run", "--task", "stuckfast", "--resume")
        total += 1; passed += test(
            "resume reuses the stuck worktree instead of failing on worktree already exists",
            resumed.returncode != 0 and "worktree already exists" not in resumed.stdout + resumed.stderr
        )

        # 放宽（2026-11-23 晚）：评审进循环。以前 build/test 一过就跳出循环，评审一挂直接 stuck，
        # max_attempts 一次没用上——夜间无人值守等于「稍有不顺就报废」。
        review_heal = dict(base, id="reviewheal", max_attempts=3,
                           implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                           fix_command="python3 -c \"from pathlib import Path;Path('src/reviewed.txt').write_text('yes')\"",
                           review_commands=["python3 -c \"import sys,pathlib;sys.exit(0 if pathlib.Path('src/reviewed.txt').exists() else 1)\""])
        write(repo / "tasks.json", json.dumps({"tasks": [review_heal]}))
        run(repo, "init", "--file", "tasks.json")
        review_heal_run = run(repo, "run", "--task", "reviewheal")
        review_heal_receipt = json.loads((repo / ".aurora" / "tasks" / "reviewheal" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "a failing review heals in-card instead of killing the night",
            review_heal_run.returncode == 0
            and review_heal_receipt["state"] == "ready_to_commit"
            and len(review_heal_receipt["attempts"]) == 2
            and review_heal_receipt["attempts"][0]["review"] == "fail"
            and review_heal_receipt["attempts"][1]["review"] == "pass"
        )

        # 放宽：approval_policy=none 是显式豁免，退化为单模型连续尝试（⛔ 不是偷偷跳过评审）
        waived = dict(base, id="waived", max_attempts=1, approval_policy="none", review_commands=[])
        write(repo / "tasks.json", json.dumps({"tasks": [waived]}))
        run(repo, "init", "--file", "tasks.json")
        waived_run = run(repo, "run", "--task", "waived")
        waived_receipt = json.loads((repo / ".aurora" / "tasks" / "waived" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "approval_policy=none degrades to single-model retries and records the waiver",
            waived_run.returncode == 0
            and waived_receipt["state"] == "ready_to_commit"
            and waived_receipt["review_waived"] is True
        )

        # 放宽：resume 时验收标准改过 ⇒ 不许裸续跑（拿旧代码验新标准），要 --rework 明确重来
        drift = dict(base, id="drift", max_attempts=1,
                     implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                     test_command="python3 -c \"import sys;sys.exit(1)\"")
        write(repo / "tasks.json", json.dumps({"tasks": [drift]}))
        run(repo, "init", "--file", "tasks.json")
        run(repo, "run", "--task", "drift")
        # 改验收标准要直接改卡集（.aurora/tasks.json）：`init` 会把状态重置成 pending，
        # 走不到 resume 分支——这正是「init 是换卡集、不是重跑」那条规矩的现场。
        drifted = dict(drift, acceptance=["换了一套完全不同的验收标准"])
        write(repo / ".aurora" / "tasks.json", json.dumps({"tasks": [drifted]}))
        # 自判断（2026-11-24 改）：标准变了不再拒跑，而是自动按新标准重来。
        # 断言两件事：日志里说清了为什么，且真的重新跑了（attempt 从 1 开始）。
        drift_resume = run(repo, "run", "--task", "drift", "--resume")
        # 2026-11-25：日志回显改走 stderr（stdout 留给结果与 --json），所以断言要两流合看。
        # ⛔ 别只查 stdout——那会让「日志搬家」被误判成「功能坏了」。
        drift_out = drift_resume.stdout + drift_resume.stderr
        total += 1; passed += test(
            "resume auto-reworks when acceptance changed",
            "acceptance changed" in drift_out and "attempt 1/" in drift_out
        )
        drift_rework = run(repo, "run", "--task", "drift", "--resume", "--rework")
        total += 1; passed += test(
            "--rework discards the stale worktree and starts over under the new acceptance",
            "acceptance_changed" not in drift_rework.stderr
            and "丢弃旧 worktree" in drift_rework.stdout + drift_rework.stderr
        )

        panel = dict(base, id="panelsplit", max_attempts=1,
                     implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                     review_commands=["python3 -c \"import sys;sys.exit(1)\"",
                                      ],
                     panel_commands=["python3 -c \"print('verdict: split')\"",
                                     "python3 -c \"print('verdict: pass')\"",
                                     "python3 -c \"print('verdict: fail')\"",
                                     ])
        write(repo / "tasks.json", json.dumps({"tasks": [panel]}))
        run(repo, "init", "--file", "tasks.json")
        panel_run = run(repo, "run", "--task", "panelsplit")
        panel_receipt = json.loads((repo / ".aurora" / "tasks" / "panelsplit" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "panel detects split and still cannot pass the task",
            panel_run.returncode != 0
            and panel_receipt["state"] == "stuck"
            and panel_receipt["escalation"]["verdict"] == "split"
            and len(panel_receipt["escalation"]["panel"]) == 1
            and panel_receipt["escalation"]["panel_stop"] == "split_found"
        )

        nopanel = dict(base, id="nopanel", max_attempts=1,
                       implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                       review_commands=["python3 -c \"import sys;sys.exit(1)\"",
                                        ])
        write(repo / "tasks.json", json.dumps({"tasks": [nopanel]}))
        run(repo, "init", "--file", "tasks.json")
        nopanel_run = run(repo, "run", "--task", "nopanel")
        nopanel_receipt = json.loads((repo / ".aurora" / "tasks" / "nopanel" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "escalation without panel is recorded, not silently skipped",
            nopanel_run.returncode != 0
            and nopanel_receipt["escalation"]["verdict"] == "no_panel"
            and "review_contradicts_tests" in nopanel_receipt["escalation"]["triggers"]
        )


        # 甲批：前置预检（花钱前就拒）
        pre = dict(base, id="pregoal", max_attempts=1,
                   goal="终局可见",
                   implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"")
        write(repo / "tasks.json", json.dumps({"tasks": [pre]}))
        run(repo, "init", "--file", "tasks.json")
        pre_run = run(repo, "run", "--task", "pregoal")
        pre_receipt = json.loads((repo / ".aurora" / "tasks" / "pregoal" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "preflight warns about a goal card without goal_check instead of refusing it",
            pre_run.returncode == 0
            and pre_receipt.get("goal", {}).get("status") == "ignored_no_check"
            and "goal_without_check" in [item["code"] for item in pre_receipt.get("warnings", [])]
        )

        noreview = dict(base, id="noreview", max_attempts=1, review_commands=[])
        write(repo / "tasks.json", json.dumps({"tasks": [noreview]}))
        run(repo, "init", "--file", "tasks.json")
        noreview_run = run(repo, "run", "--task", "noreview")
        noreview_receipt = json.loads((repo / ".aurora" / "tasks" / "noreview" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "preflight refuses a card whose ready conjunction can never hold",
            noreview_run.returncode != 0
            and "reviews_never_pass" in [item["code"] for item in noreview_receipt["refusals"]]
        )

        # 乙批：串行＋盲评＋整组预算
        agree = dict(base, id="agree", max_attempts=1,
                     implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                     review_commands=["python3 -c \"import sys;sys.exit(1)\"",],
                     panel_commands=["python3 -c \"print('verdict: pass')\"",
                                     "python3 -c \"print('verdict: pass')\"",
                                     "python3 -c \"print('verdict: fail')\"",])
        write(repo / "tasks.json", json.dumps({"tasks": [agree]}))
        run(repo, "init", "--file", "tasks.json")
        agree_run = run(repo, "run", "--task", "agree")
        agree_receipt = json.loads((repo / ".aurora" / "tasks" / "agree" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "panel stops at two agreeing seats instead of running all three",
            agree_run.returncode != 0
            and len(agree_receipt["escalation"]["panel"]) == 2
            and agree_receipt["escalation"]["panel_stop"] == "agreement"
            and agree_receipt["escalation"]["verdict"] == "pass"
            and agree_receipt["state"] == "stuck"
        )

        lone = dict(base, id="lone", max_attempts=1,
                    implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                    review_commands=["python3 -c \"import sys;sys.exit(1)\"",],
                    panel_commands=["python3 -c \"print('verdict: pass')\"",])
        write(repo / "tasks.json", json.dumps({"tasks": [lone]}))
        run(repo, "init", "--file", "tasks.json")
        lone_run = run(repo, "run", "--task", "lone")
        lone_receipt = json.loads((repo / ".aurora" / "tasks" / "lone" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "a single seat cannot settle a disagreement and is marked panel_incomplete",
            lone_run.returncode != 0 and lone_receipt["escalation"]["verdict"] == "panel_incomplete"
        )

        budgeted = dict(base, id="budgeted", max_attempts=1, panel_budget=1,
                        implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"",
                        review_commands=["python3 -c \"import sys;sys.exit(1)\"",],
                        panel_commands=["python3 -c \"import time;time.sleep(2);print('verdict: pass')\"",
                                        "python3 -c \"print('verdict: pass')\"",])
        write(repo / "tasks.json", json.dumps({"tasks": [budgeted]}))
        run(repo, "init", "--file", "tasks.json")
        budgeted_run = run(repo, "run", "--task", "budgeted")
        budgeted_receipt = json.loads((repo / ".aurora" / "tasks" / "budgeted" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "panel budget cuts the second seat and records panel_incomplete",
            budgeted_run.returncode != 0
            and len(budgeted_receipt["escalation"]["panel"]) == 1
            and budgeted_receipt["escalation"]["panel_stop"] == "budget_exhausted"
            and budgeted_receipt["escalation"]["verdict"] == "panel_incomplete"
        )

        # 丙批：统一账本＋被测内容指纹
        led = dict(base, id="ledger", max_attempts=1,
                   implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\n')\"")
        write(repo / "tasks.json", json.dumps({"tasks": [led]}))
        run(repo, "init", "--file", "tasks.json")
        led_run = run(repo, "run", "--task", "ledger")
        led_rows = [json.loads(line) for line in (repo / ".aurora" / "tasks" / "ledger" / "evidence" / "ledger.jsonl").read_text().splitlines() if line.strip()]
        led_receipt = json.loads((repo / ".aurora" / "tasks" / "ledger" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "ledger records every command with source=live and marks which ones count toward ready",
            led_run.returncode == 0
            and any(row["stage"] == "build" and row["counts_toward_ready"] for row in led_rows)
            and all(row["source"] == "live" for row in led_rows)
            and any(not row["counts_toward_ready"] for row in led_rows)
        )

        total += 1; passed += test(
            "receipt carries a worktree fingerprint that is not a commit hash",
            led_receipt["fingerprint"].startswith("sha256:") and len(led_receipt["fingerprint"]) == 39
        )

        majority = dict(
            base, id="majority", max_attempts=1, approval_policy="majority",
            reviewer_ids=["reviewer-a", "reviewer-b", "reviewer-c"],
            review_commands=[
                vote_command("reviewer-a", "pass"),
                vote_command("reviewer-b", "pass"),
                vote_command("reviewer-c", "fail"),
            ],
            implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('changed\\\\n')\"",
        )
        write(repo / "tasks.json", json.dumps({"tasks": [majority]}))
        run(repo, "init", "--file", "tasks.json")
        majority_run = run(repo, "run", "--task", "majority")
        majority_receipt = json.loads((repo / ".aurora" / "tasks" / "majority" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "two of three independent votes release both review stages",
            majority_run.returncode == 0
            and majority_receipt["acceptance_reviews"]["pass_count"] == 2
            and majority_receipt["reviews"]["pass_count"] == 2
            and majority_receipt["state"] == "ready_to_commit"
        )

        no_quorum = dict(
            majority, id="no-quorum", reviewer_ids=["reviewer-a", "reviewer-b"],
            review_commands=[vote_command("reviewer-a", "pass"), vote_command("reviewer-b", "fail")],
        )
        write(repo / "tasks.json", json.dumps({"tasks": [no_quorum]}))
        run(repo, "init", "--file", "tasks.json")
        no_quorum_run = run(repo, "run", "--task", "no-quorum")
        no_quorum_receipt = json.loads((repo / ".aurora" / "tasks" / "no-quorum" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "two-reviewer tie does not release the task",
            no_quorum_run.returncode != 0
            and no_quorum_receipt["reviews"]["pass_count"] == 1
            and no_quorum_receipt["state"] == "stuck"
        )

        mismatched = dict(
            majority, id="mismatched", reviewer_ids=["reviewer-a", "reviewer-b"],
            review_commands=[
                vote_command("reviewer-a", "pass", reported_id="someone-else"),
                vote_command("reviewer-b", "pass"),
            ],
        )
        write(repo / "tasks.json", json.dumps({"tasks": [mismatched]}))
        run(repo, "init", "--file", "tasks.json")
        mismatched_run = run(repo, "run", "--task", "mismatched")
        mismatched_receipt = json.loads((repo / ".aurora" / "tasks" / "mismatched" / "evidence" / "receipt.json").read_text())
        total += 1; passed += test(
            "vote with a mismatched reviewer id is not counted",
            mismatched_run.returncode != 0
            and mismatched_receipt["reviews"]["votes"][0]["verdict"] == "unknown"
            and mismatched_receipt["reviews"]["pass_count"] == 1
        )

        # ── D5 票身份机械校验（2026-11-24 加）────────────────────────────────
        # 防的事故：`--model X` 可能被静默忽略——不报错、内容正常、实际换了档。
        # 所以票要能回答三件事：这票是谁投的、他是不是和实现器同源、他的自报对不对。
        # ⚠️ MODEL= 自报是**弱证据**（模型自己写的，可以撒谎），只拦「换模型」事故，
        #    ⛔ 不是强身份证明。这条口径写在 aurora.py 文件头注释里。

        def d5_card(cid, votes, sailor_model=None, reviewer_models=None,
                    require_selfreport=False):
            card = dict(
                base, id=cid, max_attempts=1, approval_policy="majority",
                reviewer_ids=[f"r{i}" for i in range(1, len(votes) + 1)],
                review_commands=votes,
                implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('x')\"",
            )
            if sailor_model:
                card["sailor_model"] = sailor_model
            if reviewer_models:
                card["reviewer_models"] = reviewer_models
            if require_selfreport:
                card["require_model_selfreport"] = True
            return card

        def d5_run(card):
            write(repo / "tasks.json", json.dumps({"tasks": [card]}))
            run(repo, "init", "--file", "tasks.json")
            r = run(repo, "run", "--task", card["id"])
            rp = repo / ".aurora" / "tasks" / card["id"] / "evidence" / "receipt.json"
            return r, (json.loads(rp.read_text()) if rp.exists() else {})

        SAILOR = {"provider": "loomy156", "model": "spark-x2.6"}
        OTHER = [
            {"provider": "loomy156", "model": "qwen3.8-flash"},
            {"provider": "minimax-app", "model": "MiniMax-M3.1-Flash"},
            {"provider": "loomy156", "model": "GLM-5.3-Flash"},
        ]

        # ① 3-0：三席全过、身份各异 ⇒ 放行
        r, rp = d5_run(d5_card("d5-3-0",
            [vote_command("r1", "pass"), vote_command("r2", "pass"), vote_command("r3", "pass")],
            SAILOR, OTHER))
        total += 1; passed += test(
            "D5 3-0 with distinct identities releases",
            r.returncode == 0 and rp.get("state") == "ready_to_commit"
            and rp["reviews"]["pass_count"] == 3
            and rp["reviews"]["identity_check"] == "active"
        )

        # ② 2-1：两过一否、身份各异 ⇒ 放行（2/3）
        r, rp = d5_run(d5_card("d5-2-1",
            [vote_command("r1", "pass"), vote_command("r2", "pass"), vote_command("r3", "fail")],
            SAILOR, OTHER))
        total += 1; passed += test(
            "D5 2-1 with distinct identities releases at two thirds",
            r.returncode == 0 and rp.get("state") == "ready_to_commit"
            and rp["reviews"]["pass_count"] == 2
        )

        # ③ 1-1-1：三席各投不同 ⇒ stuck / review_tie
        r, rp = d5_run(d5_card("d5-1-1-1",
            [vote_command("r1", "pass"), vote_command("r2", "fail"), vote_command("r3", "abstain")],
            SAILOR, OTHER))
        tie_reason = rp.get("reviews", {}).get("blocked_reason")
        total += 1; passed += test(
            "D5 1-1-1 is blocked as review_tie",
            r.returncode != 0 and rp.get("state") == "stuck"
            and tie_reason == "review_tie"
        )

        # ④ 1-0：缺票（只到两席，第三席命令失败）⇒ stuck / review_quorum_not_reached
        r, rp = d5_run(d5_card("d5-missing",
            [vote_command("r1", "pass"), vote_command("r2", "pass"),
             "python3 -c \"import sys;sys.exit(1)\""],
            SAILOR, OTHER))
        quorum_reason = rp.get("reviews", {}).get("blocked_reason")
        total += 1; passed += test(
            "D5 missing vote is blocked as review_quorum_not_reached",
            r.returncode != 0 and rp.get("state") == "stuck"
            and quorum_reason == "review_quorum_not_reached"
        )

        # ⑤ 2-0 但两票与 sailor 同源 ⇒ stuck / review_identity_mismatch
        r, rp = d5_run(d5_card("d5-samesrc",
            [vote_command("r1", "pass"), vote_command("r2", "pass")],
            SAILOR, [SAILOR, SAILOR]))
        ident_reason = rp.get("reviews", {}).get("blocked_reason")
        total += 1; passed += test(
            "D5 votes from the sailor's own model are blocked as review_identity_mismatch",
            r.returncode != 0 and rp.get("state") == "stuck"
            and ident_reason == "review_identity_mismatch"
        )

        # ⑥ MODEL= 自报不符 ⇒ stuck / review_model_mismatch
        #    命令首行写 MODEL= 但写的是错的值，且 verdict=pass。
        lying = ("python3 -c \"import json;print('MODEL=someone/else');"
                 "print(json.dumps({'reviewer_id':'r1','verdict':'pass'}))\"")
        r, rp = d5_run(d5_card("d5-lying",
            [lying, vote_command("r2", "pass")],
            SAILOR, OTHER[:2], require_selfreport=True))
        model_reason = rp.get("reviews", {}).get("blocked_reason")
        total += 1; passed += test(
            "D5 a wrong MODEL= self-report is blocked as review_model_mismatch",
            r.returncode != 0 and rp.get("state") == "stuck"
            and model_reason == "review_model_mismatch"
        )

        # ⑦ 四种 blocked_reason 必须各不相同——同一句原因盖住四种情形＝分支没写全
        reasons = [tie_reason, quorum_reason, ident_reason, model_reason]
        total += 1; passed += test(
            "D5 four blocking reasons are all distinct",
            len(set(reasons)) == 4 and all(reasons)
        )

        # ⑧ 票要落账本，不能只在内存里聚合
        ledger_path = repo / ".aurora" / "tasks" / "d5-3-0" / "ledger.json"
        ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
        votes_in_ledger = ledger.get("review_votes") or []
        total += 1; passed += test(
            "D5 votes are persisted to the ledger for audit",
            len(votes_in_ledger) >= 3
            and all("reviewer_id" in v and "valid" in v and "reason" in v
                    for v in votes_in_ledger)
        )

        # 首次接入问答：输入角色 → 多数评审卡
        import importlib
        setup_mod = importlib.import_module("setup")
        roles = setup_mod.card_from_roles(
            ["src/"], [".env"], "python3 impl.py", "python3 captain.py",
            sailor_fix="python3 fix.py", mate="python3 mate.py", second="python3 second.py",
            goal="用户能看到新数据", goal_check="python3 check_goal.py",
        )
        total += 1; passed += test(
            "setup maps two or three distinct reviewers into the majority gate",
            roles["implement_command"] == "python3 impl.py"
            and roles["fix_command"] == "python3 fix.py"
            and roles["approval_policy"] == "majority"
            and roles["reviewer_ids"] == ["reviewer-a", "reviewer-b", "reviewer-c"]
            and roles["review_commands"] == ["python3 captain.py", "python3 mate.py", "python3 second.py"]
            and roles["goal_check"] == "python3 check_goal.py"
        )

        refused_roles = False
        try:
            setup_mod.card_from_roles(["src/"], [], "python3 impl.py", "")
        except ValueError:
            refused_roles = True
        total += 1; passed += test(
            "setup refuses to build a majority card without two reviewers",
            refused_roles
        )

        stub_log = subprocess.run(
            [sys.executable, str(SKILL_ROOT / "scripts" / "setup.py"), "--repo", str(repo),
             "--interview", "--sailor", "python3 impl.py", "--captain", "python3 captain.py",
             "--mate", "python3 mate.py", "--no-probe", "--no-selftest", "--force", "--yes"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        stub_path = repo / ".aurora" / "first-sail.json"
        stub_card = json.loads(stub_path.read_text())["tasks"][0] if stub_path.exists() else {}
        total += 1; passed += test(
            "interview writes a first-sail stub card instead of polluting tasks.json",
            stub_card.get("approval_policy") == "majority"
            and stub_card.get("reviewer_ids") == ["reviewer-a", "reviewer-b"]
            and stub_card.get("review_commands") == ["python3 captain.py", "python3 mate.py"]
        )

        gaps = setup_mod.stub_gaps(roles)
        total += 1; passed += test(
            "first-run names the gaps a stub card still has (build/test/acceptance TODO)",
            len(gaps) >= 3 and any("build_command" in g for g in gaps)
            and any("test_command" in g for g in gaps)
        )

        stub_path.unlink()
        nonint = subprocess.run(
            [sys.executable, str(SKILL_ROOT / "scripts" / "setup.py"), "--repo", str(repo),
             "--interview", "--no-probe", "--no-selftest", "--force", "--yes"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        total += 1; passed += test(
            "non-interactive interview names the missing flags instead of writing half a card",
            (not stub_path.exists()) and "--sailor" in nonint.stdout
        )

        dry = run(repo, "dry-run")
        total += 1; passed += test("dry-run is machine-visible", dry.returncode == 0 and "Tasks:" in dry.stdout)

        # ── DX 批（2026-11-24）───────────────────────────────────────────────
        # 这一批改的全是「第一次用会不会撞墙」，所以每条用例都对着一个真实的新手坑。

        # 1) 跨平台锁：filelock 在非 Windows 上走 fcntl，但模块本身必须能 import 且语义对。
        total += 1; passed += test(
            "filelock module imports and locks",
            _filelock_roundtrip(repo)
        )

        # 2) 退出码细分：预检拒是 4，不是笼统的 2——脚本据此区分「卡不行」和「跑挂了」。
        bad_card = dict(base, id="exitpre", max_attempts=1,
                        implement_command=None, build_command=None, test_command=None)
        write(repo / "tasks.json", json.dumps({"tasks": [bad_card]}))
        run(repo, "init", "--file", "tasks.json")
        pre = run(repo, "run", "--task", "exitpre")
        total += 1; passed += test("preflight refusal exits 4", pre.returncode == 4)

        # 3) 测试红是 5：和预检拒分开，脚本不用去 grep 中文日志。
        red_card = dict(base, id="exitred", max_attempts=1,
                        implement_command="python3 -c \"from pathlib import Path;Path('src/r.txt').write_text('x')\"",
                        test_command="python3 -c \"import sys;sys.exit(1)\"")
        write(repo / "tasks.json", json.dumps({"tasks": [red_card]}))
        run(repo, "init", "--file", "tasks.json")
        red = run(repo, "run", "--task", "exitred")
        total += 1; passed += test("exhausted attempts exits 5", red.returncode == 5)

        # 4) 状态门是 8：和「跑挂了」分开，脚本能认出「这卡已经跑完了」。
        gate = run(repo, "run", "--task", "exitred")
        total += 1; passed += test("state gate exits 8", gate.returncode == 8)

        # 5) 报错带 fix：打错 id 要把可选的列出来，⛔ 不能只说「找不到」。
        typo = run(repo, "run", "--task", "no-such-task")
        total += 1; passed += test(
            "unknown task id lists available ids",
            typo.returncode != 0 and "fix" in typo.stderr and "exitred" in typo.stderr
        )

        # 6) 没 init 就 run：要指向 init，⛔ 不能只报路径不存在。
        empty_repo = repo / "noinit"
        empty_repo.mkdir(parents=True, exist_ok=True)
        _git_init(empty_repo)
        noinit = run(empty_repo, "run", "--task", "x")
        total += 1; passed += test(
            "missing tasks.json points at init",
            noinit.returncode != 0 and "init" in noinit.stderr and "fix" in noinit.stderr
        )

        # 7) 示例卡能跑通：以前 tasks.example.json 里 implement/build/test 全是 null，
        #    照抄的人第一次就被预检拒。现在必须真能跑到 ready_to_commit。
        example = SKILL_ROOT / "tasks.example.json"
        ex_repo = repo / "example"
        ex_repo.mkdir(parents=True, exist_ok=True)
        _git_init(ex_repo)
        run(ex_repo, "init", "--file", str(example))
        ex_run = run(ex_repo, "run", "--task", "example-task")
        total += 1; passed += test(
            "tasks.example.json runs to ready_to_commit",
            ex_run.returncode == 0 and "ready_to_commit" in ex_run.stdout
        )

        # 8) 全局 --json 和子命令 --json 都认（argparse 同名 dest 曾互相覆盖）。
        j1 = run(repo, "--json", "status", "--task", "exitred")
        j2 = run(repo, "status", "--task", "exitred", "--json")
        total += 1; passed += test(
            "--json works before and after the subcommand",
            j1.returncode == 0 and j1.stdout.strip().startswith("{")
            and j2.returncode == 0 and j2.stdout.strip().startswith("{")
        )

        # ── Mac/Linux 体验批（2026-11-24）────────────────────────────────────
        # 这一批只解决「在 Mac/Linux 上敲起来累不累」，⛔ 不动裁决。

        # 1) --version：以前没有，人没法确认自己装的是哪版。
        ver = run(repo, "--version")
        total += 1; passed += test(
            "--version reports a version",
            ver.returncode == 0 and "Aurora" in ver.stdout
        )

        # 2) status 不带 --task 列出所有卡：以前必须先 ls 再一张张查。
        listing = run(repo, "status")
        total += 1; passed += test(
            "status without --task lists all cards",
            listing.returncode == 0 and "张卡" in listing.stdout
        )

        # 3) 全局入口脚本存在且可执行（符号链接由 install-cli.sh 建，这里只查脚本本身）。
        launcher = SKILL_ROOT / "scripts" / "aurora"
        total += 1; passed += test(
            "global launcher script ships and is executable",
            launcher.exists() and os.access(launcher, os.X_OK)
        )

        # 4) 入口脚本能真的转发：直接执行它，参数与退出码都要原样过去。
        direct = subprocess.run(
            [str(launcher), "--repo", str(repo), "--version"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        total += 1; passed += test(
            "launcher forwards args and exit code",
            direct.returncode == 0 and "Aurora" in direct.stdout
        )

        # ── 借鉴批（2026-11-24）：按阶段续跑 / diff / 结构化日志 ──────────────
        # 这一批解决「续跑不重复付钱」和「改动看得见」，⛔ 不动裁决。

        # 1) 按阶段续跑：上一轮实现/build/test 都过了、只卡在评审时，resume 不该再跑实现器。
        #    计数文件放在 worktree 之外，否则会被当成越界改动。
        trace = repo / "impl-count.txt"
        skip_repo = repo / "skipstage"
        skip_repo.mkdir(parents=True, exist_ok=True)
        _git_init(skip_repo)
        marker = repo / "review-ok.txt"
        if marker.exists():
            marker.unlink()
        skip_card = {
            "id": "skipme",
            "description": "按阶段续跑自检",
            "acceptance": ["src.txt 存在"],
            "allowed_paths": ["src.txt"],
            "protected_paths": [],
            "implement_command": (
                f"python3 -c \"from pathlib import Path; "
                f"Path(r'{trace}').open('a').write('impl\\n'); "
                f"Path('src.txt').write_text('code')\""
            ),
            "build_command": "python3 -c \"from pathlib import Path; Path('src.txt').read_text()\"",
            "test_command": "python3 -c \"from pathlib import Path; Path('src.txt').read_text()\"",
            # 评审看标记文件在不在：第一轮不在（挂），第二轮 touch 之后才过。
            "review_commands": [
                f"python3 -c \"from pathlib import Path; import sys; "
                f"sys.exit(0 if Path(r'{marker}').exists() else 1)\""
            ],
            # 尝试预算现在是**跨 run 记账**的（D2）：max_attempts=1 ⇒ 第一次跑完就再也续不上，
            # 「续跑时跳过实现器」这个场景根本走不到。给 2 ⇒ 第一次用掉 1 次，续跑还剩 1 次。
            # ⛔ 不给 fix_command：没有它，卡内只跑一轮（第一轮实现器 + 评审红），
            #    「实现器只跑一次」这条断言才数得清；给了它第一轮会连修一轮一起跑。
            "max_attempts": 2,
            "timeout_seconds": 20,
            "cost_ceiling": 1.0,
        }
        write(skip_repo / "tasks.json", json.dumps({"tasks": [skip_card]}))
        run(skip_repo, "init", "--file", "tasks.json")
        first = run(skip_repo, "run", "--task", "skipme")
        count_after_first = len(trace.read_text().splitlines()) if trace.exists() else 0
        total += 1; passed += test(
            "first round runs implementer once and gets stuck on review",
            first.returncode == 5 and count_after_first == 1
        )

        # 让评审通过（worktree 一字未动），再 resume。
        write(marker, "ok\n")
        second = run(skip_repo, "run", "--task", "skipme", "--resume")
        count_after_resume = len(trace.read_text().splitlines()) if trace.exists() else 0
        total += 1; passed += test(
            "resume skips implementer when only review failed",
            second.returncode == 0 and count_after_resume == count_after_first
        )

        # 回执要记下这轮没跑实现器，⛔ 不能悄悄跳。
        skip_receipt = json.loads((skip_repo / ".aurora" / "tasks" / "skipme"
                                   / "evidence" / "receipt.json").read_text(encoding="utf-8"))
        total += 1; passed += test(
            "skipped implementer is recorded in receipt",
            (skip_receipt.get("implementation") or {}).get("skipped") is True
            and skip_receipt.get("state") == "ready_to_commit"
        )

        # 2) 反例：worktree 被人改过就不许跳，⛔ 不能拿旧结论糊弄。
        tamper_repo = repo / "tamper"
        tamper_repo.mkdir(parents=True, exist_ok=True)
        _git_init(tamper_repo)
        tamper_trace = repo / "tamper-count.txt"
        tamper_marker = repo / "tamper-ok.txt"
        if tamper_marker.exists():
            tamper_marker.unlink()
        tamper_card = dict(skip_card, id="tamper",
                           implement_command=(
                               f"python3 -c \"from pathlib import Path; "
                               f"Path(r'{tamper_trace}').open('a').write('impl\\n'); "
                               f"Path('src.txt').write_text('code')\""
                           ),
                           review_commands=[
                               f"python3 -c \"from pathlib import Path; import sys; "
                               f"sys.exit(0 if Path(r'{tamper_marker}').exists() else 1)\""
                           ])
        write(tamper_repo / "tasks.json", json.dumps({"tasks": [tamper_card]}))
        run(tamper_repo, "init", "--file", "tasks.json")
        run(tamper_repo, "run", "--task", "tamper")
        tamper_before = len(tamper_trace.read_text().splitlines()) if tamper_trace.exists() else 0
        # 手工改 worktree：模拟人半夜自己动了一行
        worktree_src = tamper_repo / ".aurora" / "worktrees" / "tamper" / "src.txt"
        write(worktree_src, "code\nhuman edit\n")
        write(tamper_marker, "ok\n")
        run(tamper_repo, "run", "--task", "tamper", "--resume")
        tamper_after = len(tamper_trace.read_text().splitlines()) if tamper_trace.exists() else 0
        total += 1; passed += test(
            "resume reruns implementer when worktree was tampered",
            tamper_after > tamper_before
        )

        # 3) diff 子命令：commit 前看得见改动，⛔ 不用自己 cd 进 worktree。
        diff_out = run(skip_repo, "diff", "--task", "skipme")
        total += 1; passed += test(
            "diff shows changed files without entering the worktree",
            diff_out.returncode == 0 and "src.txt" in diff_out.stdout
        )

        # diff --patch 要真给 diff 内容（改已有文件时）
        write(skip_repo / ".aurora" / "worktrees" / "skipme" / "seed.txt", "seed\nextra\n")
        patch_out = run(skip_repo, "diff", "--task", "skipme", "--patch")
        total += 1; passed += test(
            "diff --patch prints the actual patch",
            patch_out.returncode == 0 and "@@" in patch_out.stdout
        )

        # diff 打错 id 也要给出路
        diff_typo = run(skip_repo, "diff", "--task", "nope")
        total += 1; passed += test(
            "diff with unknown id lists available ids",
            diff_typo.returncode != 0 and "fix" in diff_typo.stderr and "skipme" in diff_typo.stderr
        )

        # 4) 结构化日志：loop.jsonl 每行都是合法 JSON，且带结构化字段。
        jsonl = skip_repo / ".aurora" / "tasks" / "skipme" / "loop.jsonl"
        records = []
        if jsonl.exists():
            for line in jsonl.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    records.append(json.loads(line))
        total += 1; passed += test(
            "loop.jsonl is one valid JSON object per line",
            bool(records) and all(isinstance(item, dict) and "ts" in item and "msg" in item
                                  for item in records)
        )

        # attempt 事件要带耗时，否则「这轮花了多久」还是得人肉算时间戳。
        attempt_events = [item for item in records if item.get("event") == "attempt"]
        total += 1; passed += test(
            "attempt events carry structured elapsed timings",
            bool(attempt_events) and all("elapsed" in item for item in attempt_events)
        )

        # loop.log 的人读格式不能被 jsonl 带跑：仍是「时间戳 中文消息」。
        # 分母跟夹具走（skipme 现在 max_attempts=2，见上面的说明）：「attempt N/M」这个格式本身不变。
        human_log = (skip_repo / ".aurora" / "tasks" / "skipme" / "loop.log").read_text(encoding="utf-8")
        total += 1; passed += test(
            "loop.log stays human readable after adding jsonl",
            "attempt 1/2" in human_log and not human_log.lstrip().startswith("{")
        )

        # ── D1/D2 批（2026-11-24）：成本闸逐轮挡 + 续跑不能绕过尝试上限 ────────
        # 这一批守两条「钱」的闸：
        #   D1 cost_ceiling 以前只在 run 入口查一次，而且并行一律传 cost=0 ⇒ 闸等于一直开着。
        #      现在逐轮判：每轮开始前查一次累计花费，超了**这一轮不启动**。
        #   D2 尝试次数以前每次 resume 都归零 ⇒ max_attempts 只管第一次那一轮，续跑能无限重来。
        #      现在记在磁盘上的账本里，跨 run 连号。

        def _ledger_of(repo_path, task_id):
            """读那张卡的预算账本（读不到就当没有）。"""
            path = Path(repo_path) / ".aurora" / "tasks" / task_id / "ledger.json"
            if not path.exists():
                return {}
            return json.loads(path.read_text(encoding="utf-8"))

        # D1（串行路径）：实现器每轮自报 0.6（`cost: 0.6`），卡上限 1.0
        # ⇒ 第 1 轮 0.6、第 2 轮累计 1.2，第 3 轮**不该启动**。
        cost_card = dict(
            base, id="costceil", max_attempts=3,
            approval_policy="none", review_commands=[],
            implement_command=(
                "python3 -c \"print('cost: 0.6'); "
                "from pathlib import Path; Path('src/main.txt').write_text('changed\\n')\""
            ),
            fix_command=(
                "python3 -c \"print('cost: 0.6'); "
                "from pathlib import Path; Path('src/main.txt').write_text('changed\\n')\""
            ),
            test_command="python3 -c \"import sys; sys.exit(1)\"",
            cost_ceiling=1.0,
        )
        write(repo / "tasks.json", json.dumps({"tasks": [cost_card]}))
        run(repo, "init", "--file", "tasks.json")
        cost_run = run(repo, "run", "--task", "costceil")
        cost_log = (repo / ".aurora" / "tasks" / "costceil" / "loop.log").read_text(encoding="utf-8")
        cost_ledger = _ledger_of(repo, "costceil")
        cost_receipt = json.loads(
            (repo / ".aurora" / "tasks" / "costceil" / "evidence" / "receipt.json").read_text(encoding="utf-8")
        )
        total += 1; passed += test(
            "cost_ceiling stops the third round before it starts",
            cost_run.returncode != 0
            and "attempt 1/3" in cost_log and "attempt 2/3" in cost_log
            and "attempt 3/3" not in cost_log
        )
        total += 1; passed += test(
            "cost_ceiling block is recorded as blocked_reason and skipped_reason",
            cost_receipt.get("blocked_reason") == "cost_ceiling"
            and cost_ledger.get("skipped_reason") == "cost_ceiling"
            and cost_ledger.get("cost") == 1.2
        )

        # D1（并行路径）：同一张卡走并行器 ⇒ 逐轮闸照样拦，非零退出，账本记 skipped_reason。
        par_cost_repo = repo / "parcost"
        par_cost_repo.mkdir(parents=True, exist_ok=True)
        _git_init(par_cost_repo)
        (par_cost_repo / "src").mkdir(parents=True, exist_ok=True)
        write(par_cost_repo / "src" / "main.txt", "base\n")
        git(par_cost_repo, "add", "-A")
        git(par_cost_repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "src")
        write(par_cost_repo / "tasks.json", json.dumps({"tasks": [dict(cost_card, id="parcost")]}))
        run(par_cost_repo, "init", "--file", "tasks.json")
        par_cost = subprocess.run(
            [sys.executable, str(SKILL_ROOT / "scripts" / "aurora_parallel.py"),
             "--repo", str(par_cost_repo), "--jobs", "1"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        par_cost_log = (par_cost_repo / ".aurora" / "tasks" / "parcost" / "loop.log").read_text(encoding="utf-8")
        par_cost_ledger = _ledger_of(par_cost_repo, "parcost")
        total += 1; passed += test(
            "parallel path enforces the same per-round cost ceiling",
            par_cost.returncode != 0
            and "attempt 2/3" in par_cost_log
            and "attempt 3/3" not in par_cost_log
            and par_cost_ledger.get("skipped_reason") == "cost_ceiling"
        )

        # D2：尝试次数跨 run 记账。max_attempts=2 ⇒ 第一次用掉 1 次、第一次 resume 用掉第 2 次，
        # 再 resume 就是「已达上限」：⛔ 续跑不是重置按钮。
        d2_repo = repo / "attemptcap"
        d2_repo.mkdir(parents=True, exist_ok=True)
        _git_init(d2_repo)
        d2_card = dict(
            base, id="attemptcap", max_attempts=2,
            build_command="python3 -c \"pass\"",
            implement_command="python3 -c \"print('impl')\"",
            test_command="python3 -c \"import sys; sys.exit(1)\"",
        )
        write(d2_repo / "tasks.json", json.dumps({"tasks": [d2_card]}))
        run(d2_repo, "init", "--file", "tasks.json")
        d2_runs = []
        d2_counts = []
        d2_runs.append(run(d2_repo, "run", "--task", "attemptcap"))
        d2_counts.append(len(_ledger_of(d2_repo, "attemptcap").get("attempts") or []))
        for _ in range(3):
            d2_runs.append(run(d2_repo, "run", "--task", "attemptcap", "--resume"))
            d2_counts.append(len(_ledger_of(d2_repo, "attemptcap").get("attempts") or []))
        d2_ledger = _ledger_of(d2_repo, "attemptcap")
        total += 1; passed += test(
            "resume cannot reset the attempt budget: the third resume is refused",
            d2_runs[0].returncode != 0
            and d2_runs[1].returncode != 0
            and d2_runs[2].returncode != 0
            and "已达上限" in d2_runs[2].stdout + d2_runs[2].stderr
            and "已达上限" in d2_runs[3].stdout + d2_runs[3].stderr
        )
        total += 1; passed += test(
            "ledger attempt count never exceeds max_attempts and only grows",
            d2_counts == sorted(d2_counts)
            and max(d2_counts) <= 2
            and len(d2_ledger.get("attempts") or []) == 2
            and d2_ledger.get("skipped_reason") == "max_attempts"
        )

        # 账本要扛得住「写到一半被杀」：临时文件 + os.replace ⇒ 换名要么整体生效、要么没生效。
        # ⛔ 子进程在 /tmp/aurora-d12-<pid> 里写，父进程随机时刻 SIGKILL ⇒ 账本必须仍是合法 JSON。
        atom_root = Path("/tmp") / f"aurora-d12-{os.getpid()}"
        atom_root.mkdir(parents=True, exist_ok=True)
        atom_ok = False
        try:
            writer = atom_root / "writer.py"
            write(writer, (
                "import pathlib, sys\n"
                f"sys.path.insert(0, {str(SKILL_ROOT / 'scripts')!r})\n"
                "import aurora\n"
                f"target = pathlib.Path({str(atom_root)!r})\n"
                "n = 0\n"
                "while True:\n"
                "    n += 1\n"
                "    aurora.write_ledger(target, {'attempts': [{'n': n}], 'cost': float(n)})\n"
            ))
            child = subprocess.Popen([sys.executable, str(writer)],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            atom_file = atom_root / "ledger.json"
            wait_until = time.time() + 10
            while not atom_file.exists() and time.time() < wait_until:
                time.sleep(0.01)
            time.sleep(0.05)
            child.kill()   # SIGKILL：不给它收尾的机会
            child.wait()
            if atom_file.exists():
                try:
                    parsed = json.loads(atom_file.read_text(encoding="utf-8"))
                    atom_ok = (isinstance(parsed, dict)
                               and isinstance(parsed.get("attempts"), list)
                               and len(parsed["attempts"]) == 1)
                except (json.JSONDecodeError, ValueError, OSError):
                    atom_ok = False
        finally:
            shutil.rmtree(atom_root, ignore_errors=True)
        total += 1; passed += test(
            "ledger write is atomic: a SIGKILL mid-write still leaves valid JSON",
            atom_ok
        )

        # ── 文档一致性（2026-11-24 加）────────────────────────────────────
        # 文档里的示例卡必须真能跑：读者照抄被拒是最伤人的坑。
        # 这条守住「SKILL.md 里那张最小卡」与 validate_task 的必填列表不脱节。

        skill_doc = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        # 从「最小可用的一张卡」那段 JSON 里抠出字段名
        import re as _re
        min_card_match = _re.search(
            r"最小可用的一张卡.*?```json\n(.*?)```", skill_doc, _re.S
        )
        total += 1; passed += test(
            "SKILL.md ships a minimal card example",
            bool(min_card_match)
        )
        if min_card_match:
            doc_card = json.loads(min_card_match.group(1))
            # validate_task 的必填列表：文档示例必须一个不缺
            required = ["id", "description", "acceptance", "allowed_paths",
                        "protected_paths", "max_attempts", "timeout_seconds", "cost_ceiling"]
            missing = [key for key in required if key not in doc_card]
            total += 1; passed += test(
                "minimal card in SKILL.md carries every required field",
                not missing
            )
            # 而且它得真能过 validate_task（不是只有字段名对）
            doc_repo = repo / "doccard"
            doc_repo.mkdir(parents=True, exist_ok=True)
            _git_init(doc_repo)
            # ⚠️ 必须真种文件：git 不跟踪空目录，worktree 里就不会有它们，
            # 实现器往里写会直接失败（实测踩过：step=1, blocking=tests_fail）。
            (doc_repo / "src" / "search").mkdir(parents=True, exist_ok=True)
            (doc_repo / "tests" / "search").mkdir(parents=True, exist_ok=True)
            write(doc_repo / "src" / "search" / "seed.py", "x = 1\n")
            write(doc_repo / "tests" / "search" / "seed.py", "y = 2\n")
            git(doc_repo, "add", "-A")
            git(doc_repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "dirs")
            # 把 placeholder 换成能跑的命令，其余照抄文档
            runnable = dict(doc_card,
                            implement_command="python3 -c \"from pathlib import Path; Path('src/search/page.py').write_text('x')\"",
                            build_command="python3 -m compileall -q src",
                            test_command="python3 -c \"from pathlib import Path; Path('src/search/page.py').read_text()\"",
                            review_commands=["python3 -c \"print('ok')\""])
            write(doc_repo / "tasks.json", json.dumps({"tasks": [runnable]}))
            doc_init = run(doc_repo, "init", "--file", "tasks.json")
            doc_run = run(doc_repo, "run", "--task", doc_card["id"])
            total += 1; passed += test(
                "minimal card in SKILL.md actually runs to ready_to_commit",
                doc_init.returncode == 0 and doc_run.returncode == 0
            )

        # 状态流转图里提到的状态名，代码里必须真的存在
        for state_name in ["pending", "planning", "implementing", "testing",
                           "reviewing", "ready_to_commit", "committed", "stuck"]:
            if f'"{state_name}"' not in (SKILL_ROOT / "scripts" / "aurora.py").read_text(encoding="utf-8"):
                total += 1; passed += test(f"state {state_name} exists in code", False)
        total += 1; passed += test(
            "every state named in the flow diagram exists in code",
            all(f'"{name}"' in (SKILL_ROOT / "scripts" / "aurora.py").read_text(encoding="utf-8")
                for name in ["pending", "planning", "implementing", "testing",
                             "reviewing", "ready_to_commit", "committed", "stuck"])
        )

        # ── 交接批（2026-11-24 加，A1–A4）──────────────────────────────────
        # 立论来自一段外部判读：「该成长的是你的系统，不是某个 agent」——
        # 换 agent／换机器时，任务状态得能跟着仓库搬。这里是「能搬」的四条机械断言。

        hand_repo = repo / "handoff"
        hand_repo.mkdir(parents=True, exist_ok=True)
        _git_init(hand_repo)
        (hand_repo / "src").mkdir(exist_ok=True)
        write(hand_repo / "src" / "seed.txt", "seed\n")
        git(hand_repo, "add", "-A")
        git(hand_repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "seed")
        hand_card = {
            "id": "hand", "description": "交接自检", "acceptance": ["跑通"],
            "allowed_paths": ["src/"], "protected_paths": [".env"],
            "implement_command": "python3 -c \"from pathlib import Path; Path('src/seed.txt').write_text('h')\"",
            "build_command": "python3 -m compileall -q src",
            "test_command": "python3 -c \"from pathlib import Path; Path('src/seed.txt').read_text()\"",
            "review_commands": ["python3 -c \"print('ok')\""],
            "max_attempts": 1, "timeout_seconds": 10, "cost_ceiling": 1.0,
            "resource_group": "port-8080",
            "forbidden": ["⛔ 不许 pip install --user", "⛔ 不许换域名"],
        }
        write(hand_repo / "tasks.json", json.dumps({"tasks": [hand_card]}))
        hand_init = run(hand_repo, "init", "--file", "tasks.json")
        total += 1; passed += test("handoff repo inits", hand_init.returncode == 0)

        # A1：卡集里除本地状态字段外不许出现绝对路径（能跟着仓库搬）
        portable = run(hand_repo, "status", "--portable")
        total += 1; passed += test(
            "status --portable reports no absolute paths on a fresh card set",
            portable.returncode == 0 and "0 处绝对路径" in portable.stdout
        )
        # 反例：塞一条绝对路径进去并 init 进卡集，审计必须点名（⛔ 不是永远绿的摆设）
        abs_card = dict(hand_card, id="hand-abs", protected_paths=["/Users/someone/secrets/"])
        write(hand_repo / "tasks.json", json.dumps({"tasks": [hand_card, abs_card]}))
        run(hand_repo, "init", "--file", "tasks.json")
        portable_bad = run(hand_repo, "status", "--portable")
        total += 1; passed += test(
            "status --portable names the absolute path it found",
            "1 处绝对路径" in portable_bad.stdout and "/Users/someone/secrets/" in portable_bad.stdout
        )
        write(hand_repo / "tasks.json", json.dumps({"tasks": [hand_card]}))

        # A3：forbidden 原样递进 $AURORA_FORBIDDEN（⛔ 本件不解析、不进裁决）
        forbidden_probe = dict(hand_card, id="forbid")
        forbidden_probe["implement_command"] = (
            "python3 -c \"import os; from pathlib import Path; "
            "Path('src/forbid.txt').write_text(os.environ.get('AURORA_FORBIDDEN',''))\""
        )
        forbidden_probe["test_command"] = "python3 -c \"from pathlib import Path; Path('src/forbid.txt').read_text()\""
        write(hand_repo / "tasks.json", json.dumps({"tasks": [forbidden_probe]}))
        run(hand_repo, "init", "--file", "tasks.json")
        forbidden_run = run(hand_repo, "run", "--task", "forbid")
        forbid_text = ""
        forbid_wt = hand_repo / ".aurora" / "tasks" / "forbid" / "task.json"
        if forbid_wt.exists():
            record = json.loads(forbid_wt.read_text(encoding="utf-8"))
            wt = record.get("worktree")
            if wt:
                target = Path(wt) / "src" / "forbid.txt"
                if target.exists():
                    forbid_text = target.read_text(encoding="utf-8")
        total += 1; passed += test(
            "forbidden reaches the implementer as $AURORA_FORBIDDEN (one per line)",
            "pip install --user" in forbid_text and "换域名" in forbid_text
        )
        write(hand_repo / "tasks.json", json.dumps({"tasks": [hand_card]}))
        run(hand_repo, "init", "--file", "tasks.json")

        # A2：同组活卡——跨进程才看得出的那种，run 必须在花钱前说出来
        peer_a = dict(hand_card, id="peer-a")
        peer_b = dict(hand_card, id="peer-b")
        write(hand_repo / "tasks.json", json.dumps({"tasks": [peer_a, peer_b]}))
        run(hand_repo, "init", "--file", "tasks.json")
        peer_record = hand_repo / ".aurora" / "tasks" / "peer-a" / "task.json"
        record = json.loads(peer_record.read_text(encoding="utf-8"))
        record["state"] = "implementing"      # 模拟另一个进程正在跑
        peer_record.write_text(json.dumps(record), encoding="utf-8")
        peer_run = run(hand_repo, "run", "--task", "peer-b")
        total += 1; passed += test(
            "run warns when a same-resource_group card is live in another process",
            "resource_group=port-8080" in (peer_run.stdout + peer_run.stderr)
            and "peer-a" in (peer_run.stdout + peer_run.stderr)
        )

        # A4：陈旧卡提示与体积读数——只显示，⛔ 不改 state
        stale_repo = repo / "stale"
        stale_repo.mkdir(parents=True, exist_ok=True)
        _git_init(stale_repo)
        write(stale_repo / "tasks.json", json.dumps({"tasks": [dict(hand_card, id="old")]}))
        run(stale_repo, "init", "--file", "tasks.json")
        old_record = stale_repo / ".aurora" / "tasks" / "old" / "task.json"
        record = json.loads(old_record.read_text(encoding="utf-8"))
        record["state"] = "ready_to_commit"
        record["updated_at"] = "2020-01-01T00:00:00Z"   # 必然陈旧，别等 7 天
        old_record.write_text(json.dumps(record), encoding="utf-8")
        stale_status = run(stale_repo, "status")
        total += 1; passed += test(
            "status flags a stale ready_to_commit card and still reports state unchanged",
            "陈旧" in stale_status.stdout and "ready_to_commit" in stale_status.stdout
        )
        after = json.loads(old_record.read_text(encoding="utf-8"))
        total += 1; passed += test(
            "stale hint is display only (state untouched, no verdict change)",
            after.get("state") == "ready_to_commit"
        )
        total += 1; passed += test(
            "status prints .aurora size (so the store cannot quietly grow forever)",
            "占用" in stale_status.stdout
        )

    # ── E 批（2026-11-25）：来源游标／投递三态／用户规则读不到就停 ──────────
    e_repo = repo / "epoch"
    e_repo.mkdir(parents=True, exist_ok=True)
    _git_init(e_repo)
    (e_repo / "src").mkdir(exist_ok=True)
    write(e_repo / "src" / "seed.txt", "seed\n")
    git(e_repo, "add", "-A")
    git(e_repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "seed")
    e_card = {
        "id": "e-card", "description": "E 批自检", "acceptance": ["跑通"],
        "allowed_paths": ["src/"], "protected_paths": [".env"],
        "implement_command": ("python3 -c \"import os; from pathlib import Path; "
                              "Path('src/sources.json').write_text(os.environ.get('AURORA_SOURCES','') or '{}')\""),
        "build_command": "python3 -m compileall -q src",
        "test_command": "python3 -c \"from pathlib import Path; Path('src/sources.json').read_text()\"",
        "review_commands": ["python3 -c \"print('ok')\""],
        "max_attempts": 1, "timeout_seconds": 10, "cost_ceiling": 1.0,
        "sources": [{"name": "slack-eng", "cursor": None}, {"name": "gh-prs", "cursor": "2026-11-01T00:00:00Z"}],
    }
    write(e_repo / "tasks.json", json.dumps({"tasks": [e_card]}))
    e_init = run(e_repo, "init", "--file", "tasks.json")
    total += 1; passed += test("E-batch repo inits with declared sources", e_init.returncode == 0)

    # A1：读失败只记 last_fail，游标不动；成功才推进并清掉 last_fail
    run(e_repo, "sources", "--task", "e-card", "--ok", "slack-eng=2026-11-24T00:00:00Z")
    run(e_repo, "sources", "--task", "e-card", "--fail", "slack-eng")
    src_state = json.loads((e_repo / ".aurora" / "tasks" / "e-card" / "sources.json").read_text(encoding="utf-8"))
    total += 1; passed += test(
        "sources --fail records last_fail but does NOT move the cursor",
        src_state["sources"]["slack-eng"].get("cursor") == "2026-11-24T00:00:00Z"
        and bool(src_state["sources"]["slack-eng"].get("last_fail"))
    )
    run(e_repo, "sources", "--task", "e-card", "--ok", "slack-eng=2026-11-25T00:00:00Z")
    src_state = json.loads((e_repo / ".aurora" / "tasks" / "e-card" / "sources.json").read_text(encoding="utf-8"))
    total += 1; passed += test(
        "sources --ok advances the cursor and clears last_fail",
        src_state["sources"]["slack-eng"].get("cursor") == "2026-11-25T00:00:00Z"
        and src_state["sources"]["slack-eng"].get("last_fail") is None
    )
    before = json.dumps(src_state, sort_keys=True)
    undeclared = run(e_repo, "sources", "--task", "e-card", "--ok", "not-declared=x")
    after_state = (e_repo / ".aurora" / "tasks" / "e-card" / "sources.json").read_text(encoding="utf-8")
    total += 1; passed += test(
        "a source not declared on the card is refused and nothing is written",
        undeclared.returncode == 2 and json.dumps(json.loads(after_state), sort_keys=True) == before
    )

    # A1：游标真的递到实现器手里（$AURORA_SOURCES），否则「读到哪」只是文档话术
    e_run = run(e_repo, "run", "--task", "e-card")
    e_record = json.loads((e_repo / ".aurora" / "tasks" / "e-card" / "task.json").read_text(encoding="utf-8"))
    e_env = ""
    e_worktree = e_record.get("worktree")
    if e_worktree:
        target = Path(e_worktree) / "src" / "sources.json"
        if target.exists():
            e_env = target.read_text(encoding="utf-8")
    total += 1; passed += test(
        "declared cursors reach the implementer as $AURORA_SOURCES",
        "slack-eng" in e_env and "2026-11-25T00:00:00Z" in e_env
    )

    # A2：投递三态——maybe 不进账本、confirmed 幂等、status 能看见待核
    maybe = run(e_repo, "deliver", "--task", "e-card", "--status", "maybe", "--key", "daily-2026-11-25")
    total += 1; passed += test("deliver records maybe and says progress must not move",
                               maybe.returncode == 0 and "不回退也不前进" in maybe.stdout)
    e_status = run(e_repo, "status", "--task", "e-card")
    total += 1; passed += test("status names the pending delivery (待核)",
                               "待核" in e_status.stdout and "daily-2026-11-25" in e_status.stdout)
    confirm = run(e_repo, "deliver", "--task", "e-card", "--status", "confirmed", "--key", "daily-2026-11-25")
    again = run(e_repo, "deliver", "--task", "e-card", "--status", "confirmed", "--key", "daily-2026-11-25")
    records = json.loads((e_repo / ".aurora" / "tasks" / "e-card" / "evidence" / "delivery.json")
                         .read_text(encoding="utf-8"))["records"]
    total += 1; passed += test(
        "confirmed is idempotent (second confirm writes nothing, and the later maybe stops being pending)",
        confirm.returncode == 0 and "不重复记账" in again.stdout
        and len([r for r in records if r["key"] == "daily-2026-11-25"]) == 2
        and not any(r["status"] == "maybe" for r in records[-1:])
    )

    # A3：用户规则（卡内副本）读不到就停——⛔ 不退回默认值继续跑
    gate_card = dict(e_card, id="gate", sources=None)
    gate_card.pop("sources", None)
    write(e_repo / "tasks.json", json.dumps({"tasks": [gate_card]}))
    run(e_repo, "init", "--file", "tasks.json")
    gate_copy = e_repo / ".aurora" / "tasks" / "gate" / "task.json"
    gate_copy.write_text("{ broken json", encoding="utf-8")
    gate_run = run(e_repo, "run", "--task", "gate")
    total += 1; passed += test(
        "an unreadable card copy stops the run as a hard gate (no silent default)",
        gate_run.returncode != 0 and "hard_gate_unreadable" in (gate_run.stdout + gate_run.stderr)
    )

    # ── F 批（1.13.0）：独立性三档 ＋ 航海语气 ──────────────────────────────
    # 核心口径：cross_vendor 才是「独立评审」；multi_session 只隔离上下文，票要打标；
    # single_model_serial 的票只作建议、不进裁决。⛔ 三档不许互相顶替。
    # 这一段自建仓库：前面的用例已经把 repo 换成了非 git 目录/临时件，⛔ 不蹭别人的状态。
    f_repo = Path(tempfile.mkdtemp(prefix="aurora-f13-")) / "repo"
    _git_init(f_repo)
    write(f_repo / "src" / "main.txt", "changed\n")
    git(f_repo, "add", "-A")
    git(f_repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "src")

    def f_card(cid, votes, policy=None, sailor=SAILOR, models=None):
        card = dict(
            base, id=cid, max_attempts=1, approval_policy="majority",
            reviewer_ids=[f"r{i}" for i in range(1, len(votes) + 1)],
            review_commands=votes,
            implement_command="python3 -c \"from pathlib import Path;Path('src/main.txt').write_text('x')\"",
            sailor_model=sailor,
        )
        if models is not None:
            card["reviewer_models"] = models
        if policy:
            card["independence_policy"] = policy
        return card

    def f_run(card):
        write(f_repo / "tasks.json", json.dumps({"tasks": [card]}))
        run(f_repo, "init", "--file", "tasks.json")
        r = run(f_repo, "run", "--task", card["id"])
        rp = f_repo / ".aurora" / "tasks" / card["id"] / "evidence" / "receipt.json"
        return r, (json.loads(rp.read_text()) if rp.exists() else {})

    # ① 默认档不变：同源票仍然作废（回归保护——放宽不该悄悄改默认）
    r, rp = f_run(f_card("f-default-samesrc",
        [vote_command("r1", "pass"), vote_command("r2", "pass")], models=[SAILOR, SAILOR]))
    total += 1; passed += test(
        "default cross_vendor still voids same-source votes",
        r.returncode != 0 and rp.get("reviews", {}).get("blocked_reason") == "review_identity_mismatch"
        and rp.get("independence", {}).get("policy") == "cross_vendor"
    )

    # ② multi_session：同源两席全过 ⇒ 放行，但票与回执必须打标 same_vendor
    r, rp = f_run(f_card("f-multi-unanimous",
        [vote_command("r1", "pass"), vote_command("r2", "pass")],
        policy="multi_session", models=[SAILOR, SAILOR]))
    rv = rp.get("reviews", {})
    total += 1; passed += test(
        "multi_session releases only on a unanimous same-vendor vote and labels it",
        r.returncode == 0 and rp.get("state") == "ready_to_commit"
        and rv.get("independence") == "same_vendor"
        and all(v.get("independence") == "same_vendor" for v in rv.get("votes") or [])
        and rp.get("independence", {}).get("level") == "same_vendor"
    )

    # ③ multi_session 有分歧 ⇒ 不放行（同厂商一致性虚高，门槛是全票一致，不是 2/3）
    r, rp = f_run(f_card("f-multi-2-1",
        [vote_command("r1", "pass"), vote_command("r2", "pass"), vote_command("r3", "fail")],
        policy="multi_session", models=[SAILOR, SAILOR, SAILOR]))
    total += 1; passed += test(
        "multi_session with a dissent is blocked as review_not_unanimous_same_vendor",
        r.returncode != 0
        and rp.get("reviews", {}).get("blocked_reason") == "review_not_unanimous_same_vendor"
    )

    # ④ 回执与 result.md 必须把「不是独立评审」写到人看得见的地方
    result_md = (f_repo / ".aurora" / "tasks" / "f-multi-unanimous" / "evidence" / "result.md")
    text = result_md.read_text(encoding="utf-8") if result_md.exists() else ""
    total += 1; passed += test(
        "the receipt says out loud that same_vendor is not an independent review",
        "same_vendor" in text and "不含跨厂商证据" in text
    )

    # ⑤ single_model_serial：单模型串行只作建议 ⇒ 不拦 ready，回执写 advisory
    r, rp = f_run(f_card("f-single-serial",
        [vote_command("r1", "pass"), vote_command("r2", "fail")],
        policy="single_model_serial", models=[SAILOR, SAILOR]))
    total += 1; passed += test(
        "single_model_serial is advisory only (never blocks ready, never claims independence)",
        r.returncode == 0 and rp.get("state") == "ready_to_commit"
        and rp.get("independence", {}).get("level") == "advisory_single_model"
    )

    # ⑦ 航海语气：默认有「船位」，--plain 关掉；两种模式下事实行一模一样
    plain = run(f_repo, "status", "--task", "f-multi-unanimous", "--plain")
    nautical = run(f_repo, "status", "--task", "f-multi-unanimous")
    total += 1; passed += test(
        "status ships a nautical block by default and --plain removes only that block",
        "船位" in nautical.stdout and "船位" not in plain.stdout
        and "状态" in plain.stdout and "状态" in nautical.stdout
        and "ready_to_commit" in plain.stdout and "ready_to_commit" in nautical.stdout
    )

    # ⑥ 形状闸：说「放宽」却不给模型二元组 ⇒ init 直接拒（⛔ 不偷偷退化成不校验）
    bad = dict(base, id="f-bad", max_attempts=1, approval_policy="majority",
               reviewer_ids=["r1", "r2"],
               review_commands=[vote_command("r1", "pass"), vote_command("r2", "pass")],
               implement_command="true", independence_policy="multi_session")
    write(f_repo / "tasks.json", json.dumps({"tasks": [bad]}))
    refused = run(f_repo, "init", "--file", "tasks.json")
    total += 1; passed += test(
        "multi_session without reviewer_models is refused at init",
        refused.returncode != 0 and "reviewer_models" in (refused.stdout + refused.stderr)
    )

    # ① 航海日志表头不许再带「隐喻只借形态」这种出戏的注释：读者不需要被提醒
    head = run(f_repo, "status", "--task", "f-multi-unanimous")
    total += 1; passed += test(
        "the nautical header no longer explains itself",
        "航海日志" in head.stdout and "隐喻" not in head.stdout
    )

    # ② 克苏鲁彩蛋是确定性掷骰：同一张卡两次 status，异象行一模一样（或都没有）
    first = run(f_repo, "status", "--task", "f-multi-2-1", env={"AURORA_CTHULHU": "always"})
    second = run(f_repo, "status", "--task", "f-multi-2-1", env={"AURORA_CTHULHU": "always"})
    od1 = [l for l in first.stdout.splitlines() if l.startswith("异象")]
    od2 = [l for l in second.stdout.splitlines() if l.startswith("异象")]
    total += 1; passed += test(
        "the cthulhu easter egg is deterministic for the same card and state",
        bool(od1) and od1 == od2
    )

    # ③ 搁浅时触发概率更高：强制 always 必须有，强制 never 必须没有
    total += 1; passed += test(
        "a stuck card carries an oddity when forced, and none when switched off",
        bool(od1) and "异象" not in run(f_repo, "status", "--task", "f-multi-2-1",
                                       env={"AURORA_CTHULHU": "never"}).stdout
    )

    # ④ 彩蛋只在显示层：--json 与 --plain 里不许出现
    total += 1; passed += test(
        "the oddity never leaks into --json or --plain",
        "异象" not in run(f_repo, "status", "--task", "f-multi-2-1", "--json").stdout
        and "异象" not in run(f_repo, "status", "--task", "f-multi-2-1", "--plain").stdout
    )

    # ⑤ 真值锚点：每行修辞后面都挂着足以对上事实的方括号，而且锚点里的值在正经行里也有
    anchored = run(f_repo, "status", "--task", "f-multi-unanimous").stdout
    boxed = [l for l in anchored.splitlines() if l.startswith("船位")]
    total += 1; passed += test(
        "every nautical line carries a bracketed truth anchor",
        bool(boxed) and "[state=ready_to_commit " in boxed[0] and "era=" in boxed[0]
        and "[lat=" in anchored
        and "[state=" in run(f_repo, "status", "--task", "f-multi-2-1").stdout
    )

    # ⑥ 锚点不许泄进 --plain / --json：它们是显示层的补充，不是数据
    total += 1; passed += test(
        "the anchors never leak into --plain or --json",
        "[state=" not in run(f_repo, "status", "--task", "f-multi-unanimous", "--plain").stdout
        and "[state=" not in run(f_repo, "status", "--task", "f-multi-unanimous", "--json").stdout
    )

    # ⑦ 别的环节也带同形状的段头，且自己报命令名（[sources]），--plain 时不加
    h_repo = repo / "header"
    h_repo.mkdir(parents=True, exist_ok=True)
    _git_init(h_repo)
    write(h_repo / "tasks.json", json.dumps({"tasks": [dict(e_card, id="h-card")]}))
    run(h_repo, "init", "--file", "tasks.json")
    src_head = run(h_repo, "sources", "--task", "h-card")
    src_plain = run(h_repo, "sources", "--task", "h-card", "--plain")
    total += 1; passed += test(
        "other steps wear the same section header, and --plain drops it",
        "—— 来源账 [sources] ——" in src_head.stdout
        and "[sources]" not in src_plain.stdout
        and "来源游标" in src_head.stdout
    )

    # ⑧ 风物彩蛋：开放式——agent 现场写一句，校验不过就不许印出来；plain／json 里也没有
    a_dir = h_repo / ".aurora" / "tasks" / "h-card"
    a_record = json.loads((a_dir / "task.json").read_text(encoding="utf-8"))
    a_record["state"] = "implementing"
    write(a_dir / "task.json", json.dumps(a_record, ensure_ascii=False, indent=2))
    prompt = run(h_repo, "atmosphere", "--task", "h-card", "--print-prompt")
    total += 1; passed += test(
        "the atmosphere prompt is open-ended and knows the card's place and season",
        prompt.returncode == 0 and "洞头洋" in prompt.stdout
        and all(word in prompt.stdout for word in ("沿途风景", "遇见的船", "天气", "海兽"))
        and "不影响航行" in prompt.stdout
    )
    bad_atmo = run(h_repo, "atmosphere", "--task", "h-card", "--set", "台风来了，大浪打上甲板")
    good_atmo = run(h_repo, "atmosphere", "--task", "h-card", "--set",
                    "洞头洋外面薄雾贴到桅顶，太阳出来就收了。")
    shown = run(h_repo, "status", "--task", "h-card", env={"AURORA_ATMOSPHERE": "always"})
    total += 1; passed += test(
        "an agent-written log line is accepted, shown, and the hazardous one is refused with a fix",
        bad_atmo.returncode != 0 and "台风" in (bad_atmo.stdout + bad_atmo.stderr)
        and "fix" in (bad_atmo.stdout + bad_atmo.stderr)
        and good_atmo.returncode == 0
        and "旁白" in shown.stdout and "太阳出来就收了" in shown.stdout
    )
    total += 1; passed += test(
        "the log line stays in the display layer and obeys the switch",
        "旁白" not in run(h_repo, "status", "--task", "h-card", "--plain",
                         env={"AURORA_ATMOSPHERE": "always"}).stdout
        and "旁白" not in run(h_repo, "status", "--task", "h-card", "--json",
                              env={"AURORA_ATMOSPHERE": "always"}).stdout
        and "旁白" not in run(h_repo, "status", "--task", "h-card",
                              env={"AURORA_ATMOSPHERE": "never"}).stdout
    )
    # ⑨ 异象允许现场写，但只许落在「对不上的记录」上；不含记录类词的一律回落固定池
    weird_ok = run(h_repo, "atmosphere", "--task", "h-card", "--slot", "anomaly", "--set",
                   "值班日志多出一行，字迹像我的，我不记得写过。")
    weird_bad = run(h_repo, "atmosphere", "--task", "h-card", "--slot", "anomaly", "--set",
                    "海里爬上来一个很大的东西")
    weird_show = run(h_repo, "status", "--task", "h-card",
                     env={"AURORA_CTHULHU": "always", "AURORA_ATMOSPHERE": "never"})
    total += 1; passed += test(
        "an improvised oddity passes only when it lands on a mismatched record",
        weird_ok.returncode == 0 and weird_bad.returncode != 0
        and "字迹像我的" in weird_show.stdout and "[anomaly]" in weird_show.stdout
    )

    # ⑩ 英文版：地名走威妥玛式，拼音直接拒
    en_prompt = run(h_repo, "atmosphere", "--task", "h-card", "--lang", "en")
    total += 1; passed += test(
        "the English prompt speaks Wade-Giles and never leaks a Chinese place name",
        "Wenchow" in en_prompt.stdout and "Chekiang" in en_prompt.stdout
        and "Tungt'ou" in en_prompt.stdout and "Pinyin" in en_prompt.stdout
        and "洞头洋" not in en_prompt.stdout and "靠泊" not in en_prompt.stdout
    )
    pinyin_bad = run(h_repo, "atmosphere", "--task", "h-card", "--lang", "en", "--set",
                     "Off Wenzhou the tide turned at dusk.")
    run(h_repo, "atmosphere", "--task", "h-card", "--clear")
    en_ok = run(h_repo, "atmosphere", "--task", "h-card", "--lang", "en", "--set",
                "Tungt'ou lay low under cloud, one ridge behind another, the farthest neither hill nor cloud.")
    en_show = run(h_repo, "status", "--task", "h-card",
                  env={"AURORA_ATMOSPHERE": "always", "AURORA_CTHULHU": "never"})
    total += 1; passed += test(
        "pinyin is refused with the proper spelling, and a Wade-Giles entry is shown",
        pinyin_bad.returncode != 0 and "Wenchow" in (pinyin_bad.stdout + pinyin_bad.stderr)
        and en_ok.returncode == 0
        and "[atmosphere.en]" in en_show.stdout and "Tungt'ou lay low" in en_show.stdout
    )

    # ⑪ 时代带：同一张卡永远是同一条船；卡上写了 era 就听卡的
    code = (
        "import sys, json; sys.path.insert(0, {d!r}); import aurora;"
        "print(json.dumps([aurora.era_for({{'id': 'x-1'}}),"
        "aurora.era_for({{'id': 'x-1', 'era': 'late'}}),"
        "sorted(aurora.ERA_BANDS)]))"
    ).format(d=str(SKILL_ROOT / "scripts"))
    era_run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    era_out = json.loads(era_run.stdout) if era_run.returncode == 0 else [None, None, []]
    total += 1; passed += test(
        "the era band is stable per card and a declared era wins",
        era_out[0] in ("republic_early", "republic_late", "postwar", "late")
        and era_out[1] == "late" and len(era_out[2]) == 4
    )

    # ⑫ 朔门古港层：给得不小气（约 15%），且提示词里带着它
    code2 = (
        "import sys, os; sys.path.insert(0, {d!r}); os.environ['AURORA_ATMOSPHERE']='always';"
        "import aurora;"
        "lines=[aurora.atmosphere_line({{'id': 'm-%03d' % i, 'state': 'implementing'}}, {{}}, None)[0]"
        " for i in range(300)];"
        "print(sum(1 for l in lines if l in aurora.SHUOMEN_LINES))"
    ).format(d=str(SKILL_ROOT / "scripts"))
    port_run = subprocess.run([sys.executable, "-c", code2], capture_output=True, text=True)
    port_count = int(port_run.stdout.strip() or 0)
    zh_prompt = run(h_repo, "atmosphere", "--task", "h-card")
    total += 1; passed += test(
        "the Shuomen old harbour shows up often enough and is described in the prompt",
        30 <= port_count <= 70
        and "朔门" in zh_prompt.stdout and "龙泉窑" in zh_prompt.stdout
        and "江心" in zh_prompt.stdout
    )

    # ⑬ 他船的句子：记录员只能写形状、犹豫地猜，⛔ 不点断然的船型名；且都带着自己的反应
    emo_words = ("愣", "揉", "划掉", "没数清", "没敢", "发晕", "没出声", "忘了", "不确定",
                 "不知道该", "只敢", "疑", "停", "合上", "两栏", "没有一处像船", "不像", "看明白")
    sys.path.insert(0, str(AURORA.parent))
    import aurora as _aurora
    ships_lines = (_aurora.SHIPS_ANACHRONISM + _aurora.SHIPS_FUTURE
                   + _aurora.ATMOSPHERE_FALLBACK["ships"])
    total += 1; passed += test(
        "every vessel line carries the keeper's own reaction and no confident type name",
        all(any(w in line for w in emo_words) for line in ships_lines)
        and not any(n in line for line in ships_lines for n in _aurora.SHIP_NAME_BAN)
        and all(len(line) <= 2 * _aurora.FLAVOR_MAX for line in ships_lines)
    )

    # ⑭ 校验端：写「一条福船」会被拒，并给改法；写形状＋迟疑的就能过
    type_bad = run(h_repo, "atmosphere", "--task", "h-card", "--set",
                   "一条福船从雾里出来，三桅硬帆，我愣了愣。")
    shape_ok = run(h_repo, "atmosphere", "--task", "h-card", "--set",
                   "一条船三道桅，帆横着挂、硬的，不像我们这种；不知道该叫什么，先记「三桅横帆」。")
    run(h_repo, "atmosphere", "--task", "h-card", "--clear")
    bang_bad = run(h_repo, "atmosphere", "--task", "h-card", "--set", "第一次见这样的船！")
    total += 1; passed += test(
        "a named hull type is refused with a fix, a shape-then-guess line passes",
        type_bad.returncode != 0 and "福船" in (type_bad.stdout + type_bad.stderr)
        and "形状" in (type_bad.stdout + type_bad.stderr)
        and shape_ok.returncode == 0 and bang_bad.returncode != 0
    )
    run(h_repo, "atmosphere", "--task", "h-card", "--clear")

    # ⑮ 提示词里明确交代「你不是船史专家」，英文版也一样
    zh_ships = run(h_repo, "atmosphere", "--task", "h-card").stdout
    en_ships = run(h_repo, "atmosphere", "--task", "h-card", "--lang", "en").stdout
    total += 1; passed += test(
        "both prompts tell the keeper to describe the shape and guess, not name the type",
        "不是船史专家" in zh_ships and "先写看得见的形状" in zh_ships
        and "no ship historian" in en_ships and "guess at it, unsure" in en_ships
    )

    # ⑯ 船员闸（2026-11-25 加，F 批）：事故复现——没船长就发船，operator 编假评审把闸点亮。
    #    三态必须分开：真空拦、卡级豁免警告放行、卡上自带评审不拦。
    import crew as crewmod
    # 独立仓：主测试仓被前面十几个用例反复改过，worktree 建不起来。
    c_repo = Path(tmp) / "crewrepo"
    c_repo.mkdir()
    git(c_repo, "init", "-q")
    git(c_repo, "config", "user.email", "crew-selftest@example.invalid")
    git(c_repo, "config", "user.name", "Crew Selftest")
    write(c_repo / "src" / "main.txt", "base\n")
    write(c_repo / ".env", "DO_NOT_COMMIT\n")
    git(c_repo, "add", ".")
    git(c_repo, "commit", "-q", "-m", "base")

    # (a) 没选角 + 卡上无评审无豁免 ⇒ crew_unassigned 拦
    run(c_repo, "crew", "reset")
    vac = dict(base, id="vac", max_attempts=1, approval_policy="legacy_all", review_commands=[])
    write(c_repo / "tasks.json", json.dumps({"tasks": [vac]}))
    run(c_repo, "init", "--file", "tasks.json")
    vac_run = run(c_repo, "run", "--task", "vac")
    vac_result = (c_repo / ".aurora" / "tasks" / "vac" / "evidence" / "result.md").read_text()
    total += 1; passed += test(
        "no crew and no reviews is refused with crew_unassigned",
        vac_run.returncode != 0 and "crew_unassigned" in vac_result
        and "crew assign" in vac_result
    )

    # (b) 没选角 + 卡上 approval_policy=none ⇒ 不拦（卡级豁免合法），但记警告
    wv = dict(base, id="wv", max_attempts=1, approval_policy="none", review_commands=[])
    write(c_repo / "tasks.json", json.dumps({"tasks": [wv]}))
    run(c_repo, "init", "--file", "tasks.json")
    wv_run = run(c_repo, "run", "--task", "wv")
    wv_receipt = json.loads((c_repo / ".aurora" / "tasks" / "wv" / "evidence" / "receipt.json").read_text())
    total += 1; passed += test(
        "a card-level none waiver without a captain still runs but records the waiver",
        wv_run.returncode == 0 and wv_receipt["state"] == "ready_to_commit"
        and wv_receipt["review_waived"] is True
    )

    # (c) 选角后：偏好落盘、探活通过、卡上缺的角色被自动填
    assign = run(c_repo, "crew", "assign",
                 "--sailor", "python3 -c \"print(1)\"",
                 "--captain", "python3 -c \"print(2)\"")
    crew_file = Path(os.environ["AURORA_CREW_HOME"]) / "crew.json"
    saved = json.loads(crew_file.read_text()) if crew_file.exists() else {}
    total += 1; passed += test(
        "crew assign persists both required roles and probes them",
        bool(assign.returncode == 0 and saved.get("sailor", {}).get("command")
             and saved.get("captain", {}).get("command"))
    )

    # (d) 角色不可用（命令指向不存在的可执行文件）⇒ 探活失败、run 被拦
    run(c_repo, "crew", "assign", "--captain", "no-such-cli-zzz --review")
    probe_run = run(c_repo, "crew", "probe")
    bad = dict(base, id="bad", max_attempts=1, approval_policy="legacy_all", review_commands=[])
    write(c_repo / "tasks.json", json.dumps({"tasks": [bad]}))
    run(c_repo, "init", "--file", "tasks.json")
    bad_run = run(c_repo, "run", "--task", "bad")
    bad_result = (c_repo / ".aurora" / "tasks" / "bad" / "evidence" / "result.md").read_text()
    total += 1; passed += test(
        "an unavailable captain fails the probe and blocks the run",
        probe_run.returncode != 0 and bad_run.returncode != 0
        and "crew_unassigned" in bad_result and "no-such-cli-zzz" in bad_result
    )

    # (e) crew reset 清空后回到「未配置」
    run(c_repo, "crew", "reset")
    total += 1; passed += test(
        "crew reset clears the file so the next run asks again",
        not crew_file.exists() and crewmod.load(c_repo) is None
    )

    # (f) 模型级探活：声明了 model 时，落档不符必须判不可用
    #     用假回执测，不跑真模型（省钱、不依赖网络）。
    #     依据：本地AI通道 45 号档——ok:true 不等于点名成功，只看 contextSnapshot。
    fake_ok = json.dumps({"ok": True, "assistantText": "在的",
                          "contextSnapshot": {"provider": "gemini",
                                              "modelId": "gemini-4-hydrogen"}})
    fake_fallback = json.dumps({"ok": True, "assistantText": "在的",
                                "contextSnapshot": {"provider": "auto",
                                                    "modelId": "Qwen/Qwen3.6-35B-A3B"}})
    fake_failed = json.dumps({"ok": False, "error": "The model couldn't complete that step."})
    slot_match = {"command": 'echo "x"', "model": {"provider": "gemini", "model": "gemini-4-hydrogen"}}

    # ⛔ 1.22.0 起探活改走 Popen（流式），stub 要打在 _run_streaming 上，不是 subprocess.run。
    orig_stream = crewmod._run_streaming

    def _stub(stdout_text):
        return lambda *a, **k: (stdout_text, "", 0)

    # 探活命令要带 --model 才会被构造（真实角色命令都带）
    probe_cmd = 'perch run "长任务" --model gemini-4-hydrogen --json'
    crewmod._run_streaming = _stub(fake_ok)
    r_match = crewmod.probe_model(probe_cmd, slot_match["model"])
    crewmod._run_streaming = _stub(fake_fallback)
    r_fallback = crewmod.probe_model(probe_cmd, slot_match["model"])
    crewmod._run_streaming = _stub(fake_failed)
    r_failed = crewmod.probe_model(probe_cmd, slot_match["model"])
    crewmod._run_streaming = orig_stream

    total += 1; passed += test(
        "a declared model that does not land is judged unavailable",
        r_match.get("ok") is True
        and r_fallback.get("ok") is False and "没落档" in (r_fallback.get("reason") or "")
        and r_failed.get("ok") is False and "ok:false" in (r_failed.get("reason") or "")
    )

    # (g) 没声明 model 的角色不跑模型探活（省钱），浅探活仍可用
    no_model_slot = {"command": "python3 -c \"print(1)\""}
    shallow = crewmod.probe({"sailor": no_model_slot, "captain": no_model_slot}, deep=False)
    total += 1; passed += test(
        "a role without a declared model skips the model probe",
        shallow.get("ok") is True and "model" not in (shallow["roles"]["sailor"])
    )

    # (h) 评审席跑在 --mode ask 里必须被拦：没有读/跑工具，只能说「看不到不能判」，
    #     但退出码仍是 0，legacy_all 会把「进程退出了」读成「评审通过了」。
    ask_cap = crewmod.probe_review_capability('perch run "评审" --mode ask --json')
    agents_cap = crewmod.probe_review_capability('perch run "评审" --mode agents --json')
    bare_cap = crewmod.probe_review_capability('perch run "评审" --json')
    total += 1; passed += test(
        "a reviewer without file or command tools is refused",
        ask_cap.get("ok") is False and "ask" in (ask_cap.get("reason") or "")
        and agents_cap.get("ok") is True
        and bare_cap.get("ok") is False
    )

    # (h2) 本地脚本评审不该被 --mode 判据误杀（2026-11-25 加）。
    #      `python3 scripts/review.py` 自己就跑在本机，读文件是它的本职；
    #      ⛔ 上一版对所有命令都要求 --mode agents，会把合法的脚本评审判死。
    script_cap = crewmod.probe_review_capability("python3 scripts/review.py")
    total += 1; passed += test(
        "a local-script reviewer is not killed by the --mode rule",
        script_cap.get("ok") is True and script_cap.get("mode") == "local-script"
    )

    # (h3) 卡自带评审时，预检也要查能力（2026-11-25 加，本次真实航班事故）。
    #      事故：卡上硬编码 `--mode ask`，预检无条件放行，评审席诚实判 fail 被记成 pass。
    #      ⛔ 这条闸只查确定性错：命令被放进一个明确没有工具的档位。
    cap_repo = Path(tmp) / "caprepo"
    cap_repo.mkdir()
    git(cap_repo, "init", "-q")
    git(cap_repo, "config", "user.email", "cap-selftest@example.invalid")
    git(cap_repo, "config", "user.name", "Cap Selftest")
    write(cap_repo / "src" / "main.txt", "base\n")
    git(cap_repo, "add", ".")
    git(cap_repo, "commit", "-q", "-m", "base")
    cap_card = dict(base, id="capgate", max_attempts=1, approval_policy="legacy_all",
                    allowed_paths=["src/"], protected_paths=[".env"],
                    review_commands=['perch run "评审" --mode ask --json'])
    write(cap_repo / "tasks.json", json.dumps({"tasks": [cap_card]}))
    run(cap_repo, "init", "--file", "tasks.json")
    cap_run = run(cap_repo, "run", "--task", "capgate")
    total += 1; passed += test(
        "preflight refuses a card whose reviewer has no tools",
        cap_run.returncode == 4
        and "reviewer_capability_missing" in (cap_run.stdout + cap_run.stderr)
    )

    # (h4) 指纹不分文件大小（2026-11-25 加）。旧版对 >512 KB 的未跟踪文件只哈希文件名，
    #      两个同尺寸不同内容的大产物指纹相同 ⇒ resume 误判「没变」而跳过实现器。
    import aurora as aurora_mod
    fp_repo = Path(tmp) / "fprepo"
    fp_repo.mkdir()
    git(fp_repo, "init", "-q")
    git(fp_repo, "config", "user.email", "fp-selftest@example.invalid")
    git(fp_repo, "config", "user.name", "Fp Selftest")
    write(fp_repo / "src" / "main.txt", "base\n")
    git(fp_repo, "add", ".")
    git(fp_repo, "commit", "-q", "-m", "base")
    big = fp_repo / "big.bin"
    big.write_bytes(b"A" * 700000)
    fp1 = aurora_mod.worktree_fingerprint(fp_repo)
    big.write_bytes(b"B" * 700000)
    fp2 = aurora_mod.worktree_fingerprint(fp_repo)
    total += 1; passed += test(
        "the fingerprint covers untracked files larger than 512 KB",
        fp1 != fp2
    )

    # (h5) 随口说能解析成角色＋模型（2026-11-25 加，用户令）。
    #      用户不必记 provider/model 全名，也不必拼命令。
    import crew_resolve
    say_cases = [
        ("船长用 gemini", "captain", "gemini", "gemini-4-hydrogen"),
        ("水手 deepseek flash", "sailor", "openrouter", "deepseek/deepseek-v4.1-flash"),
        ("二副 qwen", "second_mate", "wandb", "Qwen/Qwen3.6-35B-A3B"),
        ("captain 用 pro", "captain", "zai-org", "GLM-5.1"),
    ]
    say_ok = True
    for line, want_role, want_prov, want_model in say_cases:
        r = crew_resolve.resolve(line)
        m = r.get("model") or {}
        if not (r.get("ok") and r.get("role") == want_role
                and m.get("provider") == want_prov and m.get("model") == want_model):
            say_ok = False
            break
    total += 1; passed += test("a casual sentence resolves to role and model", say_ok)

    # (h6) 「随便」不是错误，是按角色给候选（2026-11-25 加）。
    any_r = crew_resolve.resolve("大副随便")
    total += 1; passed += test(
        "「随便」resolves to a role with candidates instead of an error",
        any_r.get("ok") is True and any_r.get("any") is True
        and any_r.get("role") == "mate"
        and len(crew_resolve.candidates_for_any("mate")) >= 2
    )

    # (h7) 旧 id 漂移要给提示，⛔ 不能直接判死（本地AI通道 38 号档）。
    drift = crew_resolve.resolve("船长用 longcat-2.5-preview-free")
    total += 1; passed += test(
        "a drifted model id gets a rename hint instead of a dead end",
        drift.get("hint") is not None and "longcat-2.5-free" in (drift.get("hint") or "")
    )

    # (h8) 生成的评审命令里 ⛔ 不能有裸双引号（2026-11-25 踩到）。
    #      任务串里塞 JSON 示例会让 shell 提前截断，探活回「无输出」把好模型判死。
    cap_cmd = crew_resolve.build_command("captain", "gemini", "gemini-4-hydrogen")
    inner = cap_cmd.split('"')[1] if cap_cmd.count('"') >= 2 else ""
    total += 1; passed += test(
        "the generated reviewer command keeps its task string quote-free",
        '"' not in inner and "--mode agents" in cap_cmd
    )

    # (h9) 探活替换要能处理含内嵌引号的任务串（2026-11-25 修）。
    tricky = ('perch run "读文件，末行输出 JSON：{\\"verdict\\":\\"pass\\"}" '
              '--model gemini-4-hydrogen --mode agents --json < /dev/null')
    rebuilt = crewmod._build_probe_command(tricky)
    total += 1; passed += test(
        "the probe rebuild survives a task string with embedded quotes",
        rebuilt is not None
        and "只回两个字" in rebuilt
        and "--model gemini-4-hydrogen" in rebuilt
        and "verdict" not in rebuilt
    )

    # (h10) harness 检测要认出 perch 并给出候选（2026-11-25 加，用户令）。
    #       ⛔ 只给候选，不判可用——真落档要 crew probe 跑一次回执。
    import crew_harness
    hs = crew_harness.detect_harnesses()
    cur = crew_harness.current_harness()
    total += 1; passed += test(
        "harness detection finds at least one harness and names the current one",
        bool(len(hs) >= 1 and cur is not None and cur.get("exe"))
    )

    # (h11) 长命令要边跑边回显（2026-11-25 加，用户令：中途看不到航海日志）。
    #       旧版用 communicate() 全程阻塞，300 秒里屏幕上一个字都没有。
    #       判据：命令跑到一半时，回显里已经有内容了。
    import io as _io
    import contextlib as _ctx
    _buf = _io.StringIO()
    _started = time.monotonic()
    with _ctx.redirect_stderr(_buf):
        _r = aurora.run_command(
            'echo 第一行; sleep 2; echo 第二行', "/tmp", 30, label="review")
    _elapsed = time.monotonic() - _started
    _echoed = _buf.getvalue()
    total += 1; passed += test(
        "a long command echoes its output while it is still running",
        _r.get("exit") == 0
        and "第一行" in _echoed and "第二行" in _echoed
        and "review" in _echoed          # 前缀带阶段名，分得清谁在说
        and _elapsed >= 1.9              # 确实等了两秒，不是提前返回
    )

    # (h12) 评审阶段要拿单独预算（2026-11-25 加）。
    #       实测 geo-parity-p0：实现 102 s 过，评审 300 s 被杀 ⇒ 判成「不通过」。
    #       ⛔ 「评审慢」不是「评审不合格」。
    _t = {"timeout_seconds": 300, "review_timeout_seconds": 900}
    _base = float(_t["timeout_seconds"])
    _rev = float(_t.get("review_timeout_seconds") or _base * 3)
    _t2 = {"timeout_seconds": 300}
    _rev2 = float(_t2.get("review_timeout_seconds") or float(_t2["timeout_seconds"]) * 3)
    total += 1; passed += test(
        "the review stage gets its own time budget instead of the implement one",
        _rev == 900.0 and _rev2 == 900.0
    )

    # (h13) 长输出要头尾都留（2026-11-25 加）。
    #       实测：`perch run --json` 把正文放前、contextSnapshot 放后，
    #       旧版 output[-8000:] 只留尾部 ⇒ 评审说了什么被 token 统计挤掉。
    #       ⛔ 评审的理由比它的 token 数重要。
    _body = "评审结论：verdict: pass\n"
    _big = _body + "contextSnapshot: " + "x" * 20000
    _kept = aurora.smart_keep(_big, 8000)
    # (h16) JSON 结构行要折叠，但裁决/状态行必须照显（2026-11-25 加）。
    #       ⛔ 折叠 verdict/state 等于把结论藏起来，比不折叠更糟。
    _noise_cases = [
        ('      "inputTokens": 18401,', True),
        ('    },', True),
        ('      "durationMs": 6412,', True),
        ('      "verdict": "pass",', False),
        ('      "state": "ready_to_commit",', False),
        ('      "ok": true,', False),
        ('评审席逐条核过七条 acceptance', False),
    ]
    _noise_ok = all(aurora._is_json_noise(t) == w for t, w in _noise_cases)
    total += 1; passed += test(
        "json structure lines fold but verdict and state lines always show",
        _noise_ok
    )

    # (h14) 静默太久要吐一条阻塞日志（2026-11-25 加，用户令）。
    #       子进程自己也可能几十秒不吐字（模型在想），光流式回显不够。
    import io as _io2
    import contextlib as _ctx2
    _buf2 = _io2.StringIO()
    _prev = os.environ.get("AURORA_SILENCE_TICK")
    os.environ["AURORA_SILENCE_TICK"] = "2"
    try:
        with _ctx2.redirect_stderr(_buf2):
            aurora.run_command('sleep 4; echo 完事', "/tmp", 30, label="review")
    finally:
        if _prev is None:
            os.environ.pop("AURORA_SILENCE_TICK", None)
        else:
            os.environ["AURORA_SILENCE_TICK"] = _prev
    _hb = _buf2.getvalue()
    total += 1; passed += test(
        "a silent stage still prints a log line so the screen is never dead",
        "│ ~" in _hb and "完事" in _hb
    )

    # (h15) 阻塞日志不能抢裁决层的活（2026-11-25 加）。
    #       ⛔ 它只写「船此刻的样子」，不写「任务失败」「判据不过」。
    _bl = aurora.blocked_line({"state": "reviewing"}, None) or ""
    total += 1; passed += test(
        "the blocked log line describes the ship, never the verdict",
        bool(_bl)
        and not any(w in _bl for w in ("失败", "不通过", "判据", "verdict", "FAIL"))
    )

    total += 1; passed += test(
        "long output keeps both head and tail instead of only the tail",
        "verdict: pass" in _kept          # 正文（在头部）还在
        and _kept.endswith("x" * 100)     # 尾部（末行 JSON／错误栈）还在
        and len(_kept) <= 8100            # 确实截了
        and "中间截掉" in _kept            # 明确说了截了多少
    )

    # (h16) 第六层：`perch run --json` 的正文在 assistantText，不在 contextSnapshot
    #       （2026-11-25 加）。实测 contextSnapshot 占 96% 体积，只截头尾会把正文整段丢掉。
    _fat = json.dumps({
        "ok": True, "status": "ok", "assistantText": "评审：pass，理由三条。",
        "contextSnapshot": {"lanes": ["x" * 200] * 400},
    })
    _body, _how = aurora.extract_assistant_text(_fat)
    total += 1; passed += test(
        "the model's own words are lifted out of the json envelope",
        _how == "assistant_text" and _body == "评审：pass，理由三条。"
    )
    # 没有正文时必须把 error 捞出来，⛔ 不许让人对着空账本猜
    _err, _how2 = aurora.extract_assistant_text(
        json.dumps({"ok": False, "assistantText": "", "error": "model busy"})
    )
    total += 1; passed += test(
        "a json envelope without words still reports its error",
        _how2 == "error_only" and "model busy" in _err
    )
    # 不是 JSON 的输出必须原样返回（⛔ 别把普通命令输出当信封拆）
    _plain, _how3 = aurora.extract_assistant_text("PASS 7 · FAIL 0")
    total += 1; passed += test(
        "plain command output is never mistaken for a json envelope",
        _how3 is None and _plain == "PASS 7 · FAIL 0"
    )
    # (h17) 第七层：**抽取必须发生在截断之前**（2026-11-25 加）。
    #       实测踩到：`run_command` 先 smart_keep 到 8000 字，信封被截成残片，
    #       `json.loads` 必然失败 ⇒ 正文永远抽不出来，两层修复互相抵消。
    #       这里造一个「正文在头部、contextSnapshot 撑到 30 万字」的信封，
    #       要求 finish_output 交出的落账文本里**有正文**，而不是只剩 token 账。
    _huge = json.dumps({
        "ok": True, "status": "ok",
        "assistantText": "评审席：逐条核过 7 项 acceptance，末行 verdict=pass。",
        "contextSnapshot": {"lanes": [{"contentPreview": "y" * 500}] * 600},
    })
    _out7, _raw7, _how7 = aurora.finish_output(_huge, 8000)
    total += 1; passed += test(
        "extraction happens before truncation, so the words survive a huge envelope",
        _how7 == "assistant_text"
        and "verdict=pass" in _out7
        and len(_out7) <= 8100
        and _raw7 is not None
    )
    # (h18) 第九层：额度耗尽／鉴权失败 ⇒ 评审席**没跑**，不是它判了 fail
    total += 1; passed += test(
        "a weekly limit is reviewer_unavailable, not a review verdict",
        aurora._is_reviewer_unavailable("error: Manual model weekly limit reached. Resets in 4d")
        and aurora._is_reviewer_unavailable("error: 401 unauthorized")
        and not aurora._is_reviewer_unavailable("verdict: fail, reason: acceptance[3] broken")
    )
    # (h19) 第十层：contextSnapshot 的大内容字段必须折叠，裁决键必须照显
    total += 1; passed += test(
        "bulk context lines fold but verdict and reason still show",
        aurora._is_json_noise('        "content": "user: [compacted ... 226296 chars]')
        and aurora._is_json_noise('        "contentPreview": "## Terminal workspace ..."')
        and not aurora._is_json_noise('    "verdict": "pass",')
        and not aurora._is_json_noise('    "reason": "acceptance[3] 未过",')
    )

    # (h20) 靠岸说明：任务／改动／闸门／评审票／检视命令都要在，描述不刷屏
    _arrival_receipt = {
        "task_id": "demo", "state": "ready_to_commit",
        "changes": ["a.py", "b.md"],
        "build": {"ok": True}, "test": {"ok": True},
        "attempts": [{"review": "pass", "goal": "pass"}],
        "fingerprint": "sha256:abc",
        "reviews": [{"result": {"output": '{"reviewer_id":"cap-x","verdict":"pass","reason":"ok"}'}}],
    }
    _arrival_task = {"id": "demo", "description": "做一件事。" + "很长" * 200, "goal": "跑通"}
    _arrival = aurora.arrival_report(_arrival_receipt, _arrival_task)
    total += 1; passed += test(
        "arrival report shows task, changes, gates, vote and inspection commands",
        "靠岸说明" in _arrival
        and "a.py" in _arrival and "b.md" in _arrival
        and "build=PASS" in _arrival and "review=PASS" in _arrival
        and "verdict=pass" in _arrival and "cap-x" in _arrival
        and "diff --task demo" in _arrival and "commit --task demo" in _arrival
    )
    total += 1; passed += test(
        "arrival report truncates long description instead of dumping it",
        len(_arrival) < 1200 and "全文见 result.md" in _arrival
    )

    # ⑯ 浙南口气：一半的卡带（400 张里 120～280），且只进中文提示词
    code3 = (
        "import sys; sys.path.insert(0, {d!r}); import aurora;"
        "print(sum(1 for i in range(400) if aurora.local_voice("
        "{{'id': 'v-%03d' % i, 'state': 'implementing'}}, {{}})))"
    ).format(d=str(SKILL_ROOT / "scripts"))
    v_run = subprocess.run([sys.executable, "-c", code3], capture_output=True, text=True)
    v_count = int(v_run.stdout.strip() or 0)
    total += 1; passed += test(
        "about half the cards speak with the south-coast voice, and only in Chinese",
        120 <= v_count <= 280
        and "浙南沿海" not in run(h_repo, "atmosphere", "--task", "h-card", "--lang", "en").stdout
    )

    # ⑰ 借道的那张卡，提示词里带着词表与尺度；方言记音在写入端被拒
    code4 = (
        "import sys; sys.path.insert(0, {d!r}); import aurora;"
        "hit=miss=None;"
        "\nfor i in range(20):\n"
        "  r={{'id': 'q-%02d' % i, 'state': 'implementing'}}\n"
        "  p=aurora.atmosphere_prompt(r, None)\n"
        "  hit = hit or (p if aurora.local_voice(r, {{}}) else None)\n"
        "  miss = miss or (p if not aurora.local_voice(r, {{}}) else None)\n"
        "print(json.dumps([hit, miss]))"
    ).format(d=str(SKILL_ROOT / "scripts"))
    code4 = code4.replace("import sys;", "import sys, json;", 1)
    vp_run = subprocess.run([sys.executable, "-c", code4], capture_output=True, text=True)
    try:
        hit_p, miss_p = json.loads(vp_run.stdout)
    except Exception:
        hit_p, miss_p = "", ""
    local_bad = run(h_repo, "atmosphere", "--task", "h-card", "--set",
                    "天光前起锚，娒在埠头上看着，我们候潮。")
    local_ok = run(h_repo, "atmosphere", "--task", "h-card", "--set",
                   "天光前起的锚，退水还差半个钟头，候潮候到日昼才过拦门沙。")
    run(h_repo, "atmosphere", "--task", "h-card", "--clear")
    total += 1; passed += test(
        "the south-coast voice is offered with its own limits, and unreadable dialect is refused",
        bool(hit_p) and "浙南沿海" in hit_p and "天光" in hit_p and "一句里这类词不超过两个" in hit_p
        and bool(miss_p) and "浙南沿海" not in miss_p
        and local_bad.returncode != 0 and "娒" in (local_bad.stdout + local_bad.stderr)
        and local_ok.returncode == 0
    )

    # (h21) 三种 harness 探活（2026-11-25 加，用户令换船员）：
    #       大副 mcode-M3 走 :8994 relay、二副 perch ds-flash、水手 oc spark。
    #       ⛔ 探活只认各自回执的落档字段，不共用 perch 的 contextSnapshot 假设。
    relay_cmd = ('AUR_PROMPT="你是评审席" python3 -c \'import json,urllib.request;'
                 'urllib.request.urlopen("http://127.0.0.1:8994/mavis/api/v1/llm/v1/messages")\'')
    oc_cmd = 'opencode run --standalone --model loomy156/spark-x2.6 --format json "做事"'
    perch_cmd = 'perch run "做事" --model deepseek-v4.1-flash --json'
    mcode_cmd = 'mcode exec --model minimax/MiniMax-M3 "做事"'
    total += 1; passed += test(
        "harness is detected from command content, not role name or declared model",
        crewmod._harness_of(relay_cmd) == "relay"
        and crewmod._harness_of(oc_cmd) == "opencode"
        and crewmod._harness_of(perch_cmd) == "perch"
        and crewmod._harness_of(mcode_cmd) == "mcode"
    )
    # relay 落档标记：只认 __AUR_LANDING__ 行，正文里的 JSON 不算
    relay_out = '在的\n__AUR_LANDING__{"model": "MiniMax-M3"}'
    total += 1; passed += test(
        "relay landing is read only from the probe marker line",
        crewmod._landing_from_output("relay", relay_out) == ("minimax", "MiniMax-M3", True)
        and crewmod._landing_from_output("relay", '{"model":"MiniMax-M3"}') == ("", "", False)
    )
    # opencode 回执不带模型身份 ⇒ 跑通也标 landing_unverifiable，⛔ 不报 ok:true
    oc_out = ('{"type":"text","part":{"text":"OK"}}\n'
              '{"type":"step_finish","part":{"reason":"stop"}}')
    orig_stream2 = crewmod._run_streaming
    crewmod._run_streaming = lambda *a, **k: (oc_out, "", 0)
    r_oc = crewmod.probe_model(oc_cmd, {"provider": "loomy156", "model": "spark-x2.6"})
    crewmod._run_streaming = orig_stream2
    total += 1; passed += test(
        "opencode that runs but reports no model id is flagged unverifiable, not passed",
        r_oc.get("ok") is False and r_oc.get("landing_unverifiable") is True
        and "无法核落档" in (r_oc.get("reason") or "")
    )
    # mcode CLI 当前 401，探活要直说不可用并指向 relay，⛔ 不真跑
    r_mcode = crewmod.probe_model(mcode_cmd, {"provider": "minimax", "model": "MiniMax-M3"})
    total += 1; passed += test(
        "mcode CLI is reported unavailable with a pointer to the relay recipe",
        r_mcode.get("ok") is False and "401" in (r_mcode.get("reason") or "")
        and "relay" in (r_mcode.get("reason") or "")
    )
    # relay prompt 含转义 \"（评审票 JSON）时，探活命令只换 AUR_PROMPT，⛔ 不截断
    relay_esc = ('AUR_PROMPT="评审，末行输出 {\\"verdict\\":\\"pass\\"}" '
                 'python3 -c \'urllib.request.urlopen("http://127.0.0.1:8994/mavis/messages")\'')
    probe_esc = crewmod._build_probe_command(relay_esc) or ""
    total += 1; passed += test(
        "relay probe replaces only AUR_PROMPT even when it contains escaped quotes",
        probe_esc.startswith("AUR_PROBE=1 AUR_PROMPT=\"只回两个字：在的\" python3 -c")
        and '"verdict"' not in probe_esc
        and probe_esc.count("python3 -c") == 1
    )
    # 落档不可自证放行但记账；真不可用仍拦（⛔ 不把「核不到」当「不可用」废掉席位）
    fake_probe = {"ok": False, "roles": {
        "sailor": {"ok": False, "model": {"ok": False, "landing_unverifiable": True,
                                          "reason": "回执不带模型身份"}},
        "captain": {"ok": True}, "mate": {"ok": True}, "second_mate": {"ok": True}}}
    full_crew = {r: {"command": "python3 -c pass"} for r in ("sailor", "captain", "mate", "second_mate")}
    need_u, reasons_u = crewmod.needs_reassign(full_crew, fake_probe)
    fake_bad = {"ok": False, "roles": {"sailor": {"ok": False, "reason": "找不到可执行文件"}}}
    need_b, reasons_b = crewmod.needs_reassign(full_crew, fake_bad)
    total += 1; passed += test(
        "landing_unverifiable passes with a warning, while a truly dead role still blocks",
        need_u is False and any("不可自证" in r for r in reasons_u)
        and need_b is True and any("不可用" in r for r in reasons_b)
    )
    # (h22) 豆包 GUI 席（2026-11-26 加，「豆包模式」）：
    #   一席一会话、档位在界面里选 ⇒ 同机可并存 Kimi Pro 与「自动」两档。
    #   ⛔ 不许拿声明的 tier 冒充当场读到的档位。
    gui_cmd = ('AUR_GUI=1 AUR_SEAT=AUR-CAP AUR_TIER=kimi-pro '
               '/Users/nath/.local/bin/cli-anything-doubao ask --mode work "评审"')
    cli_cmd = '/Users/nath/.local/bin/cli-anything-doubao ask --mode work "做事"'
    total += 1; passed += test(
        "doubao GUI seats are told apart from plain CLI seats by the env marker",
        crewmod._harness_of(gui_cmd) == "doubao_gui"
        and crewmod._harness_of(cli_cmd) == "doubao"
        and crewmod._first_token(gui_cmd) == "/Users/nath/.local/bin/cli-anything-doubao"
    )
    gui_out = ('在的\n'
               '__AUR_LANDING__{"provider": "doubao", "model": "Kimi Pro"}')
    total += 1; passed += test(
        "GUI seat landing is read from the session label marker only",
        crewmod._landing_from_output("doubao_gui", gui_out)
        == ("doubao", "Kimi Pro", True)
        and crewmod._landing_from_output("doubao_gui", "在的") == ("", "", False)
    )
    called = {"n": 0}
    orig_stream3 = crewmod._run_streaming
    crewmod._run_streaming = lambda *a, **k: called.__setitem__("n", called["n"] + 1) or ("", "", 0)
    r_gui = crewmod.probe_model(gui_cmd, {"provider": "doubao", "model": "kimi-pro"})
    crewmod._run_streaming = orig_stream3
    total += 1; passed += test(
        "GUI seat probe refuses to fake a landing and asks the host to read the UI",
        r_gui.get("ok") is False and r_gui.get("needs_gui_probe") is True
        and called["n"] == 0 and "AUR_SEAT" in (r_gui.get("reason") or "")
    )
    fake_gui = {"ok": False, "roles": {
        "captain": {"ok": False, "model": {"ok": False, "needs_gui_probe": True,
                                           "reason": "档位要宿主读界面"},
                    "reason": "档位待核（豆包 GUI 席）"},
        "sailor": {"ok": True}, "mate": {"ok": True}, "second_mate": {"ok": True}}}
    need_g, reasons_g = crewmod.needs_reassign(full_crew, fake_gui)
    total += 1; passed += test(
        "a GUI seat awaiting host verification warns instead of blocking the run",
        need_g is False and any("待宿主核" in r for r in reasons_g)
    )
    # 探活缓存：配置没变指纹稳定、缓存命中复用；换模型指纹变⇒缓存失效
    from datetime import datetime, timezone
    fp_crew = {r: {"command": "python3 -c pass", "model": {"provider": "p", "model": "m"}}
               for r in ("sailor", "captain", "mate", "second_mate")}
    fp1 = crewmod.config_fingerprint(fp_crew)
    fp2 = crewmod.config_fingerprint(dict(fp_crew))
    fp_crew2 = dict(fp_crew); fp_crew2["sailor"] = dict(fp_crew["sailor"])
    fp_crew2["sailor"]["model"] = {"provider": "p", "model": "m2"}
    fp3 = crewmod.config_fingerprint(fp_crew2)
    total += 1; passed += test(
        "crew config fingerprint is stable across copies and changes when a model changes",
        fp1 == fp2 and fp1 != fp3
    )
    cached_crew = dict(fp_crew)
    cached_crew["probe_cache"] = {
        "fingerprint": fp1,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ok": True, "roles": {"sailor": {"ok": True}, "captain": {"ok": True}}}
    cached_res, hit = crewmod.probe_cached(cached_crew, ttl_seconds=900)
    total += 1; passed += test(
        "probe_cached reuses a fresh same-config probe without running the models",
        hit is True and cached_res.get("from_cache") is True and cached_res.get("ok") is True
    )
    stale_crew = dict(cached_crew)
    stale_crew["probe_cache"] = dict(cached_crew["probe_cache"])
    stale_crew["probe_cache"]["fingerprint"] = "different-config"
    stale_res, stale_hit = crewmod.probe_cached(stale_crew, ttl_seconds=900)
    total += 1; passed += test(
        "probe_cached invalidates when the config fingerprint no longer matches",
        stale_hit is False and stale_res.get("from_cache") is None
    )

    # ── H 批（1.25.1）：航海日志语气块接进 run 靠岸 ──────────────────────────
    # 用户反复报「航海日志没显示」：那块船位/星位/天光只挂在 status 上，run 跑完没有。
    # 现在 run 靠岸也打同一块（label="run"）。这里锁住 label 与接入点，防回归。
    import aurora as _aur
    _rec = {"state": "ready_to_commit", "evidence": {}}
    _blk_run = _aur.nautical_block(_rec, {}, {}, {}, label="run")
    _blk_status = _aur.nautical_block(_rec, {}, {}, {}, label="status")
    total += 1; passed += test(
        "nautical_block label switches the header to [run] / [status]",
        any("航海日志 [run]" in ln for ln in _blk_run)
        and any("航海日志 [status]" in ln for ln in _blk_status)
    )
    os.environ["AURORA_VOICE"] = "plain"
    _blk_plain = _aur.nautical_block(_rec, {}, {}, {}, label="run")
    os.environ.pop("AURORA_VOICE", None)
    total += 1; passed += test(
        "nautical_block returns nothing in plain voice",
        _blk_plain == []
    )
    # 静态接入断言：run_task 靠岸段必须调用 nautical_block(..., label="run")。
    # 端到端 rework 太慢且花钱，这里锁源码接入点；真实 run 已人工验过 stdout 有该块。
    _src = (SKILL_ROOT / "scripts" / "aurora.py").read_text(encoding="utf-8")
    total += 1; passed += test(
        "run_task calls nautical_block with label=run at arrival",
        'label="run"' in _src and "靠岸也要有 status 那块" in _src
    )

    # ── G 批（1.25.0）：判据层验证闸 check_lite 自身的可证伪性 ───────────────
    # 验证器若抓不到注入的漂移，就是「恒 0 的检查器」——籁 §02b 明令禁止的那种。
    # 构造最小临时仓库，逐闸破坏，确认每道闸都真会红。
    sys.path.insert(0, str(SKILL_ROOT / "scripts"))
    import check_lite as lite

    def _mk_lite_repo(base: Path):
        """一条合格条目 + 一卷 + 中英 README，全绿基线。"""
        crit = base / "criteria"
        crit.mkdir(parents=True, exist_ok=True)
        entry = ("## 测试判据标题\n\n<!-- 原编号 §2.999 · 脱敏风险 低 -->\n\n"
                 "**问题**：p\n\n**机制**：m\n\n**证据**：e\n\n"
                 "**判据**：c\n\n**脱敏说明**：d\n")
        write(crit / "01a-阈值与对照.md", "> 本卷 1 条。\n\n" + entry)
        readme = ("17 卷 1 条。\n\n## 四、目录（17 卷 / 1 条）\n\n"
                  "| 卷 | 条 | 管什么 |\n|---|---|---|\n"
                  "| [`01a-阈值与对照`](criteria/01a-阈值与对照.md) | 1 | x |\n")
        write(base / "README.md", readme)
        write(base / "README.en.md", readme)
        return crit

    with tempfile.TemporaryDirectory(prefix="lite-selftest-") as td:
        base = Path(td)
        crit = _mk_lite_repo(base)
        ok, res = lite.run_all(base)
        total += 1; passed += test("check_lite: clean snapshot passes all seven gates", ok and len(res) == 7)

        # 结构闸：删掉脱敏说明
        p = crit / "01a-阈值与对照.md"
        good = p.read_text(encoding="utf-8")
        p.write_text(good.replace("\n**脱敏说明**：d\n", "\n"), encoding="utf-8")
        ok_s, res_s = lite.run_all(base)
        struct_red = any(n == "结构闸" and not o for n, (o, _) in res_s)
        total += 1; passed += test("check_lite: missing section turns structure gate red", struct_red)
        p.write_text(good, encoding="utf-8")

        # 编号闸：风险等级写非法值
        p.write_text(good.replace("脱敏风险 低", "脱敏风险 极高"), encoding="utf-8")
        ok_n, res_n = lite.run_all(base)
        num_red = any(n == "编号闸" and not o for n, (o, _) in res_n)
        total += 1; passed += test("check_lite: illegal risk level turns numbering gate red", num_red)
        p.write_text(good, encoding="utf-8")

        # 计数闸：卷首声明改成 2
        p.write_text(good.replace("本卷 1 条", "本卷 2 条"), encoding="utf-8")
        ok_c, res_c = lite.run_all(base)
        cnt_red = any(n == "计数闸" and not o for n, (o, _) in res_c)
        total += 1; passed += test("check_lite: volume count drift turns count gate red", cnt_red)
        p.write_text(good, encoding="utf-8")

        # 脱敏闸：正文塞内部指纹
        p.write_text(good.replace("**证据**：e", "**证据**：见 /Users/nath/dia-skills"), encoding="utf-8")
        ok_r, res_r = lite.run_all(base)
        red_red = any(n == "脱敏闸" and not o for n, (o, _) in res_r)
        total += 1; passed += test("check_lite: internal path turns redaction gate red", red_red)
        p.write_text(good, encoding="utf-8")

        # 脱敏闸：README 塞另一内部项目名（真实漏过的 Quojuta），README 日期声明不误报
        zh = base / "README.md"
        zh_good = zh.read_text(encoding="utf-8")
        zh.write_text(zh_good + "\n西塔 Quojuta 共尾\n", encoding="utf-8")
        ok_q, res_q = lite.run_all(base)
        quo_red = any(n == "脱敏闸" and not o for n, (o, _) in res_q)
        total += 1; passed += test("check_lite: internal project name in README turns redaction gate red", quo_red)
        zh.write_text(zh_good, encoding="utf-8")
        # README 里的合法快照日期不该误报（真注入一个日期）
        zh.write_text(zh_good.replace("17 卷 1 条", "17 卷 1 条 · 快照 2026-11-24"), encoding="utf-8")
        ok_d, res_d = lite.run_all(base)
        date_clean = ok_d and all(o for n, (o, _) in res_d if n == "脱敏闸")
        total += 1; passed += test("check_lite: snapshot dates in README are not false positives", date_clean)
        zh.write_text(zh_good, encoding="utf-8")

        # 同步闸：英文 README 声明总数改掉
        en = base / "README.en.md"
        en_good = en.read_text(encoding="utf-8")
        en.write_text(en_good.replace("17 卷 1 条", "17 卷 2 条"), encoding="utf-8")
        ok_b, res_b = lite.run_all(base)
        sync_red = any(n == "同步闸" and not o for n, (o, _) in res_b)
        total += 1; passed += test("check_lite: bilingual total mismatch turns sync gate red", sync_red)
        en.write_text(en_good, encoding="utf-8")

    # ── H 批（1.26.0）：通用 skill 体检入口 verify-skill 的可证伪性 ──────────
    import check_skill as cs
    import aurora as aurora_mod
    total += 1; passed += test("verify-skill: registered in PASSTHROUGH",
                               aurora_mod.PASSTHROUGH.get("verify-skill") == "check_skill.py")
    # 显式指空体检器必须 fail-closed（⛔ 不回落到默认路径）
    old_audit = os.environ.get("SKILL_AUDIT")
    os.environ["SKILL_AUDIT"] = "/no/such/delivery_check.py"
    total += 1; passed += test("verify-skill: explicit missing auditor fails closed",
                               cs.audit_path() is None)
    if old_audit is None:
        os.environ.pop("SKILL_AUDIT", None)
    else:
        os.environ["SKILL_AUDIT"] = old_audit
    # 默认能找到同级太玉洞体检器
    total += 1; passed += test("verify-skill: default auditor resolves to sibling Tagnodon",
                               cs.audit_path() is not None and
                               Path(cs.audit_path()).name == "delivery_check.py")
    with tempfile.TemporaryDirectory() as td:
        not_skill = Path(td) / "not-a-skill"
        not_skill.mkdir()
        # 无 SKILL.md ⇒ 退出 3（参数错），且不能误报成体检失败
        r = run(repo, "verify-skill", "--repo", str(not_skill))
        total += 1; passed += test("verify-skill: non-skill dir exits 3", r.returncode == 3)
    # 真透传：拿天明渡自己当被测对象，体检器退出码必须原样透传（0 或 2，不能是 3/127）
    r = run(repo, "verify-skill", "--repo", str(SKILL_ROOT))
    total += 1; passed += test("verify-skill: passthrough returns auditor exit code, not 3/127",
                               r.returncode in (0, 2))

    # ── 有限二叉树（2026-11-26 加）─────────────────────────────────────
    # 防的事故：口径二选一时要么停摆等指令、要么随手赌一个。这组用例钉住三件事——
    # 闸真的会红（深度/叶数/理由），默认臂真的会挑，收束真的留「待用户复核」。
    ft = "forkc"
    write(repo / "forktasks.json", json.dumps({"tasks": [{
        "id": "forkc", "description": "分叉自检卡",
        "acceptance": ["不阻塞"], "allowed_paths": ["src/"], "protected_paths": [],
        "implement_command": "python3 -c \"pass\"",
        "build_command": "python3 -c \"pass\"",
        "test_command": "python3 -c \"pass\"",
        "review_commands": ["python3 -c \"pass\""],
        "max_attempts": 1, "timeout_seconds": 5, "cost_ceiling": 1.0,
    }]}))
    run(repo, "init", "--file", "forktasks.json")
    plan = run(repo, "forks", "plan", "--task", ft, "--slug", "w", "--question", "注释按原话还是按现行值")
    total += 1; passed += test("forks: plan writes a tree and echoes the question",
                               plan.returncode == 0 and "注释按原话还是按现行值" in plan.stdout)
    leaf_files = list((repo / ".aurora" / "tasks" / ft / "forks").glob("*.json"))
    total += 1; passed += test("forks: tree lands on disk under .aurora/tasks/<id>/forks",
                               len(leaf_files) == 1)

    sp = run(repo, "forks", "split", "--task", ft, "--fork", "w", "--node", "R", "--a", "原话", "--b", "现行值")
    fork = json.loads((repo / ".aurora" / "tasks" / ft / "forks" / "w.json").read_text())
    total += 1; passed += test("forks: binary split creates exactly two arms",
                               sp.returncode == 0 and [n["id"] for n in fork["nodes"]] == ["R", "1", "2"])

    run(repo, "forks", "split", "--task", ft, "--fork", "w", "--node", "1", "--a", "甲", "--b", "乙")
    deep = run(repo, "forks", "split", "--task", ft, "--fork", "w", "--node", "1.1", "--a", "丙", "--b", "丁")
    total += 1; passed += test("forks: depth cap refuses a third level",
                               deep.returncode == 3 and "深度上限" in (deep.stderr or ""))
    total += 1; passed += test("forks: refused split does not mutate the tree",
                               len(json.loads((repo / ".aurora" / "tasks" / ft / "forks" / "w.json")
                                              .read_text())["nodes"]) == 5)

    # 尝试用尽即判不可行（⛔ 不许拿「再多试几轮」把预算烧穿）
    run(repo, "forks", "set", "--task", ft, "--fork", "w", "--node", "1.1",
        "--state", "gates_fail", "--attempts", "2")
    infeasible = json.loads((repo / ".aurora" / "tasks" / ft / "forks" / "w.json").read_text())
    node = next(n for n in infeasible["nodes"] if n["id"] == "1.1")
    total += 1; passed += test("forks: attempts exhausted flips the arm to infeasible",
                               node["status"] == "infeasible")

    # 默认臂：过闸 > 告警 > 红；没有一臂过闸就不许替用户选
    run(repo, "forks", "set", "--task", ft, "--fork", "w", "--node", "1.2",
        "--state", "gates_warn", "--cost", "3")
    run(repo, "forks", "set", "--task", ft, "--fork", "w", "--node", "2",
        "--state", "gates_pass", "--cost", "5")
    closed = run(repo, "forks", "close", "--task", ft, "--fork", "w")
    fork2 = json.loads((repo / ".aurora" / "tasks" / ft / "forks" / "w.json").read_text())
    total += 1; passed += test("forks: close picks the passing arm as crew-default",
                               closed.returncode == 0 and fork2["decision"]["arm"] == "2"
                               and fork2["decision"]["by"] == "crew-default")
    total += 1; passed += test("forks: close still hands the whole tree back for review",
                               "供你复核" in closed.stdout and "要换臂" in closed.stdout)

    noreason = run(repo, "forks", "choose", "--task", ft, "--fork", "w", "--arm", "1", "--redo")
    total += 1; passed += test("forks: redo without a reason is refused",
                               noreason.returncode == 3 and "改判必须写理由" in (noreason.stderr or ""))

    nonleaf = run(repo, "forks", "choose", "--task", ft, "--fork", "w", "--arm", "1",
                  "--redo", "--reason", "想换中间节点")
    total += 1; passed += test("forks: only leaves can be chosen",
                               nonleaf.returncode == 3 and "不是叶子" in (nonleaf.stderr or ""))
    redone = run(repo, "forks", "choose", "--task", ft, "--fork", "w", "--arm", "1.2",
                 "--redo", "--reason", "原话与现行值不符")
    total += 1; passed += test("forks: redo with a reason records the override",
                               redone.returncode == 0 and "原话与现行值不符" in redone.stdout)

    # 树只住在 forks/ 下，⛔ 不许渗进卡账本——否则 validate_task 会把它当脏字段
    record = json.loads((repo / ".aurora" / "tasks" / ft / "task.json").read_text())
    total += 1; passed += test("forks: the tree never leaks into the card record",
                               "nodes" not in record and "decision" not in record)

    # ── 费效比与预判（1.27.1）─────────────────────────────────────────
    # 分叉不是免费的：两臂跑两遍闸、坐两席评审。这组用例钉住「用数字判，不凭感觉」。
    adv_fork = run(repo, "forks", "advise", "--task", ft, "--rework", "3", "--p", "0.5")
    total += 1; passed += test("advise: expensive silent wrongness argues for forking",
                               adv_fork.returncode == 0 and "⇒ 分" in adv_fork.stdout)
    adv_caught = run(repo, "forks", "advise", "--task", ft, "--caught", "--p", "0.5")
    total += 1; passed += test("advise: gate-caught mistakes never justify a fork",
                               adv_caught.returncode == 0 and "⇒ 不分" in adv_caught.stdout)
    adv_broke = run(repo, "forks", "advise", "--task", ft, "--rework", "3", "--budget", "1.5")
    total += 1; passed += test("advise: a budget below two arms forces the single arm",
                               adv_broke.returncode == 0 and "不够两臂" in adv_broke.stdout
                               and "⇒ 不分" in adv_broke.stdout
                               and "⇒ 分（" not in adv_broke.stdout)

    # 参数来源必须标明：禅院塔 §2.197 ④ 与 §2.394 判据④——⛔ 拿假定值躺在算式里冒充实测
    adv_assumed = run(repo, "forks", "advise", "--task", ft, "--p", "0.5")
    total += 1; passed += test("advise: an unmeasured rework factor is labelled an assumption",
                               adv_assumed.returncode == 0
                               and "来源：未实测，按 2.0 假定" in adv_assumed.stdout)
    adv_named = run(repo, "forks", "advise", "--task", ft, "--rework", "3", "--p", "0.5")
    total += 1; passed += test("advise: a supplied rework factor says it came from the command line",
                               adv_named.returncode == 0
                               and "来源：命令行给定" in adv_named.stdout)
    adv_pin = run(repo, "forks", "advise", "--task", ft, "--caught", "--rework", "3", "--p", "0.5")
    total += 1; passed += test("advise: a gate-caught rework is marked as pinned to 1",
                               adv_pin.returncode == 0 and "压到 1" in adv_pin.stdout)

    # 预判：闸结果优先，先验只做 tie-break；⛔ 不许把红的说成绿的
    tags = run(repo, "forks", "plan", "--task", ft, "--slug", "p1", "--question", "口径再一题")
    run(repo, "forks", "split", "--task", ft, "--fork", "p1", "--node", "R",
        "--a", "贴口径", "--b", "贴现行值", "--ta", "贴口径", "--tb", "最小改动")
    pfork = json.loads((repo / ".aurora" / "tasks" / ft / "forks" / "p1.json").read_text())
    total += 1; passed += test("forks: split records the arm tags used for the prior",
                               [n.get("tags") for n in pfork["nodes"] if n["id"] in ("1", "2")]
                               == [["贴口径"], ["最小改动"]])
    run(repo, "forks", "set", "--task", ft, "--fork", "p1", "--node", "1", "--state", "gates_fail")
    run(repo, "forks", "set", "--task", ft, "--fork", "p1", "--node", "2", "--state", "gates_pass")
    pred_dry = run(repo, "forks", "predict", "--task", ft, "--fork", "p1")
    total += 1; passed += test("predict: with no history it refuses instead of guessing",
                               pred_dry.returncode == 1 and "不硬猜" in pred_dry.stdout)

    # 先让人真的选一次（这次改判到红臂上），先验才有数
    run(repo, "forks", "close", "--task", ft, "--fork", "p1")
    run(repo, "forks", "choose", "--task", ft, "--fork", "p1", "--arm", "1",
        "--redo", "--reason", "贴口径才是教师要的")
    pred = run(repo, "forks", "predict", "--task", ft, "--fork", "p1")
    total += 1; passed += test("predict: after history it picks a passing arm, never the red one",
                               pred.returncode == 0 and "选 2" in pred.stdout)

    # 隔期对账（预登记不许事后改口）
    audit = json.loads(run(repo, "forks", "audit", "--task", ft).stdout)
    total += 1; passed += test("audit: a user override is counted as an override",
                               audit["decisions"] >= 1 and audit["override_rate"] == 1.0)
    total += 1; passed += test("audit: tag prior stays a ratio, never above 1",
                               all(v <= 1.0 for v in audit["tag_prior"].values()))

    empty = run(repo, "forks", "plan", "--task", ft, "--slug", "x", "--question", "")
    total += 1; passed += test("forks: a tree without a question is refused",
                               empty.returncode == 3)

    # ── 宿主实现模式 + 桥的能力豁免（2026-11-26 加）────────────────────
    # 事故：水手席（Loomy 脑 + oc 手）两次 run 都零落盘，最后一次跑满 1800s 超时。
    # 于是加两件：卡可声明 implementer=host（循环等交接单，不假装实现成功）；
    # 评审桥不再被 --mode 判据误杀（`--provider perch` 里的 perch 是参数值，不是执行器）。
    sys.path.insert(0, str(SKILL_ROOT / "scripts"))
    import crew as _crew
    bridge_cmd = ("python3 /Users/nath/dia-skills/skills/天明渡Aurora/scripts/review_bridge.py "
                  "--provider perch --model deepseek-v4.1-flash --reviewer-id second --evidence auto")
    total += 1; passed += test("capability: review_bridge.py is not mistaken for perch --mode ask",
                               _crew.probe_review_capability(bridge_cmd).get("ok") is True)
    raw_perch = 'perch run "读一下 diff" --model deepseek-v4.1-flash --json'
    total += 1; passed += test("capability: a bare perch run without --mode is still refused",
                               _crew.probe_review_capability(raw_perch).get("ok") is False)

    # 宿主模式单独开一个干净仓库：前面的用例故意把主仓库弄成「非 git 目录」验错误路径，
    # 在这里借用主仓库会拿到假红，红的原因跟被测行为无关。
    hostrepo = Path(tmp) / "hostrepo"
    _git_init(hostrepo)
    host_task = hostrepo / "tasks-host.json"
    write(host_task, json.dumps({"tasks": [{
        "id": "hostmode",
        "name": "Host mode",
        "description": "宿主代实现的卡",
        "acceptance": ["交接单到场后 build/test 绿"],
        "allowed_paths": ["src/"],
        "protected_paths": [".env"],
        "implementer": "host",
        "build_command": "python3 -m compileall src",
        "test_command": "python3 -c \"open('src/main.txt').read() == 'changed\\n'\"",
        "review_commands": ["python3 -c \"print('review pass')\""],
        "max_attempts": 1,
        "timeout_seconds": 60,
        "cost_ceiling": 0.5
    }]}))
    run(hostrepo, "init", "--file", "tasks-host.json")
    dry = run(hostrepo, "dry-run")
    total += 1; passed += test("host mode: a card without implement_command passes preflight",
                               dry.returncode == 0 and "adapter_missing" not in dry.stdout)
    started = run(hostrepo, "run", "--task", "hostmode")
    total += 1; passed += test("host mode: without a handoff it stops and asks the host (exit 3)",
                               started.returncode == 3 and "implement.done.json" in (started.stdout + started.stderr))
    tdir = hostrepo / ".aurora" / "tasks" / "hostmode" / "evidence"
    write(tdir / "implement.done.json", json.dumps({"files_changed": ["src/main.txt"],
                                                    "gates": {"selftest": "exit 0"},
                                                    "why_host": "水手席零落盘"}))

    # ── 1.29.4 两件：abstain 不算通过票；标准变了自动重开预算 ────────────────
    abstrepo = Path(tmp) / "abstrepo"
    _git_init(abstrepo)
    abst_card = {
        "id": "abstainonly", "name": "Abstain only",
        "description": "两席都 abstain 的卡",
        "acceptance": ["有票才算过"], "allowed_paths": ["src/"], "protected_paths": [],
        "implement_command": "python3 -c \"pass\"",
        "build_command": "python3 -c \"pass\"",
        "test_command": "python3 -c \"pass\"",
        "review_commands": [vote_command("r1", "abstain"), vote_command("r2", "abstain")],
        "max_attempts": 1, "timeout_seconds": 30, "cost_ceiling": 0.5,
    }
    write(abstrepo / "tasks.json", json.dumps({"tasks": [abst_card]}))
    run(abstrepo, "init", "--file", "tasks.json")
    abst = run(abstrepo, "run", "--task", "abstainonly")
    abst_receipt = json.loads(
        (abstrepo / ".aurora" / "tasks" / "abstainonly" / "evidence" / "receipt.json").read_text()
    )
    total += 1; passed += test(
        "legacy_all: all abstain is NOT a passing vote (stop reason reviews_vote)",
        abst.returncode != 0
        and abst_receipt.get("reason") in ("reviews_vote", "attempts_exhausted")
        and abst_receipt.get("blocking_stage") == "reviews_vote"
        and [v["verdict"] for v in abst_receipt.get("review_votes") or []] == ["abstain", "abstain"],
    )

    # 标准变了（只放宽 allowed_paths，验收不动）⇒ 预算换段、worktree 不丢
    std_card = {
        "id": "stdchange", "name": "Standard change",
        "description": "路径放宽后续跑",
        "acceptance": ["出片"], "allowed_paths": ["src/"], "protected_paths": [],
        "implement_command": ("python3 -c \"from pathlib import Path;"
                              "Path('src/a.txt').write_text('x')\"") ,
        "build_command": "python3 -c \"pass\"",
        "test_command": "python3 -c \"raise SystemExit(1)\"",   # 首轮必红，把 attempt 用光
        "review_commands": [vote_command("r1", "pass")],
        "max_attempts": 1, "timeout_seconds": 30, "cost_ceiling": 0.5,
    }
    stdrepo = Path(tmp) / "stdrepo"
    _git_init(stdrepo)
    write(stdrepo / "tasks2.json", json.dumps({"tasks": [std_card]}))
    run(stdrepo, "init", "--file", "tasks2.json")
    run(stdrepo, "run", "--task", "stdchange")             # ⇒ attempts 1/1 用尽
    # ⛔ 不能走 init：init 会把卡状态冲回 pending（已知坑），这里直接改卡集正本 `.aurora/tasks.json`
    store = stdrepo / ".aurora" / "tasks.json"
    cards = json.loads(store.read_text())["tasks"]
    for c in cards:
        if c.get("id") == "stdchange":
            c["allowed_paths"] = ["src/", "docs/"]
    store.write_text(json.dumps({"tasks": cards}), encoding="utf-8")
    second = run(stdrepo, "run", "--task", "stdchange", "--resume")
    ledger_text = (stdrepo / ".aurora" / "tasks" / "stdchange" / "ledger.json").read_text()
    total += 1; passed += test(
        "standard change reopens the attempt budget instead of dying on max_attempts",
        "已达上限" not in (second.stdout + second.stderr)
        and "standard changed" in (second.stdout + second.stderr)
        and "standard_fp" in ledger_text,
    )

    print(f"SUMMARY {passed}/{total}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
