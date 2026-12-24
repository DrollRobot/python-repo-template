# Test timing with pytest-timing

## Intent

Full test runs are slow, and new tests are added without a check of what they
cost. Every run must save its timings, so that slow tests can be
found and progress measured without running the suite again.

`pytest-timing` is alpha software with one maintainer. It was tried on its own
branch first, and the user then decided to keep it.

## Goals

- Every pytest run records time, CPU and memory for each test, child processes
  included, and the setup time of shared fixtures.
- Runs are saved under `.local/pytest-timing/`, which git ignores:

  ```
  history.csv                         one row per run
  all/2026-12-23T154512_0fa8def.json  full runs
  all/latest.html                     chart of the newest run in this folder
  not-live/                           one folder per `-m` selection
  partial/                            runs of named files or tests
  ```

- Each folder holds one kind of run, so that runs in it can be compared.

## Non-goals

- Making any test faster.
- Projects made from the template do not get any of this.
- No rules for agents on adding tests yet.

## Constraints

- `pytest-timing` is pinned to 0.4.0 exactly, and `uv.lock` records its hash.
  The user reviews every upgrade, so Dependabot opens no version updates for it.
- The plugin can reach whatever the account running the tests can. The 0.4.0
  wheel was searched before use: it has no network access, starts no processes
  and runs no dynamically built code. The user accepted that check and the
  locked hash in place of isolating the test runs.
- On Windows, 0.4.0 records no memory use, and its CPU time leaves out the
  processes a test starts. `history.csv` leaves `cpu_seconds` blank there. The
  elapsed times are complete. Installing `psutil` would add memory use, but it
  counts only child processes that are still running, and it lists the
  processes several times per test.

## Approaches

- **`pytest-timing`** (picked). It measures child processes and shared
  fixtures, and works with pytest-xdist and pytest 9.2.
- **`pytest-monitor`**. It reports errors for passing tests on pytest 9.2, and
  does not measure child processes.
- **`pytest-reportlog` with `pytest-durations`**. Maintained, but no CPU or
  memory figures.

`pytest-timing` takes one fixed output path from its settings, so each run
would replace the last. A recorder in `tests/timing_recorder.py` sets the path
for each run instead.

## Builder's calls

- File names carry seconds, so that two runs in one minute do not collide.
- `history.csv` has a `finished` column. An interrupted run looks fast, so it
  must be possible to leave it out.
- A run counts as partial when it names files or tests, or uses `-k`,
  `--deselect`, `--ignore`, `--ignore-glob` or `--last-failed`.
- A pytest run started by a test is not recorded. Its cost is part of that
  test's record.
- A run that sets its own `--timing-json-file`, only collects tests, or turns
  the plugin off with `-p no:timing` is left alone.
