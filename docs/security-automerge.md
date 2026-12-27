# Security auto-merge

Two optional features save you the work of patching by hand each time a
dependency gets a security fix.

- `security_automerge`: a Dependabot security pull request that passes CI is
  merged into `main` with no human step. The fix is also brought into
  `develop`.
- `security_autorelease` (needs `security_automerge`): when the fix reaches the
  people who use the package, a patch release goes out with the merge. The
  release is the version bump, the changelog entry, your release scripts and
  the tag.

A project that never releases can use `security_automerge` on its own. Every
pull request that qualifies is then merged with no release.

## How it works

Dependabot opens security pull requests against `main`. A workflow
(`.github/workflows/security-merge.yml`) watches them. It never trusts a pull
request's files as code: the scripts that run are always `main`'s own.

The workflow merges a pull request only when all of this holds:

- Dependabot opened it.
- It changes only `pyproject.toml` and `uv.lock`.
- Every commit on it is Dependabot's or the App's, and signed by GitHub. A
  commit from a person makes it wait for you (below). A commit from another
  bot, or one GitHub did not sign, stops the run with a failure notice (see
  [When something fails](#when-something-fails)).
- Every update in it is a minor or patch update.
- The `CI summary` job passed on its last commit. The audit workflow is not
  counted: it fails while any package in `uv.lock` is vulnerable, and that
  would block two fixes that each clear one of two problems.

These wait for you, and the pull request is left assigned to you:

- Major updates.
- Updates of pytest-timing, which is alpha software.
- GitHub Actions updates.
- Draft pull requests.
- Pull requests that a person pushed a commit to.
- Pull requests that change a file other than `pyproject.toml` and `uv.lock`.
- A package that `uv.lock` lists more than once and that the pull request
  changes.
- Pull requests where GitHub cuts short its list of commits or files, so they
  cannot be checked.
- With `security_autorelease`, a pull request that needs a release when `main`
  has no release tag yet, or its version in `pyproject.toml` differs from the
  last tag. A manual release clears both.
- A pull request that carries a version bump but needs no release.

The workflow comments, with the reason, on a pull request that waits because
of the release rules: no release tag, a version that differs from the last tag,
other commits on `main` since the last release, or a version bump with no
release. The other waits get no comment; the run's log names them. It posts
each kind of comment once ("waits", and "conflict" below), not once per run.

### Releases

With `security_autorelease`, a release is needed only when the fix reaches
users:

- Project with a container job: a package inside the image changes.
- Any other project: a requirement in `[project]` dependencies changes.

Otherwise the pull request is merged with no release. When a release is needed,
the workflow adds one commit to the pull request: the new patch version and
the changelog entry. CI then runs again on exactly what will be released. After
the merge, the workflow tags the release and runs `scripts/release/post_tag.py`
if it exists.

If `main` holds a commit since the last tag that did not come from a Dependabot
pull request, the pull request stays open and the workflow comments once to say
why. The next manual release clears that.

In a project with a container job, a merge with no release never moves the
image tag of a released version. With `security_autorelease`, `image.yml`
publishes nothing on that push, since such a merge changes nothing in the image.
With only `security_automerge`, it pushes the new image under its commit tag
only, and points the jobs at it.

### When main moves

When `main` changes (a manual release, or another security merge), the
workflow merges `main` into each open security pull request itself. If the pull
request already holds its release commit, the workflow first undoes that commit
with a revert commit, then merges `main`, then adds a new release commit with
the next version. This is how two fixes in a row get two different versions.

A run can stop quietly: its pull request moved on, or `main` moved, or the
pull request closed. That is not a failure. The newer run does the work.

### Merge-back into develop

The merge to `main` starts a run that tags the release, runs
`scripts/release/post_tag.py`, and merges `main` back into `develop` through a
pull request on a `security-merge-back/...` branch. The pull request merges
itself once CI passes. If only `CHANGELOG.md` conflicts, the workflow
resolves it: your unreleased entries stay under `[Unreleased]` and the new
release section goes below them. If the tag is not made, the next push to
`main`, or a manual run of the workflow, makes it.

Before a manual release, pull `main` and `develop`. The workflow may have
released since you last looked, and a merge-back pull request may still be
open.

### On ghe.com

The workflow and both scripts are written to work with a repo on
`<org>.ghe.com`, but have not been run there. These points are not confirmed:

- Dependabot security updates run there.
- The `actions/create-github-app-token` action works there.
- Commit addresses end in `users.noreply.<org>.ghe.com`.
- `scripts/github_settings.py` can register the App and find the id of the
  GitHub Actions app.

## Turn it on

1. Turn on the `security_automerge` and `security_autorelease` features in
  .template.toml.
2. Run the settings script, from the project's checkout. `gh` must be logged in.

   ```bash
   uv run scripts/github_settings.py
   ```

   It turns on Dependabot alerts and security updates, allows squash merges and
   merge commits, and turns on Issues, where failure notices go. On public repos
   it creates the rulesets it owns, or updates them when they differ from what
   it sets. Private repos on GitHub Free have no rulesets, so it skips them and
   says so.

   It asks `y/n` before each change and shows the `gh` command it runs.
   Settings that already match are not asked about. Answering `n` stops the
   script, and it lists the changes it already made. `-y` answers every `y/n`
   prompt.

3. Reply `y` when it asks to register a GitHub App. It needs two pages in a
   browser on this computer. For each, the script prints the page's address
   and asks `[o]pen in browser / [d]one`. `o` opens the page. You can also
   copy the address into a browser yourself. Answer `d` once you are done on
   the page. `-y` does not answer these prompts.

   - The first page shows the App's settings filled in. Click "Create".
   - The second page installs the App. Install it on this repo.

   The script stores the App's client id as the repo variable
   `RELEASE_APP_CLIENT_ID` (and its id as `RELEASE_APP_ID`) and its private key
   as the repo secret `RELEASE_APP_PRIVATE_KEY`. The key never touches your
   disk. The App has no
   permission to change workflow files.

`new_release.py` runs the settings script on each release, and passes on its
`-y`. `template_sync.py` runs it after `new` and `update`. If it fails or is
stopped there, it prints the error and carries on. Right after `new` the GitHub repo usually does
not exist yet, so that error is expected.

Nothing runs until two things are true: the workflow file is on `main`, and the
`RELEASE_APP_CLIENT_ID` variable exists. GitHub runs this kind of workflow from
`main`. So the first manual release after you turn the features on is the one
that starts it.

## The release-script rule

The workflow runs your optional scripts in `scripts/release/` (`build.py`,
`pre_tag.py`, `post_tag.py`) with the runner's plain Python, in a job that holds
the App's token. The workflow takes `GH_TOKEN` and `GITHUB_TOKEN` out of the
script's environment. That stops a script from using the token by accident, but
not a script that goes looking for it. The real guard is the rule below:
release scripts run no third-party package. Each script must:

- use only the standard library and the project's own `scripts/` helpers;
- never call `uv`, `pip` or anything that installs or builds dependencies;
- parse on Python 3.11 and use only its standard library. The runner's Python
  is not pinned, so the scripts keep to the oldest version the template
  supports.

A test, `tests/test_release_scripts_stdlib.py`, fails when a release script
imports anything else or does not parse on Python 3.11. Ruff formats the
scripts for Python 3.11. `new_release.py` runs the same scripts, so they behave
the same in both places.

## Add your own steps

Every job that holds the App's token has a marked place for your own steps. Look
for this comment in `.github/workflows/security-merge.yml`:

```yaml
# --- project steps: add your own here (for example a cloud sign-in) ---
# --- end of project steps ---
```

Steps there run after the token is made. In the `publish` job they run before
`pre_tag.py`; in the `tag` job, before `post_tag.py`. The workflow is a
`merge` file, so your steps survive template updates. Each job's token holds
only the permissions that job's own commands need (its `permission-*` lines);
a step of yours that uses the token may need one more there.

Example: sign in to Azure so a release script can upload to it. The script
uses the runner's cloud sign-in, not the App's token. Add the
permission to that job's `permissions` block, and the step at the marker:

```yaml
    permissions:
      contents: read
      id-token: write

    steps:
      # ... earlier steps ...

      # --- project steps: add your own here (for example a cloud sign-in) ---
      - name: Sign in to Azure
        uses: azure/login@a641126d1b8aa4d1fa005f4f92df94a3a4c4c906 # v3.1.0
        with:
          client-id: ${{ vars.AZURE_CLIENT_ID }}
          tenant-id: ${{ vars.AZURE_TENANT_ID }}
          subscription-id: ${{ vars.AZURE_SUBSCRIPTION_ID }}
      # --- end of project steps ---
```

Pin the action to a commit, as the other steps do. The cloud side must trust
this repo's workflow. Do the same in each job whose script needs the sign-in.

## When something fails

A failed run opens an issue titled "Security auto-merge failed". It is assigned
to the repo owner when the owner is a user. Later failures add a comment to
the open issue. The comment names the failed run. Open the run and read the
failed step.

What the common causes mean:

- **The step that makes the App's token failed.** The variable or the secret is
  missing, or the App is no longer installed on the repo. Run
  `uv run scripts/github_settings.py` again. It registers the App when the
  variable or the secret is missing, and warns when the App is not installed.
  To start over with a new App, delete the `RELEASE_APP_CLIENT_ID` variable and
  run the script again. Or install the App again from its page under your
  GitHub developer settings.
- **A conflict.** Merging `main` into a security pull request hit a conflict
  the workflow cannot resolve. It comments on the pull request. Resolve it
  yourself, or close the pull request and let Dependabot open a new one.
- **CI failed, or did not finish.** The pull request breaks the build or the
  tests, or the `CI summary` job did not report within 30 minutes. Fix it on
  the pull request branch, or close it. Once a person pushes a commit, the
  workflow no longer merges that pull request. Merge it yourself.
- **A commit from another bot, or not signed by GitHub.** The publish step
  refuses to merge a pull request with such a commit, and the run fails. Read
  the pull request yourself. Merge it by hand, or close it and let Dependabot
  open a new one.
- **A release script failed.** `build.py`, `pre_tag.py` or `post_tag.py` exited
  with an error, and the failed step names it. Fix the script on `main`. A
  failure in `build.py` or `pre_tag.py` happens before the merge. A failure in
  `post_tag.py` happens after the merge and the tag, so the release exists:
  finish what the script does by hand.
- **A merge-back conflict outside `CHANGELOG.md`.** `develop` changed the same
  lines as the release, usually in `uv.lock` or the version. The workflow
  stops before it pushes anything or opens a pull request. Merge `main` into
  `develop` yourself.
- **A merge-back pull request that stays open.** The `security-merge-back/...`
  pull request is open when its `CI summary` job fails or does not report
  within 30 minutes. Fix it, or merge `main` into `develop` yourself and
  close it.
