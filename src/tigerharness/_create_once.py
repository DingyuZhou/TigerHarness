"""Create a file whole or not at all, and never over another one.

:func:`create_once` writes the text to a temporary file in the target's
folder, flushes and fsyncs it, then publishes it under the real name with
``os.link``, which fails when that name already exists. A write that fails
part way (a full disk) therefore never leaves a truncated file under the
real name, and a file that appeared meanwhile is never replaced. The
temporary file is removed either way.

Used for the files tigerharness writes once and a person owns afterwards:
exported notebooks (``memory export``) and generated agent files
(``init --refresh``). The threat model is accidents, not a local attacker
racing the write: the folder is the Operator's own.
"""
from __future__ import annotations

import contextlib
import logging
import os
import uuid
from pathlib import Path

log = logging.getLogger("tigerharness._create_once")


def create_once(path: Path, text: str) -> None:
    """Create *path* holding *text* (UTF-8).

    Raises ``FileExistsError`` when *path* already exists (nothing is
    replaced), and any other ``OSError`` the write raises; in both cases
    no file is left under *path* by this call, and no temporary file is
    left beside it.
    """
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.link(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
    log.debug("created %s", path)
