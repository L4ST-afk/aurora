# Changelog

> **Current main: 1.35.5-beta** (usable straight from a clone). This log records date sections per push batch; a dated section is the state of main at that time, and versioned sections are closed milestones.

### Probe gains a "clock suspicious" state: future timestamps no longer collapse into stale

- **Symptom**: when a probe read a timestamp in the future beyond tolerance, the old rule returned `stale` — "genuinely expired" and "the two clocks disagree" shared one word, so nobody could tell whether to re-probe or to check the clock.
- **Fix**: probe state gains `clock_skew`. The criterion is unchanged; only "the time input cannot be trusted" is separated from "the result has expired". The front-end state string gains the extra value, and the two states are no longer reported as one.
- **Gate**: two cases in `selftest.py` — a future timestamp past tolerance must read `clock_skew`, and the reverse arm keeps a genuinely expired probe at `stale`.


## 2026-12-05

### Switching to a long-running card no longer stalls for seconds: first paint, SSE and paging all read the log in slices

- **Symptom**: switching tabs in the GUI to 61202QC (fixing) froze for several seconds. The first fix only covered the first paint; the retest still stalled — the real blockage was the SSE stream.
- **Root cause**: on a tab switch `switchTo()` zeroes `S.offset`, then `poll()` calls `streamOpen()` synchronously, so `EventSource` connects to `/api/stream` with `offset=0` and the server pushes the whole `loop.log` as one SSE message. That card is 33,442 rows / 3.3 MB, 7.4 MB serialized; the front end `JSON.parse`s it and builds the DOM row by row. In the CPU profile `appendLog` took 82% and a single long task ran **16 seconds**. The `tail=600` first paint was bypassed entirely.
- **Fix**:
  - Front end gains an anchor gate `S.logAnchored`: the stream may only open after the first-paint `tail` settles (cursor at `total`); tab switches and boot reset it to false. ⛔ No more replay from 0.
  - Server `/api/stream` sends only the last 600 rows on the first frame when `offset<=0` (with `omitted`); any single push over 2000 rows keeps only the most recent slice, and the cursor still lands on `total`.
  - `collect_log()` gains `limit`: paging back prepends 2000 rows at a time, with the row cap raised as you page; ⛔ "load all" no longer pulls 7 MB in one shot.
  - A tab switch also clears `S.rawLog` / `S.logFrom` / `S.logCap` — `rawLog` used to accumulate across cards, so switching to "raw" replayed another card's log.
- **Measured**: tab-switch long task 16,081 ms ⇒ **136–154 ms**; first SSE frame 7.4 MB ⇒ 100 KB (600 rows); one 2000-row page back 141–191 ms.
- **Gate**: two new cases in `selftest_view.py` (tail-only first paint / SSE anchor and push cap); **86 cases pass**.

### Out-of-scope output triage (a/b), stuck-card re-flight probe, structure gate narrowed to four sections

- **New `scripts/prompt_ledger.py` and `references/prompt-ledger.md`**: what was stored, why, and who read it when — recorded as a searchable ledger instead of a volume to load whole.
- **Two kinds of out-of-scope output**: a — out of bounds (artifact outside `allowed_paths`), archived pending a human signature; b — stale (the base the work was built against has moved on), handled by **keeping the artifact and redoing the process**, with the card marked `cancelled` and the receipt saying "artifact kept, process redone". `status` now reports b even on terminal states — the archive outlives the card.
- **Stuck-card re-flight probe**: when the stop reason is `attempts_exhausted`, `status` reads only the last receipt and whether the worktree is still on disk, then sorts into `ready` / `stale` / `rework` with the next command. Read-only; never retries on its own.
- **Structure gate requires four sections**: `check_lite` moves from "five sections present" to "problem / mechanism / evidence / criteria required, redaction note on demand (only when the text carries a back-searchable fingerprint)", matching the actual criteria-set style.
- **Two P7 false reds fixed**: temporary paths in docs are written `<tmp>/…` (an absolute path is judged host residue by the delivery audit); `cards/` is a local runtime artifact and is excluded from the outward scan.
- **NOTICE gains the font licence**: SIL OFL 1.1 text and copyright lines for `assets/fonts/ShanWeiZhouHei-16.ttf`.

### Reclaim gate: non-terminal cards are refused, not silently cancelled

- **Incident**: a single `clean --all-clean` at 12:25:53–12:26:14 local wrote `cancelled` onto 14 cards, including the eight Chime dual-endpoint review cards. Each `reason` field was stale vocabulary copied from that card's previous evidence (`lane_unavailable`, `review_identity_mismatch`, `waiting_host_signature`), so the record looked like a considered verdict while it was a side effect of "anything not `committed` becomes `cancelled`".
- **Fix**: `clean_task` now gates on state. Only `committed` and `cancelled` are reclaimable; `pending`, `stuck`, `testing`, `waiting` and `ready_to_commit` are refused with the worktree left intact. New `EXIT_CLEAN_NOT_TERMINAL=12`; `clean_all` counts every non-zero result as skipped instead of relaxing the check in bulk.
- **Rule**: reclaiming means "the work no longer needs this tree", never "this voyage is off". Cancelling is a human decision; `clean` no longer makes it. To pause a card, use `hold`, which leaves state untouched.
- **Verified**: a fleet-wide dry run skipped all 30 worktrees and reclaimed none; a single `pending` card dry run returns rc=12.

### Crossing board no longer reports false signature readiness

- The old board merged every `waiting` card and every `waiting_host_signature` receipt into "a single host action completes it". In the observed nine cards, one was waiting on a prerequisite and eight still had red goals, violations, no effective changes, or abstaining votes; none was merely awaiting a signature.
- **Commit signature** now means `ready_to_commit` only. `waiting_host_signature` is reported separately as **host review pending**, with gates and other votes still applicable. `waiting` belongs to prerequisites or external input. Active cards and live processes are excluded even when their previous receipt says `waiting_host_signature`.
- `ready_to_commit` no longer appears under way. Chinese, English and Japanese labels are aligned. Four regressions cover red and green goals, dependency waits, stale active receipts and the three languages.

## 2026-12-04

### Dirty-main-repo ledger; lane contention returns to pending

- **An implementer writing into the main repo is now recorded**: on the Zojuta card the sailor edited `skills/禅院塔Zojuta/SKILL.md` in the main repo (17340→9670 chars) while its worktree stayed clean. The card's own tests run in the worktree, so they must go red — and the failure reads like "the implementation is broken". New `main_repo_dirty_paths(repo, task)` takes a before/after snapshot of paths that are inside the card's `allowed_paths` and dirty in the main repo, writes new ones to `evidence/repo_dirty.json` and logs `repo_dirty_by_seat`. Report only, never auto-revert: the good edit may be the only copy.
- **Lane contention no longer strands the card as `stuck`**: `lane_unavailable_receipt` now emits `state=pending` / `resume_kind=awaiting_lane` / `lane_retry=true`. Semantics: `stuck` means "a human must fix it", while a lost lane reservation is just a queue miss; as `stuck` the card is refused by state_gate and dropped from dispatch, so it can never wait its turn. It now returns to pending and a plain `run` picks it up once the lane frees.
- Three new selftest cases: lane contention returns to pending, clean main repo reports nothing, dirty-main-repo write is caught (real `git status` in a temp repo).

### Cards: `cards/*.md` is not the source of truth; stale seats rebuilt at launch

- **Editing a card's markdown changes nothing (observed twice)**: the engine only reads `.aurora/tasks/<id>/task.json`, and `cards/` is gitignored. Rewriting `test_command` to `py_compile` and deleting `reviewer_ids` in the markdown left the run unchanged — the card still ran the full `selftest.py` and still carried seat ids (`mate-云端 provider-m31flash`, `captain-host`) that no longer exist.
- **New `card_drift(task)`**: before launch, compare the markdown card with the real source (`implement/fix/build/test_command`, `implementer`, `approval_policy`, `max_attempts`, `reviewer_ids`, `review_commands`) and log each divergence as `card_drift`. Report only — never rewrite the card from the markdown.
- **New `stale_review_specs()` / `resync_review_specs()`**: ids that look like seats (`captain-` / `mate-` / `second-mate-` / `sailor-` prefixes) but are absent from the current crew — together with the `review_commands` that cite them — are rebuilt from the crew (`reviewer_ids` / `review_commands` / `reviewer_models`), logged as `review_specs_resynced`, and never burn an attempt. Non-seat ids a card pins itself (e.g. `perch-xxx`) are left alone.
- Five new selftest cases: stale seats detected, only the stale command dropped, same-source seats not flagged, markdown/source drift detected, no drift when equal.

### Output doctrine, standing rule for every card

- New standing doctrine (SKILL "输出纪律" + [references/style-deep.md](references/style-deep.md)): no padding or word-count filling; name the **hidden assumption** most likely to sink the plan (who underwrites it, what breaks first); offer one counter-intuitive insight that holds up (with evidence); end with a concrete verdict and next action. It is **not** written per card — it applies to every card by default.
- Mechanism: `aurora.py::DOCTRINE_TEXT` is the single source; `stage_env()` hands it to every stage as `$AURORA_DOCTRINE` (not a gate, never changes a verdict).
- `review_bridge.py` appends "output doctrine (reviewers too)" to the acceptance block: a fail must land on "which assumption collapsed"; never on length, wording or comment density.

### Closing three blockers from voyage 61203NE

- **Seat swap left `reviewer_id` stale (`crew.py`)**: new `reviewer_id_in_command()`; `crew assign` refreshes the slot id from the command's `--reviewer-id` (and clears it when the command declares none); `reviewer_ids` on the card are now derived **command first**, slot second. The old order caused a ballot reporting the new id while the registry still held the old one — `review_invalid`, one attempt burned.
- **Identity mismatch is now diagnosable (`review_policy.py`)**: votes with `identity=reviewer_mismatch` carry `identity_expected` / `identity_reported`; all other vote shapes are unchanged.
- **A busy self-test lock is no longer red (`aurora.py`)**: `selftest_busy_result()` matches only `exit==3` **plus** `concurrent_selftest` (`runner_exception` also exits 3 but stays red). On a hit the engine waits `AURORA_SELFTEST_BUSY_WAIT` (default 90s) and reruns once; still busy ⇒ `blocking_stage: selftest_busy`, `awaiting_*` semantics, **no attempt consumed**, never routed to `tests_fail`.
- **Reviewers may not invent acceptance (`review_bridge.py`)**: the evidence pack states that fail must cite card text; unstated extra requirements (including demands to rewrite an existing baseline) are not valid grounds, and a `⛔` prohibition must be read as "do not turn A into B" versus "A must not appear".
- Four new self-test cases cover the above.

### "趟" becomes "埭" everywhere in the GUI (1.30.49)

- **Order**: "Every '趟' (a run/attempt) on the GUI should read '埭'."
- **Two sources changed**: 48 occurrences in `aurora_view.py` (track tooltips "第 N 埭 · 还没跑" / "一埭还没跑", the elapsed readout "本埭 / 累计" and its tooltip, status phrases such as "够埭数了", log and report copy — plus the surrounding comments, because comments left alone get copied back next time); and 5 user-visible strings in `aurora.py` (the cancelled tone line, the hazard line, the berth suffix "（第 N 埭）", the report footnote, the docking-note heading).
- **Deliberately untouched**: a "趟" inside a *task description* is text the user wrote into the card, not UI language — rewriting it would be editing their data. The 3 occurrences still visible in `/api/state` are exactly that. CLI-only prompts were also left alone.
- **Measured**: `curl 8870/` now has 0 "趟" and 29 "埭"; `selftest_view.py` 84/84 green.

## 2026-12-03

### Linkage degradation now has reverse tests

- `linkage_guide()` gains an optional `skills_dir` argument used **only** by the self-test; the default path (walk up to the library root's `linkage.manifest.json`) and the library-root declaration are unchanged — deliberately **not** an env var or writable config.
- `selftest.py::_linkage_degrade_probe` adds seven checks: missing manifest → `None`, malformed JSON → `None`, valid manifest without this ship's key → `None` (none of them raises), two valid entries pass `by`/`degraded` through with `source` pointing at the temp path, `task["linkage"]` is assigned **only** inside the `if guide is not None:` body (the `ast` check pins the function, the condition's polarity and the body — an inverted `is None` goes red, not just a comment), with `AURORA_LIBRARY` unset the default path stays the same across working directories, and `linkage_guide` itself reads no environment variable at all — its default branch only calls the pre-existing `_library_manifest()`.

### CRT button highlight follows the arc (1.30.48)

- **Reported**: "When this pill shrinks to nearly a circle, the highlight on top needs to narrow along with it — something like the reference." The reference was an Aqua glass button.
- **The fault was shape, not size**: the old highlight was a fixed-width pill (`left/right:7%;top:3px;height:calc(50% - 4px);border-radius:999px`) filled with a vertical gradient. On a 46px-wide button it measured 38px with 3px of margin — i.e. it spanned the whole crown, its ends reaching the shoulders, and its top edge stayed horizontal instead of following the curve. It read as a lid laid on the sphere.
- **Fix**: draw the highlight as a *circle larger than the button* (`left/right:5%`, `top:-20%`, `height:58%`, `border-radius:50%`) and give `#crt-toggle` `overflow:hidden`, so the top edge is clipped along the rounded arc. Fill it with two radial layers — a core (`ellipse 30% 26%`, white .92) and a halo (`ellipse 58% 46%`, white .40) — fading out toward both ends. Width is now set by the circle's chord: wide button, wide highlight; round button, short highlight, with no second parameter set to maintain.
- **Measured** (CDP on 8870, `aria-pressed=false`): phone 390 — button 46.22×40.28, highlight 39.81×22.97 (after clipping); desktop 1194 — button 37.59×36.08, highlight 32.06×20.44. In both, only an arc remains on top, no horizontal straight edge.
- **Regression**: `selftest_view.py` gains `test_crt_toggle_highlight_follows_the_circle`; 1 of 83 red — the pre-existing `test_view_binds_all_interfaces_by_default` (scratch-repo rule binds to 127.0.0.1 while the test still expects 0.0.0.0; red on HEAD too), unrelated and untouched.

### Each vote/track reading appears once (1.30.47)

- **Reported**: "In `acceptance ▣▣□  2 / 3`, that `2 / 3` says the same thing as the squares before it — redundant? Can it go?"
- **Verdict**: same reading, but not deletable filler. `bar()` draws squares only when `total ≤ 10`; above that no squares are drawn and the number is the *only* reading (the long-standing rule "⛔ half-drawn squares are a lie"). The track row behaves the same. What was actually redundant was the **layout**: `.dots .cnt{margin-left:auto}` pushed the restatement to the far end of the row, ~200px away from the squares (measured gap 3.44618px = .32em, em≈10.77px), so one row read as two independent facts.
- **Fix (as directed: number above 10, hidden otherwise)**: the number no longer always appears — squares speak when they can be drawn, the number speaks only when they cannot. In `bar()` the `.cnt` moved out of the row tail into `body` and is produced only in the `t > 10` branch; `dotsHTML()` emits `used / max` instead of dots when `max > 10`; `.dots .cnt` drops `margin-left:auto` and gains `font-variant-numeric:tabular-nums` so 1 and 11 stop shifting sideways.
- **Result**: `t ≤ 10` — squares only, no number; `t > 10` — "11 / 12" sits where the squares would be; `t = 0` — still "—". No second reading node on the same row any more.
- **Regression**: `selftest_view.py` gains `test_dots_reading_appears_once`; 82 tests green.

## 2026-12-02

### GUI stays still under pinch zoom (1.30.46)

- **Reported** (mobile): "pinching in makes the GUI jump, the container shrink, and a black area show up — the background ends up squeezed into the top-right corner, only part of it visible."
- **The bug was the predicate, not the renderer**: the previous "toolbar pan" guard treated *width unchanged + height change < 150px* as a toolbar. Under pinch, `visualViewport.height = layout height ÷ scale`, so a 1.3× pinch loses 192px and blows past that window — (1) `--stage-h` was rewritten to the zoomed visual height, shrinking the fixed stage from 834 to 642 / 417 and exposing the body's black underneath; (2) `resize()` reallocated the FBO and redrew on every event (the jump); (3) the `1fr` row in `#ui` recomputed (the left column flicker). Three symptoms, one root: reading "the user is zooming" as "the device changed size".
- **Fix**: a `zooming()` predicate — `visualViewport.scale > 1.005`, or two fingers still down (kept 100ms past lift) — with three call sites stepping aside: the stage height setter, `resizeSettled()`, and the pan guard (which also stops writing `last`, so the exit frame is not mistaken for a new size). 500ms after the gesture ends, one `stageSet()` re-runs to cover the "rotated mid-pinch" case. Not applied on desktop: there pinch / Ctrl+wheel is browser page zoom and must not be intercepted.
- **Measured, before vs after** (CDP `Emulation.setPageScaleFactor`, 1194×834@2x): at scale 1.3 the old build resized the stage to 642 and the canvas to 1494×803, and at 2.0 to 417 and 1854×647; the new build holds 834 and 1311×916 at every scale, and returns to the same values at 1.0.
- **Regression**: `selftest_view.py` gains `test_pinch_zoom_does_not_resize_stage` (locks the three step-asides and the closing re-run); 81 tests green. Port 8870 restarted on the new build.

### Usage ledger + deterministic fake model

- **`references/usage-ledger.md` (new)**: the source of truth for per-call accounting. Five purposes (implement / fix / review / organize / probe), cost fixed at write time, a missing price recorded as **unpriced** rather than guessed, and input/output tokens kept apart. Deliberately kept separate from the budget ledger (`ledger.json`) and the command ledger (`evidence/ledger.jsonl`) — four ledgers, never merged.
- **`scripts/usage_ledger.py` (new)**: `record()` appends atomically (temp file + rename, so a crash never leaves half a row); `read_all()` parses line by line and skips bad lines while counting them; `total()` reconciles, including unpriced counts and a per-purpose breakdown; `selfcheck()` carries the reverse case.
- **`scripts/fake_model.py` (new)**: a deterministic fake model. Its reply derives only from `sha256(prompt, model)` — it never reads the clock or a random source, so the same input yields the same output and the same tool-call sequence. Every reply is double-marked `fake: true` / `model.fake` plus a "fake model" note and **must not** enter real card artifacts or evidence as if it were a real reading. `validate()` catches the three bad shapes (missing field / oversized text / no tool calls).
- **Real operations still run for real**: cases that depend on real git, real subprocesses or the real filesystem are not replaced; no fake fixtures posing as git operations, no deleted tests, no weakened assertions, no skipped cases to save time.
- **Verification**: `usage_ledger.py --check` passes 6/6 (including "deliberately drop one row ⇒ the total must disagree" and "a bad line does not affect the rest"); `fake_model.py --check` passes 9/9 (same input same output / different prompt different output / different model different output / marked fake / stable tool sequence / valid reply accepted / three bad shapes caught). Both are wired into `selftest.py` as batch I (6 cases).
- **Paired reading (acceptance item 7)**: the same command was run before and after the fake-model switch — real-model side **1.74 s per probe**, fake-model side **77.4 ms per call** (20 calls in 1.55 s) ⇒ roughly **22× faster**. Case count did not drop: the full `selftest` is **813/813 green**, including the 6 new batch-I cases added by this card.
- **Implementer channel note**: on the first launch `perch run` idled for 5m20s (no echo, no writes), so the work was written by the host. This does not affect the delivery, but it is recorded here so nobody later reads it as "the implementer ran fine".
