# python-repo-template

My goal with this project is to create a baseline for new python projects with the
most commonly used tools and community best practices.

It's mostly for personal use. But maybe others will have suggestions? Or find it
useful themselves?

- [Getting started](getting-started.md): create a project from the template.
- [Configuration](configuration.md): every value, feature and override in a
  project's `.template.toml`.
- [Usage](usage.md): the `new`, `check` and `update` commands, and bringing the
  template's later changes into a project.
- [Development](development.md): set up, test and contribute to the template.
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
