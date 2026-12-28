# GitHub settings for every project, and access to private libraries

## Intent

`scripts/github_settings.py` sets up a project's GitHub repo. Only projects with the
`security_automerge` feature get it, but most of its settings are useful in every project.
Every project should get the right GitHub settings without anyone clicking through GitHub's
pages.

A project whose dependencies include a private library also needs credentials, so that CI and
Dependabot can read that library. Setting them up is a long manual procedure today
(`docs/private-dependencies.md`). The script should do as much of it as GitHub allows.

Two terms used below, to be added to `GLOSSARY.md`:

- **Library**: a private repo that other projects depend on through git.
- **Consumer**: a project that depends on a library.

## Goals

- Every project gets the script.
- The script reads the project config (`.template.toml`) and applies the settings of the
  features that are on.
- A docs page has a table of every setting, then a description of each.
- Two new commands set up access to a private library: `share-library`, run in the library's
  repo, and `add-library`, run in the consumer's repo.
- Libraries and consumers can be on github.com or ghe.com, in personal accounts or in
  organizations, in any combination.

## Non-goals

- Turning down single settings. The settings are all or nothing: answering `n` stops the
  script, as it does today.
- Searching the project's dependencies for private libraries. The developer runs `add-library`
  when it is needed.
- Undoing settings when a feature is turned off. One exception is under "Rulesets".
- Editing the workflows or `dependabot.yml` from the script. The developer fills them in, as they
  do today.
- A command that removes a library from a consumer. The docs describe the manual steps.
- GitHub's organization setting that gives Dependabot access without a PAT. It covers only
  libraries in the consumer's own organization, so a PAT is needed anyway.
- Git dependencies with SSH addresses. The workflows support only `https://` today.

## Constraints

- Scripts stand alone: standard library only, and no code shared between scripts.
- The script already works with repos on ghe.com
  (`design/2026-12-27-ghe-com-hosts-design.md`). That design leaves private dependencies on
  ghe.com out, and this one adds them.
- There is no ghe.com repo to test on. Everything here is built first and tested later.
- A private App can be installed only on the account that owns it.
- An App token covers one account.
- A fine-grained PAT covers one account. It can be created only on GitHub's website. Someone who
  is only a collaborator on a repo cannot create one for it.
- An organization can block fine-grained PATs, or require an owner to approve each one. Until it
  is approved, a PAT cannot read private repos.
- An App can have 25 private keys. GitHub creates more keys only on its website.
- A secret never goes on a command line, into the output, or into a file the script writes.

## Approaches

### Which App a consumer uses

- **One App per library, with a separate key for each consumer** (picked). The App belongs to
  the library's account, where a private App has to be. The library's admin makes the keys. The
  consumer's developer needs no rights on the library's account.
- **One App per consumer.** No key files to download. It needs a separate App for each library
  account, and an admin of that account for each new consumer.
- **One App for all libraries.** The fewest Apps. A leaked key exposes every library, and a
  private App cannot cover more than one account.

### Where the commands go

- **In `github_settings.py`** (picked). Every project gets the script, so any library can run
  `share-library`. App creation stays in one place.
- **In a second script.** App creation, prompts and `gh` handling would exist twice.
- **One run from the consumer that sets up both sides.** That person would need admin rights on
  both accounts.

## The plain run

```
uv run scripts/github_settings.py [-y]
```

It applies the settings for all projects first, then those of each feature that is on. It runs
after `template_sync.py new` and `update`, and during `new_release.py`, as it does today.

| Setting | Applies when |
| --- | --- |
| Dependabot alerts | always |
| Dependabot security updates | always |
| Ruleset `main`: pull request, passing `CI summary`, up to date with `main` | always, if the plan has rulesets |
| Ruleset `develop`: pull request, passing `CI summary` | always, if the plan has rulesets |
| Ruleset `tag create`: only admins create `v*` tags | always, if the plan has rulesets |
| Ruleset `tag protect`: nobody moves or deletes `v*` tags | always, if the plan has rulesets |
| Squash merges and merge commits allowed | `security_automerge` |
| Issues on | `security_automerge` |
| Release App registered, and exempt from `tag create` | `security_automerge` |
| Pages source set to "GitHub Actions" (new) | `github_pages` |
| Private vulnerability reporting (new) | `security_policy`, public repos only |

### Reading the features

- The script reads `[features]` in the project config, at each path `template_sync.py` accepts.
  `new` and `update` write every feature there, so one that is not listed counts as off.
  `github_pages` also needs `mkdocs` to be on.
- A repo with no project config gets only the settings that always apply. The config can be missing
  from a clone, because `template_sync.py` allows it to be kept out of git. So when the config is
  missing and the repo has a release App, `tag create` is left alone. Changing it would stop
  automatic releases.
- In the template's own repo every feature's settings apply, as they do today. Otherwise the
  script would remove the template's release App from its `tag create` ruleset. A template-only
  block in the script handles this.
- A repo with no `origin` remote is skipped with a message and exit code 0, because an offline
  project now has the script too.

### Rulesets

- The names change from `security-automerge: <name>` to `template: <name>`.
- A ruleset with the old name is updated in place, by its id, to the new name and content. It is
  never created a second time.
- If both names exist, the script updates the one with the new name and warns about the other.
- When the project config says `security_automerge` is off, `tag create` exempts only admins.
  Turning the feature off therefore removes the App from it on the next run.
- When `security_automerge` is on but the App's id is unknown, `tag create` is left alone and
  the script warns.

### Dependabot security updates in every project

GitHub opens security pull requests against `main`. They take their assignee and registries from
the `uv` entry in `dependabot.yml` that has no `target-branch`. That entry ships only with
`security_automerge` today, and will ship to every project. The docs say that without
`security_automerge` the developer merges the pull request, then merges `main` into `develop`.

### Template changes

- The script and its tests move to `[base]` managed.
- `[base]` gains `after_sync`, which only features can have today. This needs
  `manifest_format = 9`. Base commands run before feature commands.
- `[new].next_steps` gains a line that says to run the script once the repo is on GitHub.
- Text that is gated by `security_automerge` only because of this script loses that gate, such
  as the vulture entry in `pyproject.toml`.

## Sharing a library

```
uv run scripts/github_settings.py share-library
```

Run in the library's repo, by an admin of the account that owns it. It does not depend on any
feature.

1. If the library has no read App, the script registers one on the library's account, with the
   same browser steps as the release App. The App is private and has Contents: read-only. It is
   installed on this library only.
2. The script stores the App's client id and slug as variables in the library's repo, so that
   later runs find the App. It discards the key GitHub returns with the new App, because each
   consumer gets its own.
3. It opens the App's page, where the user generates and downloads a key for one consumer.
4. It prints the `add-library` command to run in the consumer's repo, with the library and
   client id filled in. It also prints the address of GitHub's PAT form with the fields filled in,
   for when the library's side has to create the consumer's Dependabot PAT.

Each later consumer repeats steps 3 and 4.

## Adding a library to a consumer

```
uv run scripts/github_settings.py add-library [HOST/]OWNER/LIBRARY --client-id ID --key-file PATH
```

Run in the consumer's repo. It needs `private_repo_deps` to be on, and stops with a message if it
is off. A name with no host means github.com, on any consumer.

If the library or the consumer is on ghe.com, the script warns that this combination has not been
tested, and carries on.

1. Checks that the file holds a private key.
2. Stores the key as an Actions secret and as a Dependabot secret, because Dependabot's CI runs
   cannot read Actions secrets. Stores the client id as a variable.
3. Stores the key's fingerprint as a variable. GitHub lists an App's keys only by fingerprint, so
   this shows which key to delete to cut off this consumer.
4. Offers to delete the key file. `-y` deletes it.
5. Sets up the Dependabot PAT for the library's account:
   - **No PAT stored yet:** opens GitHub's form with the name, owner, 366-day expiry (the longest
     the form's address can set) and Contents: read-only filled in. The user picks the libraries,
     creates the PAT and pastes it at a prompt that hides the input.
   - **PAT already stored:** says that the person who created it must add this library to it on
     GitHub. Its value does not change.
   - The user can leave the prompt empty. The script then warns that Dependabot cannot update the
     project's Python dependencies until the PAT is stored.
   - The PAT must come from the library's owner, or from a member of the organization that owns it
     who can read it. If the consumer's developer is neither, one of those people creates it and
     sends it to them. The script says this at the prompt, and says that an organization may have to
     approve the PAT.
6. Prints what to fill in in the workflows and `dependabot.yml`: the owner, the library's name, and
   the names of the variable and secrets it stored. It also prints the command that replaces the PAT
   when it expires.

Running it again for the same library replaces the key, client id and fingerprint.

### Names

Secrets and variables are named after the library, or the account for a PAT, in upper case with
other characters changed to `_`. Names for ghe.com include the host's subdomain. If two libraries
would get the same name, the script stops before it changes anything.

### Workflow steps

`ci.yml`, `audit.yml`, `docs.yml` and `image.yml` ship with the steps for one library, with
placeholders marked `FIXME`, as they do today. For each further library, the developer copies the
steps and fills them in. The libraries can be in different accounts, because each library has its
own steps:

- One gets a token for that library only. For ghe.com the developer also sets the token action's
  `github-api-url`. The step is skipped while the client id variable is missing.
- One tells git to use that token for that library's address only. Today git uses one token for
  every github.com address, which works for only one account.

The image build receives these git settings as one build secret, in place of the single
`gh_token`. The check that the image holds no token covers every library's token.

`dependabot.yml` ships with one commented-out registry, as it does today. The developer uncomments
it and adds one for each further library account.

### Projects that use the current setup

A project that filled in the current steps gets a merge conflict in the workflows on its next sync.
If all its libraries are in one account, it can keep its own side, because the current steps and
secrets still work. The exception is `image.yml`: the Dockerfile changes with it, so the project
takes the template's side there. The changelog says this.

## Docs

- **`docs/github-settings.md`** (new): the settings table with each setting's condition, then for
  each setting what it does, why it is on, and when it is skipped.
- **`docs/private-dependencies.md`**: rewritten around the two commands. It also covers replacing
  a PAT, cutting off a consumer, and removing a library. It says which combinations of hosts have
  not been tested.
- `docs/security-automerge.md` links to the settings page and keeps only what is specific to the
  feature.
- `docs/getting-started.md` no longer says to set the Pages source by hand.

These pages are in the template's docs, as the pages they replace are.

## Tests

- Which settings apply for each feature, with no project config, and in the template's repo.
- Renaming old rulesets, including when both names exist.
- `[base]` `after_sync`, and its rejection in an older manifest format.
- Both commands with a fake `gh`: each host, personal and organization accounts, and a second run.
- No key or PAT appears in the output, in an argument, or in a file.
- The names `add-library` prints are the names it stored.

## Not confirmed

These need a trial on real repos, from a computer where `gh` is logged in. The trial comes after
the work is built. If a combination turns out not to work, `add-library` is changed to refuse it.

- whether a github.com workflow can get a token from an App on ghe.com, and the reverse
- whether Dependabot uses the right PAT when two accounts are on the same host. Its source code
  tries each one in turn.
- whether Dependabot on github.com can read a library on ghe.com, and the reverse
- whether the id of the admin role, which the rulesets use, is the same on ghe.com

## Left to the builder

- The exact secret, variable and step names, within the rules above.
- How the image build passes the git settings.
- How the script computes a key's fingerprint.
