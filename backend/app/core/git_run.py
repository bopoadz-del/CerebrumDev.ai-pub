"""The one way the server runs git.

Git reads its orders from the folder it stands in: a hook, a filter or a helper named in
``.git`` is a program that git starts. So git is run only in a clone or a checkout that the
server made itself; a customer's files are copied into one, never the other way round. What
git starts gets no key of the server's, no hook of the folder is run, and every call has a
time limit.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Sequence

#: What git needs of the server's settings; nothing else is handed on.
_NEEDED = frozenset({
    "PATH", "PATHEXT", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "SYSTEMROOT", "COMSPEC", "WINDIR", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL", "TZ", "XDG_CONFIG_HOME",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
})
#: Settings that hold wherever git runs and whatever the folder says.
_ALWAYS = (("core.hooksPath", os.devnull), ("core.fsmonitor", "false"))


class GitTimedOut(RuntimeError):
    """A git call that ran out of time. It names the verb alone: the whole command may hold an
    address with a key in it."""


def git_env() -> Dict[str, str]:
    env = {name: value for name, value in os.environ.items() if name.upper() in _NEEDED}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_HTTP_LOW_SPEED_LIMIT="1000", GIT_HTTP_LOW_SPEED_TIME="30")
    # The deployment's own settings for git, given the same way, stay; ours come last and hold.
    given = [(os.environ[f"GIT_CONFIG_KEY_{n}"], os.environ[f"GIT_CONFIG_VALUE_{n}"]) for n in range(int(os.getenv("GIT_CONFIG_COUNT") or 0))]
    settings = [*given, *_ALWAYS]
    env["GIT_CONFIG_COUNT"] = str(len(settings))
    for n, (key, value) in enumerate(settings):
        env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = key, value
    return env


def run_git(args: Sequence[str], cwd: Path | str, *, timeout: float = 600, text: bool = True) -> "subprocess.CompletedProcess[Any]":
    """``git *args`` in ``cwd``, a folder of the server's own making. GitTimedOut after ``timeout``."""
    try:
        return subprocess.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=text, env=git_env(), timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitTimedOut(f"git {args[0] if args else ''} timed out after {exc.timeout:g}s") from None
