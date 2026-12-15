"""Where the omnigent CLI is, for run_all.py and the suites that start a scratch server."""
import os
import shutil
from pathlib import Path


def find_omnigent():
    """$OMNIGENT_BIN if set, else omnigent on the caller's PATH or in ~/.local/bin; None if absent."""
    if os.environ.get("OMNIGENT_BIN"):
        return shutil.which(os.environ["OMNIGENT_BIN"])
    path = os.pathsep.join([os.environ.get("PATH", os.defpath), str(Path.home() / ".local/bin")])
    return shutil.which("omnigent", path=path)
