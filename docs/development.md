# Development

This page is for people who change the template itself.

## Set up a development environment

The template needs [uv](https://docs.astral.sh/uv/) and git.

```bash
git clone https://github.com/DrollRobot/python-repo-template.git
cd python-repo-template
uv sync --all-groups --all-extras
uv run pre-commit install
uv run pre-commit install --hook-type pre-push
```

## Run the tests

[AGENTS.TESTING.md](https://github.com/DrollRobot/python-repo-template/blob/main/AGENTS.TESTING.md)
lists the lint, type-check and test commands, and when to run each one.

A change to `template.toml` or to a template-only block also needs this check:

```bash
uv run scripts/template_sync.py validate
```

It checks that `template.toml` classifies every tracked file and that the markers balance.

CI also makes sample projects from the template and runs each one's checks. Other test runs skip
this because it is slow. To run it locally, for example after CI reports a failure:

```bash
uv run pytest tests/test_template_manifest.py -m live --run-sample-projects
```

## Find slow tests

Every test run saves the time, CPU and memory of each test. The "Find slow tests" section of
`AGENTS.TESTING.md`, linked above, says where, and how to compare two runs.

## Contribute

[CONTRIBUTING.md](https://github.com/DrollRobot/python-repo-template/blob/main/CONTRIBUTING.md)
gives the branch, commit message and pull request rules.

[Changing the template](changing-the-template.md) explains how to classify a new file, keep
text out of projects, and use tokens.
