# pytest-timing as a template feature

## Intent

The template saves the time, CPU and memory of each of its own tests. Projects
must be able to turn on the same thing, so that slow tests can be found in them
too. This replaces the non-goal in `2026-12-23-test-timing-design.md` that
projects get none of it.

## Goals

- A feature named `pytest_timing`. `new` and `update` ask about it. It is off by
  default.
- A project with it on saves its test runs exactly as the template does, under
  `.local/pytest-timing/`.
- It works in a project whose `tests/conftest.py` defines its own
  `pytest_configure`, as one existing project does.
- A project with it off has no pytest-timing dependency, file, Dependabot rule or
  instructions.
- No new version of pytest-timing is merged before a person has reviewed it.

## Non-goals

- Changing what is recorded, or deleting old runs.
- Moving any existing project to the feature.
- Turning a feature on after the update that introduced it. `docs/configuration.md`
  already gives the steps by hand.

## Constraints

- `pytest-timing` stays pinned to 0.4.0 exactly, in the template. Projects get an
  upgrade when they sync, after the user has reviewed it.
- The template keeps recording its own runs.
- Agents propose changes to `AGENTS.TESTING.md` with `review-drafts`. The user
  applies them.

## Approaches

How projects get it:

- **A feature, off by default** (picked). A project takes on alpha software only
  by asking for it.
- **Part of the base set.** Every project would get an alpha dependency with one
  maintainer.

How `tests/conftest.py` connects the recorder:

- **`pytest_plugins = ["tests.timing_recorder"]`** (picked). pytest registers the
  recorder as a separate plugin, so its hooks and the project's own both run.
- **Import the two hooks**, as now. A project's own `pytest_configure` replaces
  the imported one. No run is saved, and ruff reports F811.
- **Have each project call the recorder from its own hook.** Every such project
  would need an edit by hand.

How security updates wait for review:

- **Name the package in `security_release.py`** (picked). The script already
  leaves 0.4 to 0.5 for a person, because it treats a minor update below 1.0 as
  major. Only a 0.4.x patch would be merged automatically.
- **Make every `==` pin wait.** A project that pins its own dependencies would
  stop getting automatic security fixes for them.

## Builder's calls

- Both recorder files are managed files.
- The instructions for reading the timings move from the template's
  `docs/development.md` to `AGENTS.TESTING.md`, in a block for the feature. Every
  project has that file, and the template's page links to it.
- The rule in `security_release.py` is not tied to the feature. It does nothing in
  a project without the package.

## Known limits

- CI on a Dependabot pull request installs and runs the new version before anyone
  has reviewed it. That is so for every dependency.
- A project may set `pytest_plugins` itself. It must keep one list that holds both,
  because a second assignment replaces the first. A comment in `tests/conftest.py`
  says so. None of the five existing projects sets it.
- On Windows, pytest-timing 0.4.0 records no memory use, and its CPU time leaves
  out the processes a test starts.
- `update` can report a conflict in `tests/conftest.py` when the project has code
  below its imports. In a trial on a copy of an existing project, keeping both sides
  resolves it.
