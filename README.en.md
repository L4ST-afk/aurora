# Tianmingdu Aurora

[中文](README.md) · English

> 🔴 **Beta | 1.35.3-beta | Known bugs — do not treat as stable.**
> This release folds the "sailing discipline" into the engine and is being validated on the author's own machines first. The main chain (worktree → implement → build/test → dual review → stop at `ready_to_commit`) works,
> but edge cases are still shaking out — notably sparse checkout, review-channel degradation, and preemption when several overnight runs share one host.
> Before pointing it at your real repository: run one full chain in a scratch repo (`aurora status` → `aurora run --task`) and confirm the sign-off gate and receipts behave as you expect.
> Issues are welcome. We would rather publish slowly than pretend this is stable.

<img src="docs/cover.jpg" alt="Tianmingdu Aurora — a copperplate night-voyage engraving: a red crescent and gold star-glints in a star-swirled sky, the white-hulled steamer Minzhu with a red flag on an ink-blue sea, giant AURORA and Tianmingdu lettering showing through the water, four lines of verse at lower right" width="720">

> 午发麻行，夜入溟沧；
> 雾深迷向，塔影为航；
> 俟彼曙光，乃泊津梁。

> 三百一十六里夜航，雾里难丈量。
> 独以船线・舱界・账本维纲。
> 汽笛三响，长夜相将；
> 天明十六铺，东海已渡港。

> **In one line**: A resumable long-horizon workbench for controlled engineering tasks — implementation, tests, fixes and review continue across sessions overnight, stopping at `ready_to_commit` for your signature.
> **When you need it**: You want an agent to run a chain of changes overnight, and you need proof, rollback, and a hard stop before anything lands.
> **Start here**: `python3 scripts/aurora.py status`; beta — run one full chain in a scratch repo first, not your real one.

## Voyage Origin

In earlier times along the eastern Zhejiang coast, the passenger steamer *Minzhu* weighed anchor in the afternoon from Maxing Wharf in Wenzhou, cleared the Ou River mouth, threaded the Zhoushan archipelago waters and night fog—316 nautical miles, roughly twenty-two hours—and berthed at Shiliupu in Shanghai at daybreak the next morning.

Long-horizon AI coding is much like a night voyage: a model in the dark holds vast compute, yet also harbors hallucinations and deep undercurrents that can drift off course at any moment. **Aurora** is an unattended overnight cross-session execution skill—it does not rely on a model's "conscience" or self-report, but on **compartment boundaries, path allowlists, hard exit-code evidence, and a manual berthing gate**, driving implementation, tests, fixes, and blind review across sessions in the dark, pausing each round for you to inspect on arrival at dawn.

## Navigation Rules and Positioning

### 1. Courses and Compartments (Conventions and Determinism)

- **Isolated compartments**: Each task card runs in its own `git worktree` and temporary branch, touching the main working tree only by convention (compartment boundaries are convention-layer constraints, not hard sandboxes).
- **Deterministic state machine**: Strict one-way transitions; only `pending` can enter `run`, enforcing single-writer per card (`flock` on `.aurora/tasks/<id>/.lock`, exiting immediately without modifying state if the lock is not acquired); distinct cards can run in parallel via `aurora_parallel.py`, while writes to the same card are always serialized.
- **Path territorial waters**: Modify files only within the allowlisted paths you explicitly countersign; protected paths are strictly off-limits.
- **Hard circuit breakers**: Enforces per-command timeouts, total runtime limits, maximum retry rounds (`max_attempts`), and cost budget caps.

### 2. Ledger and Hard Evidence (Rejecting Hallucination)

- **Exit codes only**: Build and test must record real process exit codes, and review seats must record an explicit `verdict`; text claims like "I think it's fixed now" are not accepted. Optional target evidence (`goal_check`) and feedback notes (`feedback_command`) are also supported.
- **Preflight check (reject before spending)**: Incomplete cards that can "never become ready"—such as missing implement/build/test or empty `review_commands`—are rejected (`preflight_refused`) **before creating a worktree or launching the sailor**, with every refusal carrying a `fix:` remedy. A `goal` without `goal_check` is not rejected, only logged as a `goal_without_check` warning; `approval_policy: "none"` is an explicit exemption.
- **Append-only ledger**: Every command is written to `evidence/ledger.jsonl` (`source: live` + `counts_toward_ready`); `receipt.fingerprint` computes a sha256 prefix over actual worktree changes and untracked file contents—a fingerprint of the content under test, not an easily forged commit hash.
- **Dawn manual gate**: Does not merge or push by default; the final `commit` must be confirmed on an interactive terminal (non-interactive environments must explicitly set `AURORA_MANUAL_COMMIT=1`).

### 3. Crew Roster and Two-Tier Gates (L0 & L1)

Roles in the system are concrete external commands (Command), not merely model names. Stage identity is passed down to lower-layer gateways (such as magpie or similar interfaces) via the environment variables `AURORA_STAGE` and `AURORA_MODEL_GROUP`:

| Crew Role | Config Field | Responsibilities and Authority |
| :--- | :--- | :--- |
| **Sailor (implementer)** | `implement_command` / `fix_command` | Round 1 implementation; Round 2+ fixes with failure context |
| **Captain (lead reviewer)** | `review_commands` | Routine voyage code and outcome review; holds the passing vote |
| **Mate / second mate (disagreement seats)** | `panel_commands` (≤3 seats) | **No passing vote**; intervenes for re-check only when the disagreement gate triggers |

- **L0 · In-card self-iteration**: `max_attempts` is a real closed loop that includes review and goal checks in the cycle. Round 1 runs `implement_command`, and each subsequent round runs `fix_command`; each round runs build then test, proceeding to review and `goal_check` only if both pass (no point running review when tests are already red—save spend first), recording each round in `attempts[]`. Without `fix_command`, there is only 1 attempt rather than spinning on the same code.
- **L1 · Disagreement gate**: Escalates to the review panel only when one of three computable contradiction signals occurs:
  1. `flaky_evidence`: under the same fingerprint, the same command passes first and fails later;
  2. `review_contradicts_tests`: all tests pass, but the captain review fails;
  3. `goal_contradicts_tests`: `goal_check` contradicts the test outcome.

  Panel seats run serially, blind to prior verdicts, and stop as soon as two seats agree, bounded in total wall-clock time by `panel_budget`. It outputs only `verdict: pass|fail|split` and has disagreement-detection rights only, with **NO passing vote**: it never writes `state` and never joins the `ready` conjunction; a `split` does not add extra blocking (the card is already stuck from failing review), only logging the diagnosis to `evidence/escalation.json` for a human—⛔ not a pass.

## State Transitions (How a Card Runs the Night)

```
 pending
    │  init --file <cards.json>
    ▼
 planning ──── preflight failed ────► stuck
    │                          reason: preflight_refused / adapter_missing
    │                                  / acceptance_commands_missing
    ▼
 ┌─ L0 in-card self-iteration (up to max_attempts rounds) ───────────┐
 │   Round 1: implement_command                                       │
 │   Round 2+: fix_command          ← only 1 attempt if no fix_command │
 │        ▼                                                           │
 │   build ──► test              hard gate: any non-zero exit ⇒ red  │
 │        │  proceed only if both pass (save spend if tests fail)     │
 │        ▼                                                           │
 │   review verdict ──► goal_check                                    │
 │        ▼                                                           │
 │   All green this round?                                            │
 │     ├─ Yes ──────────────────────────────► break loop               │
 │     └─ No ──► attempts remaining?                                  │
 │                ├─ Yes ──► next round (back to top)                 │
 │                └─ No ──► stuck (attempts_exhausted)                │
 └──────────────────────────────────────────────────────────────────┘
    ▼
 ready_to_commit ──► committed
    ▲                  ▲
    │                  │ commit --task <id> --yes (interactive TTY;
    │                  │   non-TTY requires AURORA_MANUAL_COMMIT=1; no push/merge)
    └── stuck ──► run --resume (reuses worktree; skips sailor if possible)
                  ├─ acceptance criteria changed ⇒ auto-discard old worktree & restart on new criteria
                  ├─ --rework ⇒ force-discard old worktree even when criteria unchanged
                  └─ human reply provided ⇒ inject $AURORA_REPLY
```

Landing in `stuck` is not failure: the receipt includes `resume_kind` (`fix_card` / `awaiting_budget` / `rework` / `awaiting_panel` / `unknown`) and `waiting_on` (who/what it is waiting on). `cancelled` can be entered from any state.

## Getting Underway

### 1. Interactive Wizard (Recommended First Use)

When first entering a target repository, run the maiden-voyage wizard first (health check → collect → probe → materialize → emit a runnable demo card):

```bash
python3 scripts/setup.py --repo <repository>
# or via the main entrypoint:
python3 scripts/aurora.py setup --repo <repository>
```

Assemble interactively by crew role:

```bash
python3 scripts/setup.py --repo <repository> --interview
# Supports non-interactive full flags:
# --sailor / --sailor-fix / --captain / --mate / --second-mate / --goal-check
```

> **⚠️ Captain verification warning**:
> The wizard generates a draft card `.aurora/first-sail.json` and flags incomplete `build` / `test` / `acceptance` TODO items on the spot (running `init` directly before completing them will be blocked by preflight).
> After filling in the captain command, be sure to test-run it against an implementation that is guaranteed to fail, to verify it returns a non-`0` exit code. A captain command that always returns `0` makes review hollow. See `references/首航问话.md` for full interview logic and edge cases. (Under `--yes` or a non-TTY environment, if required fields are missing, the wizard prints the missing parameter names and exits without writing a half-baked card.)

### 2. Manual Dispatch and Resume

```bash
# 1. Initialize task cards and dry-run
python3 scripts/aurora.py --repo <repository> init --file tasks.example.json
python3 scripts/aurora.py --repo <repository> dry-run
# 2. Run a single voyage and inspect ledger status
python3 scripts/aurora.py --repo <repository> run --task <id>
python3 scripts/aurora.py --repo <repository> status --task <id>
# 3. Morning acceptance berth (interactive human confirmation)
python3 scripts/aurora.py --repo <repository> commit --task <id> --yes
```

Non-conflicting task cards can sail in parallel (only before `ready_to_commit`; `commit` still requires per-card human confirmation):

```bash
python3 scripts/aurora_parallel.py --repo <repository> --jobs 2
# Adaptive all-day scheduling: resample after each batch, not based on clock time
python3 scripts/aurora_parallel.py --repo <repository> --watch
# Built-in read-only patrol; no external Lustratio installation required
python3 scripts/aurora.py --repo <repository> patrol
# Persistent GUI: survives launcher exit; stop explicitly after inspection
python3 scripts/aurora.py --repo <repository> view --task <id>
python3 scripts/aurora.py --repo <repository> view --stop
```

Adaptive dispatch uses live load, memory, disk, declared task resources, and real conflicts. Undeclared resources default to an aggressive 640 MB memory / 512 MB disk estimate; scale-up follows current capacity immediately, while pressure or detected user activity scales down immediately. Unknown user activity is reported as unknown, never as an idle machine. Cost ceilings and timeouts no longer force exclusive lanes. The built-in patrol never kills processes, unloads services, or changes system settings.

After a voyage enters `stuck` due to disagreement or exhausted retries, use `--resume` to reuse the original worktree and existing code and continue:

```bash
python3 scripts/aurora.py --repo <repository> run --task <id> --resume
```

Resume a beached task with `run --task <id> --resume`. Running `init` again refreshes the card definition and preserves the task’s state, evidence, and worktree binding. `init --force` only takes in `pending` cards afresh. On resume, Aurora compares the acceptance fingerprint. If the criteria have changed, it discards the old worktree and starts a new one. Changes only to paths, commands, review seats, or the attempt limit start a new budget period in the same worktree. Use `--resume --rework` to discard the old worktree and restart with unchanged criteria.

When the prior implementation/build/test passed and the worktree fingerprint is unchanged, or a valid host handoff exists and no implementer will run, `--resume` takes a **closing pass**: it does not reserve an implementer lane and logs `lane_skipped`. Build/test/goal, independent review, boundary checks, and captain signature still run normally. Runs that need an implementer still use the capacity gate. Lane shortages only add the `lane_unavailable` stop reason and preserve prior attempts, fingerprints, and gate evidence.

Prefix a command with `AURORA_DESKTOP_NOTIFY=0` to silence desktop notifications for that command and its children, including a detached engine and watcher. The notification log, inbox, and any configured `AURORA_NOTIFY_CMD` still run. See [notifications and inbox](references/notify.md).

## Self-Check and Verification

```bash
python3 scripts/selftest.py    # expect all PASS; use SUMMARY for the current count
python3 scripts/aurora.py --repo . status --portable   # check absolute paths before moving machines / agents
python3 scripts/aurora.py --repo . sources --task <id>          # where each source was last read (cursor ledger)
python3 scripts/aurora.py --help
```

## Known Limitations and Engineering Boundaries

This tool maintains strict engineering restraint and transparency; keep the following boundary conditions in mind before use:

1. **No built-in model coupling**: Ships with no specific vendor or model adapter; when no implementation command is configured, it returns `adapter_missing` and never fakes success.
2. **No unauthorized merge**: `commit` operates only on the temporary worktree branch and never performs an automatic `merge` or `push`.
3. **Always-true command boundary**: `goal_check` and `feedback_command` only check exit codes and whether artifact paths exist; they cannot semantically prevent a user from writing a script that does `exit 0` (always true). The system relies on full ledger traceability rather than magic interception.
4. **Panel is not a majority vote**: Disagreement is defined as "conflicting seat conclusions or any seat returning `split` ⇒ overall verdict `split`", not majority rule. Panel seats have detection rights only and no passing vote; a `split` does not add extra blocking to card state, leaving diagnosis to a human; depth-1 dual-branch exploration (L2) is not yet implemented.
5. **Flakiness attribution limits**: `flaky_evidence` only compares pass/fail flips of the same command under the same fingerprint; it cannot distinguish "unstable code" from "external network/resource jitter." The cost of a false positive is only one extra panel re-check, never a false pass.
6. **Caching disabled**: The caching mechanism (T1) is not yet implemented; the ledger `source` field is always `live` (`cached` is reserved), and re-running the same command does not skip execution time.
7. **Blind-review environment boundary**: "Blind" evaluation on serial panel seats relies on the system not passing prior seats' verdict to later seats; however, if an external command configured on the card reads temporary log files inside the workspace, interference from earlier results remains possible.
8. **Large-file fingerprint truncation**: The fingerprint hashes full contents only for untracked files ≤512 KB; larger files record only their filenames.
9. **Resume criteria consistency**: `run --resume` reuses the old worktree; at startup it compares `acceptance_fingerprint`, automatically discarding the old worktree and restarting against the new criteria if acceptance criteria (acceptance / goal / `goal_check`) changed, while `--rework` forces a restart even when criteria are unchanged.
10. **Parallel budget and resource_group**: The parallel runner's `--budget` is only a static preflight sum of per-card budget caps, not real-time token metering (actual spend is backfilled into `cost_observed` via `aurora.py meter --log <gateway usage log>` and does not participate in state decisions); omitting `resource_group` does not trigger an error, and its mutual-exclusion serialization applies only within a single parallel runner process — `run` probes `.lock` and warns when a same-group card is live, but it never refuses.
11. **Global side effects are unobserved**: The allowlist only covers paths inside the worktree. `pip install --user`, downloading yet another browser under `~/`, changing the host interpreter, writing to `/usr/local` — none of these trip `outside_allowlist` or enter the fingerprint. Isolation must be arranged inside the card's own commands (venv / container / `PYTHONNOUSERSITE`).
12. **Cursors and deliveries are ledgers, not verdicts**: `sources.json` records "where each source was last read" and `evidence/delivery.json` records "did the external action go out"; both feed status output and receipts only and never enter the `ready` conjunction. What a cursor means (timestamp / line number / sha) is up to the card's own commands — this tool sets no overlap window — and `deliver` does not verify whether the status you report is true; it turns "misremembering" into "auditable trace".
13. **Unreadable user rules stop the run; optional fields stay lenient**: `allowed_paths` / `protected_paths` must be lists of non-empty strings; an existing but unparsable card copy `task.json` stops `run` with `hard_gate_unreadable` (exit 8) instead of silently falling back to defaults. A `goal` without `goal_check` still only warns — **hard stop for user rules, leniency for optional fields**.
14. **Task state is portable; claiming is not built**: everything under `.aurora/` lives inside the repo and uses relative paths (check with `status --portable`), so another agent or machine can resume from `status --json`. But "look for an equivalent task first, then claim it" belongs to a scheduler; this skill is a single-machine `flock` executor and does not add a cross-machine registry or lease.

15. **Same-model multi-session isolates context, it is not independent review**: `independence_policy: multi_session` lets seats share one `(provider, model)`; votes stay valid but are tagged `same_vendor` and need **unanimity** to release, and the receipt / `result.md` state that the release carries no cross-vendor evidence. What you buy is repeated blind-in-context judgements, not distribution-level independence; spawning fresh processes and clean contexts is the card's own job and this tool cannot see it. `single_model_serial` is advisory only.
16. **The nautical block in `status` is a display layer**: it only adds, never replaces; factual lines and `--json` are unchanged; turn it off with `--plain`.

17. **The Cthulhu easter egg is a deterministic display layer**: about 4% of mid-voyage cards and 22% of stuck cards gain one `异象` line; the seed is hashed from `task_id + state + stop reason`, so one state always yields the same line (not true randomness, never a verdict, absent from `--json`, `--plain` and receipts). Force it with `AURORA_CTHULHU=always|never`.

## License

Apache License 2.0. See `LICENSE` and `NOTICE`.
