# Contributing

- Start changes with a concrete failure or missing behavior.
- Keep judge logic in executable scripts, not duplicate prose.
- Add a negative selftest for every release gate.
- Do not weaken an existing check just to make a fixture pass.
- Never commit secrets or proprietary evidence.
- Run `python3 scripts/selftest.py` before delivery.


## Layout must not leak into fixtures

Selftests run on machines that are not the author's, so no fixture may assume the
shape of the checkout:

- **Never inject `str(SKILL_ROOT)`／`str(LIB_ROOT)` and expect a redaction rule to
  match.** The rule matches fixed fingerprints (`/Users/`, the library name, date
  shapes); CI checks out under `/home/runner/work/...`, so nothing matches, the gate
  stays green and the case turns falsely red. Inject a literal fingerprint the rule
  really recognises.
- **Temporary worktrees go under a path with no spaces** (e.g. `<tmp>/<name>/`), and
  the checkout must stay **two levels deep**: `SKILL_ROOT = Path(__file__).parents[1]`,
  so a one-level clone pushes the root up to `/`.
- **A shallow clone changes what `git log`／`merge-base` can see**: gate logic that
  diffs against a base has to fetch that base explicitly.
- **A case that can only pass on the author's machine** (a CLI seat that is not
  installed, a desktop session, a local channel config) must `skip_test(...)` with a
  stated reason — never assert something that is always true.
