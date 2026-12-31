# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only list of saved K1 clone images for the RADIO view (#275, #6, #207).

Stage A (ADR-0016): the core only reads. ``ImageDir`` lists the image
directory the RX Monitor writes with ``borg.radio_clone.save_image``
(``--radio-images DIR``): at most ``LIST_MAX`` newest images, each with name,
size, UTC time from the name and a computed sha256, plus whether that sha256
equals the one of another listed image (the "verify equals original" check
after an upload, #6). It never returns image bytes, a path or an OS error
text; errors are reported as the exception type only.

The images directory is private data (never in the repository). It is opened
read-only (``O_RDONLY | O_DIRECTORY | O_NOFOLLOW``) for each read and never
created or changed. Only names that fullmatch ``radio_clone.IMAGE_NAME`` and
regular files (no symlinks, also not through a race: each file is opened
with ``O_NOFOLLOW | O_NONBLOCK`` relative to the directory and checked with
``fstat``) are read, at most ``radio_clone.IMAGE_SIZE + 1`` bytes each. An
entry that is not exactly ``IMAGE_SIZE`` bytes, has an impossible time or
cannot be read is skipped and counted; a missing or unreadable directory
gives ``available: false``.
"""
from __future__ import annotations

import datetime
import hashlib
import os
import stat

from borg import radio_clone

LIST_MAX = 20
ISSUES = [6, 207, 252]
_TIME_FORMAT = "%Y%m%dT%H%M%SZ"


def _unavailable(status: str, error, reason: str) -> dict:
    return {"available": False, "issues": list(ISSUES), "reason": reason,
            "source": {"kind": "image-dir" if status != "none" else "none", "status": status,
                       "error": error},
            "limit": LIST_MAX, "images": [], "skipped": 0}


def _time_utc(name: str):
    try:
        t = datetime.datetime.strptime(name[:16], _TIME_FORMAT)
    except ValueError:
        return None
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _read(dfd: int, name: str):
    """sha256 of one image, or None for a bad entry (no regular file, wrong size, read error)."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != radio_clone.IMAGE_SIZE:
            return None
        data = b""
        while len(data) <= radio_clone.IMAGE_SIZE:
            chunk = os.read(fd, radio_clone.IMAGE_SIZE + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(data) != radio_clone.IMAGE_SIZE:
        return None
    return hashlib.sha256(data).hexdigest()


class ImageDir:
    """Read-only view of one image directory. Nothing here writes, creates or deletes."""

    kind = "image-dir"

    def __init__(self, path):
        self._path = os.fspath(path)   # private: never in a view or an error

    def __repr__(self):
        return "ImageDir(<private>)"

    def read(self) -> dict:
        """The newest LIST_MAX images; raises OSError when the directory cannot be opened."""
        dfd = os.open(self._path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            names = []
            with os.scandir(dfd) as it:
                for e in it:
                    if not radio_clone.IMAGE_NAME.fullmatch(e.name):
                        continue
                    try:
                        if e.is_file(follow_symlinks=False):
                            names.append(e.name)
                            continue
                    except OSError:
                        pass
                    names.append(None)   # matching name, but no regular file: skipped
            skipped = names.count(None)
            images = []
            for name in sorted((n for n in names if n is not None), reverse=True):
                if len(images) == LIST_MAX:
                    break
                when = _time_utc(name)
                sha = _read(dfd, name) if when is not None else None
                if sha is None:
                    skipped += 1
                    continue
                images.append({"name": name, "size": radio_clone.IMAGE_SIZE, "time_utc": when,
                               "sha256": sha, "sha8_matches_name": sha[:8] == name[17:25]})
        finally:
            os.close(dfd)
        for im in images:
            im["same_as_other"] = sum(1 for o in images if o["sha256"] == im["sha256"]) > 1
        return {"images": images, "skipped": skipped}


def view(images) -> dict:
    """``k1_image`` of the RADIO view. ``images`` is None or has ``read()``."""
    if images is None:
        return _unavailable("none", None, "no image directory configured (--radio-images DIR)")
    try:
        r = images.read()
    except Exception as e:   # missing, unreadable, not a directory, a symlink: never a crash
        return _unavailable("error", type(e).__name__, "the image directory cannot be read")
    n = len(r["images"])
    return {"available": True, "issues": list(ISSUES),
            "reason": (f"{n} newest saved clone images (at most {LIST_MAX}), read-only; "
                       "sha256 only, no image content"),
            "source": {"kind": ImageDir.kind, "status": "ok", "error": None},
            "limit": LIST_MAX, "images": r["images"], "skipped": r["skipped"]}
