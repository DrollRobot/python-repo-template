# Design: automatic merge and release of Dependabot security fixes

Date: 2026-12-12

## Intent

Patching every project by hand each time a dependency gets a security fix
takes time, and the fixes wait until someone does it. This design adds two optional template features. With
them, a project merges a Dependabot security pull request on its own once CI
passes, and cuts a patch release on its own when the fix reaches the package's
users.

Goal: less work, faster fixes. One-time setup per repo is acceptable. Any manual
step per fix defeats the purpose.

## Goals

- A Dependabot security pull request for a Python package that passes CI is
  merged into `main` with no human step.
- When the fix reaches the package's users, a patch release (version bump,
  changelog entry, the project's own release scripts, tag) goes out with the
  merge, with no human step. When it does not (for example, a dev tool), the
  fix is merged with no release.
- The fix reaches `develop` as well as `main`.
- The GitHub repo settings that the feature depends on, including the GitHub
  App, are set up by the project's own script, not by hand in the web page.
- Projects that never release can use the merge part on its own.
- Works on every GitHub plan, including Free, for public and private repos.
- Downstream projects can add their own steps (for example, a cloud sign-in)
  to the workflows and still receive template updates.

## Non-goals

- Routine (non-security) Dependabot pull requests. They target `develop` and
  stay manual.
- Security updates to GitHub Actions. They stay for the maintainer to merge (see
  Which pull requests it merges).
- Publishing to a package index. The release ends where `new_release.py` ends
  today: tag pushed, project release scripts run.
- A scheduled job that checks the settings.
- Changes to any specific downstream project.

## Anti-goals (failure even if it works)

- The App token is present in a job that runs the updated dependency's code or
  the project's tools. A hijacked package release could then use it.
- Code reaches `main` without CI passing on the exact commit that is merged.
- A release ships anything other than the last release plus the security fix.
- The feature breaks the manual release flow (`new_release.py`).
- A missing `gh` login stops a release or a sync. It must print a loud error and
  let the caller carry on.
- A failure in the automation goes unnoticed.
- An image tag in the registry ends up naming a different image than the one
  released under that version.

## Facts that shape the design

- Dependabot opens security pull requests against the default branch. In
  projects made from this template, that is `main`, the branch that takes
  releases. A `dependabot.yml` block with
  `target-branch: develop` does not apply to them. They take their settings
  (assignee, private registry) from a block for the default branch, if one
  exists.
- `main` holds only released code.
- Dependabot security updates are a per-repo GitHub setting. They need the
  dependency graph and Dependabot alerts turned on first.
- On the GitHub Free plan, private repos get neither rulesets, branch
  protection nor environment protection rules. Public repos get rulesets. No
  workflow trigger is tied to a plan.
- Workflows started by Dependabot on `pull_request` and `push` get a read-only
  `GITHUB_TOKEN` and no Actions secrets. A `pull_request_target` workflow gets
  a normal token and secrets when the pull request's base branch was not
  created by Dependabot, which holds for `main`. GitHub runs
  `pull_request_target` workflows from the copy on `main`, so the feature does
  nothing until the workflow file reaches `main` with a manual release.
- Pushes and merges made with `GITHUB_TOKEN` do not start other workflows. A
  GitHub App token is needed so that the App's pushes start CI.
- Dependabot stops rebasing its pull request once anyone else pushes a commit
  to it.
- An App needs the "Workflows" permission to change files under
  `.github/workflows`. That permission lets anyone holding the key rewrite any
  workflow, and a workflow can read every secret in the repo.
- A GitHub App can be registered from a manifest: the script opens a GitHub
  page with the App's settings filled in, the maintainer clicks "Create", and GitHub
  hands the script a one-time code. The script trades the code for the App's
  id, client id and private key. All of it must finish within one hour. The
  first install of the App on a repo likely needs one more browser click.
- One account can register at most 100 GitHub Apps.
- Users of a library never get its `uv.lock`. Their own project picks versions
  from the ranges in `[project]` dependencies. A container image holds the
  project and its runtime packages at the versions `uv.lock` lists, without the
  dev groups.
- `image.yml` publishes an image on every push to `main`, tagged with the
  version in `pyproject.toml`, and points the container jobs at it.
- Releases today are cut on the maintainer's machine by `scripts/new_release.py`. It
  runs the optional project scripts `scripts/release/pre_tag.py`, `build.py`
  and `post_tag.py` with `uv run`. `uv run` is only there so that a script can
  import the project's environment. Scripts that use only the standard library
  run the same under plain Python.

## Approaches considered

**A. GitHub auto-merge, gated by a ruleset on `main`.** Dropped: private repos on
the Free plan have no rulesets, so auto-merge has nothing to wait for.

**B. A `workflow_run` workflow that merges after CI completes.** Dropped: GitHub's
docs do not say what token and secrets `workflow_run` gets when the first
workflow was started by Dependabot.

**C. A scheduled job, once a day, that handles the oldest green pull request.**
Dropped: up to a day of delay per fix. Its one advantage, handling one release
at a time, is covered in D below by redoing the version bump when `main` moves.

**D. A `pull_request_target` workflow that waits for CI, then merges (chosen).**
Starts when Dependabot opens or updates a security pull request against
`main`, and when `main` moves. Works on every plan and repo type. Its token and
secrets behavior is documented. Our code enforces the "CI passed" rule, backed
by rulesets on public repos.

## Design

### Two template features

In `template.toml`, both `default = false`:

- `security_automerge`: the settings script, the merge workflow, the
  `dependabot.yml` block for `main`, and the merge-back to `develop`.
- `security_autorelease`: `requires = ["security_automerge"]`. The release
  commit, the tag and the project release scripts.

New workflow files are classified `merge`, as the existing workflows are, so
projects can add steps and still get template changes.

### Credential: one GitHub App per repo

Each repo gets its own App, created by the settings script. The private key's
only copy is that repo's Actions secret, so no key is stored anywhere else, and
a leaked key works in that repo only.

Permissions:

- Contents: read and write (push the release commit to the pull request
  branch, create the tag, merge).
- Pull requests: read and write (merge, open the merge-back pull request,
  comment).
- Issues: read and write (failure notices).
- Checks and commit statuses: read (wait for CI).
- No "Workflows" permission.

The repo holds the App's client id as the Actions variable
`RELEASE_APP_CLIENT_ID` and its private key as the Actions secret
`RELEASE_APP_PRIVATE_KEY`. These names differ from the private-dependency App's,
so that each App holds only the permissions it needs. Workflows mint a
short-lived token with `actions/create-github-app-token`, pinned to a commit as
`ci.yml` does. Each job's token asks only for the permissions that job's
commands need. The workflow does nothing while the variable is unset.

### Settings script (`security_automerge`)

A managed script in the project, `scripts/github_settings.py`. It makes the
GitHub repo match what the feature needs, using the maintainer's own `gh` login:

1. Dependency graph, Dependabot alerts and Dependabot security updates: on.
2. Squash merges and merge commits: both allowed. Issues: on, since the
   failure notices are issues.
3. The App: if the variable or the secret is missing, it registers a new App
   from a manifest (user or organization, whichever owns the repo), with the
   permissions above and the webhook turned off. It writes the private key
   straight into the repo secret with `gh secret set`, never to disk, sets the
   variable, and opens the App's install page for the repo. It does this only
   when run in a terminal and after asking. Otherwise it reports the App as
   missing (design call: an App registration should not start unasked in the
   middle of a sync or release).
4. Public repos only, rulesets owned by the script and found by name. The
   script creates them if missing, updates them when they differ from what it
   sets (such as a new App in the bypass list), and leaves other rulesets
   alone. Only GitHub Actions may report the CI summary check:
   - `main`: changes need a pull request, up to date with `main`, and a passing
     CI summary check. Repo admins may bypass, so `new_release.py` keeps
     working. The App may not.
   - `develop`: changes need a pull request and a passing CI summary check.
     Repo admins may bypass. The App may not.
   - `v*` tags, creating: only repo admins and the App.
   - `v*` tags, updating or deleting: nobody. A separate ruleset, because an
     account exempt from a ruleset is exempt from every rule in it.
   On private repos on Free it skips them and says so.

It prints what it changed. It exits non-zero with a loud error when it cannot
finish: `gh` missing, `gh` not logged in, the GitHub repo not found (for
example, before the first push), or the login lacks admin rights.

Callers:

- **By hand**: `uv run scripts/github_settings.py`. For projects that never
  release, and for first-time App setup.
- **`new_release.py`**: runs it when the file exists, near the start. On
  failure it prints the error and carries on with the release.
- **`template_sync.py`**: runs it in the project after `new` and after
  `update`, when the project has the feature. On failure it prints the error
  and carries on. At `new` the GitHub repo usually does not exist yet, so the
  error is expected there.

### `dependabot.yml` block for `main` (`security_automerge`)

A second `uv` block with `target-branch: main` and
`open-pull-requests-limit: 0`, so it opens no version updates. Security updates
take their settings from it: the assignee and, with `private_repo_deps`, the
private registry. The existing block keeps sending version updates to
`develop`.

### Which pull requests it merges

All must hold. Otherwise the pull request waits for the maintainer, assigned to them.

- Dependabot opened it.
- It targets `main`. Version updates are turned off for `main`, so every
  Dependabot pull request there is a security update.
- Dependabot's commits change only `pyproject.toml` and `uv.lock`. Security
  updates to GitHub Actions wait for the maintainer, because merging them needs the
  "Workflows" permission.
- Every commit on it is Dependabot's or the App's, as GitHub reports it, so no
  human pushed to it.
- Every update in it is minor or patch. Major updates wait for the maintainer,
  because a major version can break the project in ways tests miss.
- The CI summary job passed on its last commit. The audit workflow is not
  counted. `uv audit` fails when `uv.lock` lists any vulnerable package, also
  one the pull request does not change. With two vulnerable packages, each pull
  request fixes one and still lists the other, so neither would pass. The audit
  still runs and shows on the pull request.

The CI matrix job names change with the OS and Python lists, so `ci.yml` gets
one summary job that depends on all other jobs. The workflow and the rulesets
use that job's name.

### When it releases (`security_autorelease`)

A release is needed only when the fix reaches the people or jobs that use the
package:

- **Project with `container_job`:** when the fix changes a package inside the
  image. The workflow compares `uv export` without the dev groups between the
  pull request and `main`.
- **Any other project:** when a requirement in `[project]` dependencies changes.

Then:

- **No release needed:** the pull request is merged with no release.
- **Release needed:** it releases, if every commit on `main` since the last tag
  came from a Dependabot pull request, as GitHub reports it (not by author
  name, which anyone who can push can fake).
- **Release needed, but `main` holds another commit since the last tag:** the
  pull request stays open, and the workflow comments once to say why. This
  happens only if the maintainer pushed to `main` without a release. After the next
  manual release, the workflow carries on.

With only `security_automerge`, every qualifying pull request is merged with no
release.

### The flow

One workflow, `security-merge.yml`. Triggers: `pull_request_target` (opened,
reopened, synchronize) on pull requests into `main`; `push` to `main`;
`workflow_dispatch`. Jobs are split by trust:

- **Select** (read-only token, no secrets): find the qualifying pull request,
  decide whether it needs a release.
- **Prepare** (no secrets): runs project tools (`uv`). Works out the next patch
  version from the last tag, sets it in `pyproject.toml` and `uv.lock`, and
  writes the changelog entries. Never installs or builds dependencies.
- **Publish** (App token, runs no project tools):
  1. When a release is needed and the pull request has no release commit yet:
     runs `scripts/release/build.py --version X.Y.Z` if it exists, checks that
     the release commit changes only `pyproject.toml`, `uv.lock`,
     `CHANGELOG.md` and the files `build.py` changed, and pushes it to the pull
     request branch. CI then runs again on exactly what will be released. That
     push starts a new run, which carries on from step 2.
  2. Waits for the CI summary job on the pull request's last commit.
  3. Runs the project steps, then `scripts/release/pre_tag.py --version X.Y.Z`
     if it exists.
  4. Squash-merges with `--match-head-commit`, so a commit pushed meanwhile
     makes GitHub refuse the merge.
  5. Tags the merged commit `vX.Y.Z` (annotated) and pushes the tag.
  6. Runs `scripts/release/post_tag.py --version X.Y.Z` if it exists.
- **Merge back** (App token, runs no project tools): see Merging back into
  `develop`.

A release on `main` is one commit: the update, the version bump and the
changelog together.

**When `main` moves** while a pull request with a release commit is open (for
example, a manual release or another security merge), Dependabot no longer
rebases it. The `push` trigger makes the workflow undo the release commit with a
revert commit first, since a merge over it always conflicts, then merge `main`
into the pull request branch and make a new release commit with the next version
and changelog. This is also how two security fixes in a row get two different
versions.

**Concurrency:** one run per pull request at a time. A newer run for the same
pull request cancels the older one. Publishing and merging back run one at a
time per repo.

**Project steps:** each job that holds the App token has a marked place where a
project adds its own steps and permissions, such as signing in to a cloud
provider that its release scripts upload to.

**Release scripts** run with the runner's Python, not `uv run`, so no dependency
code runs while the App token is present. Their rule, written in
AGENTS.RELEASING.md and the `new_release.py` docstring: use only the standard
library and the project's own `scripts/` helpers, and never call `uv`, `pip` or
anything that installs or builds dependencies. A test checks that
`scripts/release/*.py` import only standard library modules and sibling
scripts.

### Changelog

On `main`, `[Unreleased]` is always empty. The release adds a section below it:
`## [X.Y.Z] - <date> - Automated release: Dependabot Security update`, following the
changelog rules in AGENTS.RELEASING.md. It holds one Security entry per package, such
as `- Updates requests from 2.31.0 to 2.32.4 to fix PYSEC-2026-1872.`:

- The versions come from `uv.lock` on `main` and on the pull request.
- The ids are the advisories the update fixes in that package, found by running
  `uv audit` on the old and the new lockfile. When `uv audit` knows none, the entry
  ends at the versions.
- The packages listed are those with a fixed advisory, and the packages whose
  change makes the release: a changed `[project]` requirement, or with a
  container, a changed package in the image.
- A changed requirement whose locked version stayed the same gets an entry that
  names the old and new requirement.
- If nothing is left to list, the section holds one generic entry. A missing
  changelog detail never holds back the release, so users still get the fix.

It also updates the link references at the bottom of the file.

### Merging back into `develop`

After a merge to `main` (with or without a release), the workflow brings `main`
into `develop` through a pull request:

- **`CHANGELOG.md`** conflicts whenever `develop` has unreleased entries. The
  right answer is always the same, so the script resolves it: the maintainer's
  entries stay under `[Unreleased]`, and the new release section goes below
  them.
- **`uv.lock`** conflicts if `develop` changed the same package since the last
  release. The script cannot resolve that safely.
- **The version in `pyproject.toml`** merges cleanly unless the maintainer edited it
  on `develop`.

If the only conflict is the changelog, or there is none, the workflow makes the
merge on a new branch, opens a pull request to `develop`, and merges it with a
merge commit once the CI summary job passes. The merge commit keeps `main`'s
history in `develop`, so the next manual release merges cleanly. For any other
conflict, or a CI failure, it leaves the pull request open and posts a failure
notice.

### Container image (`container_job`)

`image.yml` never moves a version tag on a push to `main` when the registry
already has an image tagged with that version. With `security_autorelease`, it
skips publishing: a merge with no release then leaves the released image and the
jobs alone. With the release rule above, a merge with no release never changes
the packages in the image, so nothing is lost. With only `security_automerge`, a
merge can change the image's packages without a release, so it pushes the new
image under its commit tag only and points the jobs at it.

### Failure notices

GitHub emails a failed workflow run to the account that started it. Here that is
the App, so the maintainer would get nothing. Each job ends with a step that runs only
on failure. It opens an issue assigned to the repo owner, or adds a comment to
the open one, naming the failed run (design call). Pull requests left for the
maintainer are assigned to them, and GitHub notifies them of the assignment.

### Documentation

- A template docs page, `docs/security-automerge.md`, linked from the docs
  index: turning on the features, running the settings script, the two browser
  clicks for the App, that the workflow starts working once it reaches `main`,
  the release-script rule, and where to add project steps (with a cloud sign-in
  as the example).
- AGENTS.RELEASING.md: before a manual release, pull `main` and `develop`, and
  check for an open merge-back pull request, because the workflow may have
  released since. In a `<template-only feature="security_automerge">` block.
- The child README mentions the automatic releases where the feature is on.

## Left to the builder

- How `template_sync.py` learns to run a project command after `new` and
  `update` for one feature (a manifest key or code), in line with how
  `[new].bootstrap` works today.
- How the settings script receives the manifest code (for example, a local web
  server on `localhost` as the redirect), and whether the first install can be
  done by API.
- How to set the version in `uv.lock` without installing or building
  dependencies, and how the prepare job hands its result to the publish job.
- How `security_release` logic shares code with `new_release.py`, given that
  scripts must not import each other (`tests/test_scripts_stand_alone.py`).
- How the publish job waits for CI, and its time limit.
- Confirming that two `uv` blocks with different `target-branch` values are
  allowed in one `dependabot.yml`, and that Dependabot security updates support
  `uv`.
- Workflow, job and ruleset names, and test layout, following AGENTS.TESTING.md
  (unit tests with throwaway git repos and a fake GitHub API).
