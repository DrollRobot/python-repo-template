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

A change to `template.toml` or to a template-only block also needs these two checks:

```bash
uv run scripts/template_sync.py validate
uv run pytest tests/test_template_manifest.py -m live
```

`validate` checks that `template.toml` classifies every tracked file and that the markers
balance. The live test makes sample projects from the template and runs each one's checks, as
CI does.

## Contribute

[CONTRIBUTING.md](https://github.com/DrollRobot/python-repo-template/blob/main/CONTRIBUTING.md)
gives the branch, commit message and pull request rules.

[Changing the template](changing-the-template.md) explains how to classify a new file, keep
text out of projects, and use tokens.
