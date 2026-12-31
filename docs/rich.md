# Terminal output with rich

With the `rich` feature on, a project's package gets `src/<package>/style.py`.
It prints command-line output in one visual style: a headline, panels, tables, a
status line and a progress bar. The feature is off by default, because it adds
the [rich](https://rich.readthedocs.io/) dependency.

The template manages `style.py`, so a sync replaces local edits. The module
imports only the standard library and `rich`.

## See every style

The feature adds a script that prints each role, each kind of output and, with
the `logging` feature, each log format:

```
uv run scripts/demo_output.py
```

Add `2> demo.txt` to see what a pipe or a file gets.

## Two forms

`Output` picks a form from the stream it writes to:

| Stream | Output |
| --- | --- |
| A terminal | Rounded panels, color, and text wrapped to the terminal's width. |
| A pipe or a file | The same text, indented under headings, with no color, boxes or wrapping. The progress bar prints nothing. |

Text is printed as given: square brackets are not read as `rich` markup.

## Example

```python
import sys

from my_widget.style import Output, Role, Rows

out = Output(sys.stdout)
out.headline("my-widget", "3 tenants")

with out.progress() as bar:
    bar.stage("Checking tenants", 3)
    for tenant in ("contoso", "fabrikam", "tailspin"):
        check(tenant)
        bar.advance()

rows = Rows((("contoso", "token expired"), ("fabrikam", "no license")))
out.panel("Needs attention: 2", [rows], Role.ATTENTION)
out.status("FAILED", "renew the token, then run again", Role.BAD)
```

Each piece of text has a `Role`, such as `ATTENTION`, and never a color.
`separated` joins groups of lines into one panel body, with an empty line
between groups.

## Colors

A `Palette` sets the color of each role. Pass one to `Output` to change them:

```python
from my_widget.style import Output, Palette

out = Output(sys.stdout, Palette(accent="#5fafff"))
```

Setting the `NO_COLOR` environment variable turns off color and keeps the
layout.
