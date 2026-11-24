[中文](README.md) · English

# Tianmingdu Aurora

<img src="docs/cover.jpg" alt="Tianmingdu Aurora — a night-mail steamer breaking waves under stars, crescent moon and swirling cloud; inscription: 午发麻行，夜入溟沧" width="720">

> 午发麻行，夜入溟沧；
> 雾深迷向，塔影为航；
> 俟彼曙光，乃泊津梁。

> 三百一十六里夜航，雾里难丈量。
> 独以船线・舱界・账本维纲。
> 汽笛三响，长夜相将；
> 天明十六铺，东海已渡港。

> **The name**: Chinese **天明渡**, Latin **Aurora** (Latin for "dawn", used only as a retrieval anchor and an image cue), written together as `Tianmingdu Aurora`; machine name `aurora-crossing`. It takes the image of a night voyage reaching shore: work advances across sessions in the dark, and at daybreak it hands over one verifiable result.

Long-horizon execution skill: continues implementation, testing, fixing, and review across sessions overnight, pausing each round for your sign-off. Constraints come from the acceptance commands you put on the card and a manual commit gate, not model self-discipline.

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

Non-conflicting task cards can sail in parallel overnight (in parallel only before `ready_to_commit`; berthing `commit` still requires per-card human confirmation):

```bash
python3 scripts/aurora_parallel.py --repo <repository> --jobs 2
```

After a voyage enters `stuck` due to disagreement or exhausted retries, use `--resume` to reuse the original worktree and existing code and continue:

```bash
python3 scripts/aurora.py --repo <repository> run --task <id> --resume
```

⛔ Do not re-run a beached task with `init`: `init` resets the card set and drops existing worktree bindings, so a subsequent `run` will fail with `worktree already exists`. At startup, `--resume` compares the acceptance fingerprint: if criteria changed, it automatically discards the old worktree, restarts against the new criteria, and logs the reason; `--rework` force-discards the old compartment to restart even when criteria are unchanged.

## Self-Check and Verification

```bash
python3 scripts/selftest.py    # expect SUMMARY 109/109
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
10. **Parallel budget and resource_group**: The parallel runner's `--budget` is only a static preflight sum of per-card budget caps, not real-time token metering (actual spend is backfilled into `cost_observed` via `aurora.py meter --log <gateway usage log>` and does not participate in state decisions); omitting `resource_group` does not trigger an error, and its mutual-exclusion serialization applies only within a single parallel runner process.

## License

**Apache License 2.0** — full text in [`LICENSE`](LICENSE), copyright attribution in [`NOTICE`](NOTICE).

Apache 2.0 rather than MIT, because it pins down two things that matter materially for this skill:

- **Patent grant (§3)**: contributors explicitly grant a patent licence.
- **Attribution and change marking (§4)**: redistribution must keep the copyright notice, the full licence text and the NOTICE; modified files must carry a prominent statement of what changed.

**Attribution requirement** (how §4 lands here): when you use, modify, or distribute this, keep `Copyright (c) 2026 L4ST-afk`, keep the full [`LICENSE`](LICENSE) text, keep [`NOTICE`](NOTICE); if you changed the content and redistribute it, state at the change what you changed.

Apache 2.0 grants no trademark rights (§6) — the names 天明渡 and Aurora are not licensed along with the text.
