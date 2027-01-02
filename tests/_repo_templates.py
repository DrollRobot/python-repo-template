"""Build a test's git repos once per test process, then copy them into each test.

Starting a git process is slow on some machines, and building a repo takes many of
them. Copying a folder starts none.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

# The git files that hold absolute paths: a remote's URL and a worktree's two links.
_PATH_FILES = frozenset({"config", "gitdir", ".git"})

# Each built template, by the folder it sits in and its name.
_built: dict[tuple[Path, str], Path] = {}


def copy_repos(dest: Path, name: str, build: Callable[[Path], object]) -> None:
    """Put the repos that ``build`` makes into ``dest``, building them only once.

    The template is kept next to ``dest``. For a ``dest`` of ``tmp_path``, that is the
    test process's temporary folder, so every test of that process copies one template.
    Absolute paths in the copy's git files are changed to point into ``dest``.

    Args:
        dest: The folder to copy the repos into. It may hold other files.
        name: The template's name. Each different ``build`` needs its own.
        build: Makes the repos inside the empty folder it is given. What it makes must
            not depend on the test that happens to build it.
    """
    key = (dest.parent, name)
    template = _built.get(key)
    if template is None or not template.is_dir():
        template = Path(tempfile.mkdtemp(prefix=f"template-{name}-", dir=dest.parent))
        build(template)
        # Recorded only now, so a build that failed is never copied.
        _built[key] = template
    shutil.copytree(template, dest, symlinks=True, dirs_exist_ok=True)
    for source in template.rglob("*"):
        if source.name in _PATH_FILES and source.is_file():
            target = dest / source.relative_to(template)
            target.write_bytes(_moved(source.read_bytes(), template, dest))


def _moved(content: bytes, old: Path, new: Path) -> bytes:
    """Replace the folder ``old`` with ``new`` in a git file's content.

    Args:
        content: The file's bytes.
        old: The folder the paths point into.
        new: The folder they should point into.

    Returns:
        The content with every path changed.
    """
    # git writes a path with forward slashes, or in a config file with doubled backslashes.
    forms = (
        (str(old).replace("\\", "\\\\"), str(new).replace("\\", "\\\\")),
        (str(old), str(new)),
        (old.as_posix(), new.as_posix()),
    )
    for before, after in forms:
        content = content.replace(before.encode(), after.encode())
    return content
