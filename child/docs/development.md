# Development

## Set up a development environment

<!-- <template-only github_host="!none"> -->
```bash
git clone https://github.com/DrollRobot/python-repo-template.git
cd python-repo-template
```

<!-- </template-only> -->
```bash
uv sync                                     # create the venv, install dev/test deps
uv run pre-commit install                   # commit hooks
uv run pre-commit install --hook-type pre-push
```

<!-- FIXME: anything a contributor needs that the commands above don't cover --
     required config options, credentials, external services, test fixtures -->

## Run the tests

<!-- <template-only github_host="!none"> -->
[AGENTS.TESTING.md](https://github.com/DrollRobot/python-repo-template/blob/main/AGENTS.TESTING.md)
lists the commands that run the checks and tests.
<!-- </template-only> -->
<!-- <template-only github_host="none"> -->
`AGENTS.TESTING.md` lists the commands that run the checks and tests.
<!-- </template-only> -->

## Contribute

<!-- <template-only github_host="!none"> -->
[CONTRIBUTING.md](https://github.com/DrollRobot/python-repo-template/blob/main/CONTRIBUTING.md)
gives the rules for commits and pull requests.
<!-- </template-only> -->
<!-- <template-only github_host="none"> -->
`CONTRIBUTING.md` gives the rules for commits and pull requests.
<!-- </template-only> -->
<!-- <template-only feature="container_job"> -->

## Run as a container job

The package runs as one or more scheduled Azure Container Apps jobs, which all
run one image. Each push to `main` builds the image (`Dockerfile`), publishes
it, and points every job at it (`.github/workflows/image.yml`); a weekly
scheduled run rebuilds `main` on a freshly pulled base image.

To run unattended, the package must:

- resolve its settings with no `config.toml`: from defaults, or from
  environment variables set on the job (`[job.env]` in the job config);
- read secrets through the job's managed identity (for example the Key Vault
  backend, whose `DefaultAzureCredential` picks the identity from an
  `AZURE_CLIENT_ID` variable on the job);
- log to the console (Log Analytics keeps the output), and never prompt or
  open a browser;
- import every module from `python-repo-template --help`, the image's smoke test.

The jobs and everything they need are described by
`container_deploy/container_job.toml` (start from
`container_deploy/container_job.example.toml`). To create the jobs, to add or
drop one, or to change a schedule, arguments or the alert email later, edit
that file and run, with an account that can grant roles:

```bash
uv run container_deploy/container_job.py --dry-run
uv run container_deploy/container_job.py
```
<!-- </template-only> -->
<!-- <template-only feature="security_automerge"> -->

## Security updates

Dependabot security fixes are merged automatically once CI passes.
<!-- </template-only> -->
<!-- <template-only feature="security_autorelease"> -->
A fix that reaches users is released automatically as a new patch version.
<!-- </template-only> -->
