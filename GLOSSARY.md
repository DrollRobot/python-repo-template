# Template sync

This repo is a template. Projects are created from it and later take in its changes. These
terms describe that process.

## Repos and commits

**Template**:
This repo, the source that projects are created from.
_Avoid_: parent, upstream

**Project**:
A repo created from the template.
_Avoid_: child, child project, downstream

**Library**:
A private repo that other projects depend on through git.

**Consumer**:
A project that depends on a library.

**Pinned template commit**:
The template commit that a project was last created or synced from. The project's
`.template.toml` records it.
_Avoid_: the pin, pin, base commit

**Sync**:
Taking the template's changes since the pinned template commit into a project, and then
recording the template's current commit as the new pinned template commit.
_Avoid_: upgrade, pull

## Configuration

**Manifest**:
The template's `template.toml`. It says how each template file reaches projects.
_Avoid_: template config

**Project config**:
A project's `.template.toml`. It holds the pinned template commit, the values, the feature
choices and the overrides.
_Avoid_: child config, sync config

**Token**:
A text in the template that is replaced, in every project, by that project's value.
_Avoid_: placeholder, variable

**Value**:
The text that a project uses in place of a token.

**Feature**:
An optional part of the template, made of files and of text blocks, that each project turns on
or off.
_Avoid_: option, flag

**Retired feature**:
A feature that the template no longer has. Its files moved into the base set or left the
template.

**Override**:
An entry in the project config that gives one file a different strategy from the manifest's.

**Template-only block**:
A marked block of text in a template file that projects do not get, or get only when a given
feature or value applies.

## How files reach a project

**Strategy**:
The rule the manifest gives a file: managed, merge, seed or exclude. An override can also set
ignore.

**Managed file**:
A file that the template owns. A sync replaces the project copy with the template copy.

**Merge file**:
A file that both the template and the project edit. A sync merges the template's changes into
the project copy.

**Seed file**:
A file that the template writes once, when it creates a project. The project owns it after that.

**Excluded file**:
A template file that no project gets.

**Ignored file**:
A file that a project's override removes from sync.

**Shipped file**:
A file that the template gives a project at a given template commit. Whether a file ships
depends on the manifest at that commit and on the project's feature choices.
_Avoid_: received file

**Rendered text**:
The text of a template file as a project gets it: tokens replaced by values, template-only
blocks kept or removed.

## The three copies of a file

**Base copy**:
The rendered text of a file at the pinned template commit. A file that did not ship to the
project at the pinned template commit has no base copy.
_Avoid_: base, pin copy, ancestor

**Template copy**:
The rendered text of a file at the template's current commit.
_Avoid_: theirs, upstream copy

**Project copy**:
The file as it is in the project now.
_Avoid_: mine, local copy

**Drift**:
A difference between the project copy and the template copy of a managed file, made by an edit
in the project.
