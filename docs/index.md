# python-repo-template

A baseline for new Python projects, with the most commonly used tools and
community best practices set up and wired together. Projects made from it stay
in sync with it: the template's later changes reach them through
`template_sync.py update`.

- [Getting started](getting-started.md): create a project from the template.
- [Staying in sync](staying-in-sync.md): bring the template's later changes
  into a project.
- [Config system](config-system.md): how a project's settings and secrets work.
- [Private dependencies](private-dependencies.md): let CI and Dependabot read
  private git dependencies.
- [Container job](container-job.md): run the package as one or more scheduled
  Azure Container Apps jobs.
- [Security auto-merge](security-automerge.md): merge, and optionally release,
  Dependabot security fixes on their own.
- [Changing the template](changing-the-template.md): for the template's
  maintainers.

The source is at
[github.com/DrollRobot/python_repo_template](https://github.com/DrollRobot/python_repo_template).
