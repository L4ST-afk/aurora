# Tianmingdu Aurora

A long-running engineering loop that stops for you. Constraints come from the acceptance commands you write on the card and a human commit gate, not from model self-restraint: commands run in a temporary worktree by convention, explicit acceptance criteria, verification by command rather than by claim, bounded retries, auditable receipts.

## Quick start

First time in a repo, run the wizard (checks deps, asks for paths, probes the workspace, writes `.aurora/` plus a demo card that actually completes a crossing):

```bash
python3 scripts/setup.py --repo <repository>
```

By role (sailor = implementer, captain = sole reviewer with a passing vote, mate/second mate = disagreement seats only):

```bash
python3 scripts/setup.py --repo <repository> --interview
```

Roles are commands, not model names. Only the captain enters `review_commands` (it holds the passing vote); the mates enter `panel_commands`, which are only opened when the disagreement gate fires and never hold a vote. The wizard writes a `.aurora/first-sail.json` stub and names the slots still left as TODO (build/test/acceptance); `init` on an unfinished stub is refused by the preflight. Under `--yes` or a non-TTY it cannot answer the required questions, so it prints which flag is missing instead of producing half a card.

Manually:

```bash
python3 scripts/aurora.py --repo <repository> init --file tasks.example.json
python3 scripts/aurora.py --repo <repository> dry-run
python3 scripts/aurora.py --repo <repository> run --task <id>
python3 scripts/aurora.py --repo <repository> commit --task <id> --yes
```

`run` accepts only tasks in `pending` and holds a single-writer lock per task. A `stuck` task is resumed with `run --resume`, which reuses the existing worktree and the code already written:

```bash
python3 scripts/aurora.py --repo <repository> run --task <id> --resume
```

Never use `init` to re-run: `init` replaces the card set, drops the `worktree` field, and the next `run` fails with `worktree already exists`.

Independent tasks can run in parallel (parallel only up to `ready_to_commit`; commits stay per-task and human-gated):

```bash
python3 scripts/aurora_parallel.py --repo <repository> --jobs 2
```

`aurora_parallel.py` never adjudicates and never commits; it only dispatches `pending` tasks and summarizes their states. The same task can never run twice (per-task `.lock`), and `resource_group` serializes tasks that would fight over the same port or database — within one dispatcher process only; two dispatchers running side by side each hold their own lock.

Every command receives `AURORA_TASK_ID`, `AURORA_STAGE` (`implement`/`build`/`test`/`review`/`goal`/`feedback`) and, if the card declares it, `AURORA_MODEL_GROUP`. That is the only gateway interface: magpie (or any router) can pick a model per stage, but this skill never imports or calls it — no vendor lock-in.

**In-card self-iteration (L0)**: `max_attempts` is a real loop — the first attempt runs `implement_command`, later ones run `fix_command`, and every attempt is recorded in `attempts[]`. A card with no `fix_command` gets exactly one attempt instead of spinning on the same code.

**Preflight**: cards that can never be `ready` — `goal` without `goal_check`, empty `review_commands`, missing implement/build/test — are refused (`preflight_refused`) **before any worktree is created or any implementation command runs**, so no model spend is wasted proving a card is already broken.

**Evidence ledger**: every external command appends a row to `evidence/ledger.jsonl` (`source: live`, `counts_toward_ready`), and `receipt.fingerprint` hashes the worktree diff plus untracked content instead of a commit hash.

**Disagreement gate (L1)**: seats run serially and blind (a later seat never sees an earlier verdict), two agreeing seats stop the panel, and an optional `panel_budget` caps the whole panel's wall clock; escalation to a review panel (`panel_commands`, at most 3 seats) happens only on three computable triggers — `flaky_evidence`, `review_contradicts_tests`, `goal_contradicts_tests`. Seats emit `verdict: pass|fail|split` and land in `evidence/escalation.json`. **A panel detects disagreement; it cannot pass a task**: it never writes `state` and never joins the `ready` conjunction, so a `split` stays `stuck` for a human. Without `panel_commands` the receipt records `no_panel` rather than silently skipping.

Optional `goal` / `goal_check` add a business-outcome gate: the check runs after review and its exit code joins the `ready` conjunction. Optional `feedback_command` only writes `evidence/feedback.md`; its exit code never gates, and any worktree side effect blocks the task.

The loop never commits implicitly, merges, or pushes; external commands are always launched inside the task worktree: the worktree whitelist is a **convention-level constraint, not an OS-level sandbox** — it fixes the starting working directory and cannot keep a command from reaching files outside the worktree. Non-interactive commit calls are refused unless `AURORA_MANUAL_COMMIT=1` is set by a human.

## Self-test

```bash
python3 scripts/selftest.py   # expect 48/48
```

- Panel agreement is "seats disagree or any says split ⇒ split", not a real vote; a `split` always returns to a human (unattended overnight, that card is dead for the round). Depth-1 two-way forking (L2) is not implemented.
- `flaky_evidence` only compares pass/fail flip indices of the same command; it cannot separate genuinely flaky tests from external randomness. A false escalation costs one extra panel run, never a false pass.
- Evidence caching is not implemented: ledger `source` is always `live`; `cached` is a reserved field.
- Panels are blind only because this skill never passes an earlier seat's verdict to a later one: a card command that reads files itself can still be anchored.
- The fingerprint covers untracked files only up to 512 KB; larger blobs contribute their name alone.
- `run --resume` always reuses the old worktree and does not check whether the half-done code matches a changed `acceptance`.
- Parallel `--budget` is a sum-of-ceilings precheck, not real token metering. For accounting use `aurora.py meter --log <gateway usage log>`: it only backfills `receipt.cost_observed` and never touches `state`, `ready` or `cost`.

## License

Apache License 2.0. See `LICENSE.txt` and `NOTICE`.
