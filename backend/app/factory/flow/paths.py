"""Path rules shared by the flow's steps.

``inside_root`` is the one check for a path that must stay inside the product
root. Step 4's work plan refuses a planned file that fails it, and step 7's
build facts count such a file as missing, so both halves refuse the same
paths.
"""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath


def inside_root(rel: str) -> bool:
    """True when ``rel`` is a relative path that stays inside the product
    root: no drive, no root, no parent step (on either path flavour)."""
    win = PureWindowsPath(rel)
    posix = PurePosixPath(rel.replace("\\", "/"))
    return not (win.drive or win.root or posix.is_absolute() or ".." in posix.parts)
