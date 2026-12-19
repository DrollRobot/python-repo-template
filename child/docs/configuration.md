# Configuration

<!-- FIXME: every setting: what it does, its default, and how to change it.
     Delete this page, and its links, if the package has no settings. -->
<!-- <template-only feature="config_system"> -->

Settings live in a per-user `config.toml`, managed with the config command:

```bash
python-repo-template-config init     # interactive first-time setup
python-repo-template-config show     # the effective settings and where each comes from
python-repo-template-config set NAME VALUE
python-repo-template-config open     # open config.toml in its default program
```

Environment variables override the file. `python-repo-template-config --help` lists them.
<!-- </template-only> -->
