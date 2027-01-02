"""Build a test's git repos once per test run, then copy them into each test.

Starting a git process is slow on some machines, and building a repo takes many of
them. Copying a folder starts none.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

# The git files that hold absolute paths: a remote's URL and a worktree's two links.
_PATH_FILES = frozenset({"config", "gitdir", ".git"})

# How long to wait for another test process to finish building a template.
_WAIT_SECONDS = 300.0


def copy_repos(dest: Path, name: str, build: Callable[[Path], object]) -> None:
    """Put the repos that ``build`` makes into ``dest``, building them only once.

    The template is kept in the test run's temporary folder, so that every pytest-xdist
    worker copies the same one. Without xdist, or for a ``dest`` other than ``tmp_path``,
    it is kept next to ``dest``. Absolute paths in the copy's git files are changed to
    point into ``dest``.

    Args:
        dest: The folder to copy the repos into. It may hold other files.
        name: The template's name. Each different ``build`` needs its own.
        build: Makes the repos inside the empty folder it is given. What it makes must
            not depend on the test that happens to build it.
    """
    template = _template(_shared_folder(dest), name, build)
    shutil.copytree(template, dest, symlinks=True, dirs_exist_ok=True)
    for source in template.rglob("*"):
        if source.name in _PATH_FILES and source.is_file():
            target = dest / source.relative_to(template)
            target.write_bytes(_moved(source.read_bytes(), template, dest))


def _shared_folder(dest: Path) -> Path:
    """Return the folder that holds the templates for ``dest``.

    Args:
        dest: The folder the repos are copied into.

    Returns:
        The test run's temporary folder when ``dest`` is an xdist worker's ``tmp_path``,
        else the folder ``dest`` is in.
    """
    folder = dest.parent
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    # Each worker's temporary folder is "popen-<worker>", inside the run's own folder.
    if worker and folder.name == f"popen-{worker}":
        return folder.parent
    return folder


def _template(folder: Path, name: str, build: Callable[[Path], object]) -> Path:
    """Return the built template called ``name``, building it if no process has yet.

    A lock file lets one process build while the others wait. A marker file holds the
    built folder's path, and is written only after a build that succeeded.

    Args:
        folder: The folder that holds the templates, locks and markers.
        name: The template's name.
        build: Makes the repos inside the empty folder it is given.

    Returns:
        The folder the repos were built in.

    Raises:
        TimeoutError: The process that holds the lock never released it.
    """
    marker = folder / f"template-{name}.built"
    lock = folder / f"template-{name}.lock"
    deadline = time.monotonic() + _WAIT_SECONDS
    while not marker.exists():
        try:
            lock.touch(exist_ok=False)
        except (FileExistsError, PermissionError):
            # Windows refuses to create a file that another process is still deleting.
            if time.monotonic() > deadline:
                raise TimeoutError(f"gave up waiting for {lock}") from None
            time.sleep(0.1)
            continue
        try:
            if not marker.exists():
                built = Path(tempfile.mkdtemp(prefix=f"template-{name}-", dir=folder))
                build(built)
                part = folder / f"template-{name}.part"
                part.write_text(str(built), encoding="utf-8")
                part.replace(marker)
        finally:
            lock.unlink()
    return Path(marker.read_text(encoding="utf-8"))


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
