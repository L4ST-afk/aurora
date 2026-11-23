#!/usr/bin/env python3
import fcntl
import json
import os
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

        pending = run(repo, "status", "--task", "edge")
        total += 1; passed += test("initial state is pending", '"pending"' in pending.stdout)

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

        lock_path = repo / ".aurora" / "tasks" / "goal" / ".lock"
        held = open(lock_path, "w")
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            locked = run(repo, "run", "--task", "goal")
        finally:
            fcntl.flock(held, fcntl.LOCK_UN)
            held.close()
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
        total += 1; passed += test("goal without goal_check is not fake success", goal_missing.returncode != 0)
        receipt = json.loads((repo / ".aurora" / "tasks" / "goalmissing" / "evidence" / "receipt.json").read_text())
        # 甲批后：这种卡在前置预检就被拒，不再先付实现与测试的钱（旧断言「跑到 missing_check」作废）
        total += 1; passed += test(
            "goal without goal_check is refused at preflight instead of after implementation",
            receipt.get("reason") == "preflight_refused"
            and "goal_without_check" in [item["code"] for item in receipt["refusals"]]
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
            and receipt.get("cost") == 0.0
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
            "preflight refuses a goal card without goal_check before paying for implementation",
            pre_run.returncode != 0
            and pre_receipt["reason"] == "preflight_refused"
            and "goal_without_check" in [item["code"] for item in pre_receipt["refusals"]]
            and not (repo / ".aurora" / "tasks" / "pregoal" / "task.json").read_text().count('"worktree"')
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

        # 首航问话：角色 → 卡字段（2026-11-23 加）
        sys.path.insert(0, str(SKILL_ROOT / "scripts"))
        import importlib
        setup_mod = importlib.import_module("setup")
        roles = setup_mod.card_from_roles(
            ["src/"], [".env"], "python3 impl.py", "python3 captain.py",
            sailor_fix="python3 fix.py", mate="python3 mate.py", second="python3 second.py",
            goal="用户能看到新数据", goal_check="python3 check_goal.py",
        )
        total += 1; passed += test(
            "first-sail roles map to the right card fields (only the captain holds a passing vote)",
            roles["implement_command"] == "python3 impl.py"
            and roles["fix_command"] == "python3 fix.py"
            and roles["review_commands"] == ["python3 captain.py"]
            and roles["panel_commands"] == ["python3 mate.py", "python3 second.py"]
            and roles["goal_check"] == "python3 check_goal.py"
        )

        refused_roles = False
        try:
            setup_mod.card_from_roles(["src/"], [], "python3 impl.py", "")
        except ValueError:
            refused_roles = True
        total += 1; passed += test(
            "first-sail refuses to build a card without a captain",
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
            stub_card.get("review_commands") == ["python3 captain.py"]
            and stub_card.get("panel_commands") == ["python3 mate.py"]
        )

        gaps = setup_mod.stub_gaps(roles)
        total += 1; passed += test(
            "first-sail names the gaps a stub card still has (build/test/acceptance TODO)",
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

    print(f"SUMMARY {passed}/{total}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
