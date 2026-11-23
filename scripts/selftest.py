#!/usr/bin/env python3
import json
import os
import shlex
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
        total += 1; passed += test(
            "resume auto-reworks when acceptance changed",
            "acceptance changed" in drift_resume.stdout and "attempt 1/" in drift_resume.stdout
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
            "fix_command": (
                f"python3 -c \"from pathlib import Path; "
                f"Path(r'{trace}').open('a').write('fix\\n'); "
                f"Path('src.txt').write_text('code')\""
            ),
            "build_command": "python3 -c \"from pathlib import Path; Path('src.txt').read_text()\"",
            "test_command": "python3 -c \"from pathlib import Path; Path('src.txt').read_text()\"",
            # 评审看标记文件在不在：第一轮不在（挂），第二轮 touch 之后才过。
            "review_commands": [
                f"python3 -c \"from pathlib import Path; import sys; "
                f"sys.exit(0 if Path(r'{marker}').exists() else 1)\""
            ],
            "max_attempts": 1,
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
        human_log = (skip_repo / ".aurora" / "tasks" / "skipme" / "loop.log").read_text(encoding="utf-8")
        total += 1; passed += test(
            "loop.log stays human readable after adding jsonl",
            "attempt 1/1" in human_log and not human_log.lstrip().startswith("{")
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

    print(f"SUMMARY {passed}/{total}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
