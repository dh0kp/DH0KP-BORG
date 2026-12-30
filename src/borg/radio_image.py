# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Decode a UV-5R raw clone image offline into a channel list, by reusing upstream CHIRP (#207 A).

The image is the one `borg.radio_clone.download` reads (8-byte ident + main 0x1800 + aux 0x140 =
0x1948 bytes, CHIRP's raw UV-5R image). This module checks size and ident itself; the memory
format is decoded only by CHIRP's own driver `chirp.drivers.uv5r`, loaded headless as a library
(no GUI, no serial port, no CLI). Nothing of CHIRP's code or memory layout is copied here.

CHIRP is an optional dependency (registry entry `kk7ds-chirp`, pinned to CHIRP_COMMIT). Without
it, `decode` raises ChirpMissing with the install command; the rest of the repo does not need it.

The result is *configuration*: the channels stored in the image file. It says nothing about the
radio's active channel, VFO or any live state (#207 C).

    python3 tools/radio_image.py IMAGE.img [--model UV-5R]
"""
from __future__ import annotations

import hashlib
import pathlib
import types
import warnings

from borg import radio_clone

CHIRP_COMMIT = "fcfe966d4b2f2bcea3174370fb58afa0f3b89449"     # kk7ds/chirp master, 2026-12-23
INSTALL_HINT = ('install the pinned CHIRP in a separate virtual environment: '
                f'pip install "chirp @ git+https://github.com/kk7ds/chirp@{CHIRP_COMMIT}" '
                '(no other packages are needed for decoding; see docs/UPSTREAM.md)')
DRIVER = "chirp.drivers.uv5r"
SCHEMA = "borg.radio-image.channels.v1"
NOTE = ("Channels stored in the image file (configuration). Not the radio's active channel, "
        "VFO or live state.")
# Firmware version: bytes 48..61 of the aux block 0x1EC0 (see radio_clone), at this file offset.
FW_OFFSET = 8 + (radio_clone.MAIN[1] - radio_clone.MAIN[0]) + (radio_clone.VERSION_ADDR - radio_clone.AUX[0]) + 48
FW_LEN = 14


class ImageError(ValueError):
    """The file is not a UV-5R raw image as radio_clone writes it."""


class ChirpMissing(RuntimeError):
    """CHIRP is not importable."""


def check_image(data: bytes) -> dict:
    """Size and ident check without CHIRP. Returns facts about the file; raises ImageError."""
    if len(data) != radio_clone.IMAGE_SIZE:
        raise ImageError(f"image has {len(data)} bytes, a UV-5R raw image has {radio_clone.IMAGE_SIZE} "
                         "(8-byte ident + main + aux, as radio_clone saves it)")
    ident = data[:8]
    if ident[7] != 0xDD:
        raise ImageError(f"no UV-5R ident at the start of the image ({ident.hex()}; it ends with dd)")
    fw = data[FW_OFFSET:FW_OFFSET + FW_LEN].rstrip(b"\x00\xff").decode("ascii", "replace")
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "ident": ident.hex(),
            "firmware": fw or None}


def _installed_commit():
    """The commit pip recorded for an install from git (PEP 610), or None."""
    try:
        import importlib.metadata as md
        import json
        info = json.loads(md.distribution("chirp").read_text("direct_url.json") or "{}")
        return info.get("vcs_info", {}).get("commit_id")
    except Exception:            # not installed by pip, or no direct_url.json
        return None


def load_chirp():
    """Import CHIRP's UV-5R driver headless. Returns a namespace (classes, MemoryMapBytes, commit)."""
    import builtins
    if not hasattr(builtins, "_"):
        builtins._ = lambda s: s     # CHIRP's gettext hook; its own CLI installs the same
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            from chirp import directory, memmap
            import importlib
            drv = importlib.import_module(DRIVER)
    except ImportError as e:
        raise ChirpMissing(f"CHIRP is not importable ({e}); {INSTALL_HINT}") from None
    classes = [c for c in directory.DRV_TO_RADIO.values() if c.__module__ == drv.__name__]
    return types.SimpleNamespace(classes=classes, MemoryMapBytes=memmap.MemoryMapBytes,
                                 commit=_installed_commit())


def _matches(classes, data: bytes) -> list:
    """Every class whose own CHIRP match_model accepts the image; a failing class is no match."""
    out = []
    for c in classes:
        try:
            if c.match_model(data, "image.img"):
                out.append(c)
        except Exception:        # as chirp.directory.get_radio_by_image: a failing class is no match
            continue
    return out


def _fw_field(data: bytes) -> bytes:
    return data[FW_OFFSET:FW_OFFSET + FW_LEN]


def candidates(data: bytes, chirp=None, magic: bytes | None = None) -> list:
    """All CHIRP models that accept this image (#252), not only the first one CHIRP would take.

    CHIRP's uv5r.model_match finds a model by *substring* in the firmware field, so one version
    string can fit several models: HN5RV011 contains N5RV (UV-5R, BF-F8HP) and HN5RV01 (UV-82X3).
    Per candidate: vendor, model, the basetype substrings found, the clone magics the class uses
    (`_idents`) and, with `magic` (the one the radio answered), whether the class would send it."""
    chirp = chirp or load_chirp()
    fw = _fw_field(data)
    out = []
    for c in _matches(chirp.classes, data):
        idents = [bytes(m) for m in getattr(c, "_idents", None) or []]
        hits = sorted({b.decode("ascii", "replace") for b in getattr(c, "_basetype", None) or []
                       if isinstance(b, (bytes, bytearray)) and bytes(b) in fw})
        out.append({"vendor": c.VENDOR, "model": c.MODEL, "basetype_hits": hits,
                    "idents": [m.hex() for m in idents],
                    "handshake": None if magic is None or not idents else bytes(magic) in idents,
                    "cls": c})
    return out


def _pick(classes, data: bytes, model, magic: bytes | None = None):
    if model is not None:
        for c in classes:
            if c.MODEL == model:
                return c
        raise ImageError(f"CHIRP's {DRIVER} has no model {model!r} "
                         f"(known: {', '.join(sorted({c.MODEL for c in classes}))})")
    found = _matches(classes, data)
    if not found:
        raise ImageError("CHIRP recognises no UV-5R model in this image (firmware string unknown); "
                         "give the model explicitly, e.g. --model UV-5R")
    if len(found) > 1 and magic is not None:
        # only classes that would send the magic the radio answered (#252); a class without
        # `_idents` cannot be excluded this way and stays
        narrowed = [c for c in found if not getattr(c, "_idents", None) or bytes(magic) in
                    [bytes(m) for m in c._idents]]
        if narrowed:
            found = narrowed
    if len(found) > 1:
        raise ImageError("the firmware string fits several CHIRP models "
                         f"({', '.join(c.MODEL for c in found)}); CHIRP would silently take the first. "
                         "Give the model explicitly (--model), see #252")
    return found[0]


def _num(v):
    return None if v is None else (int(v) if float(v).is_integer() else float(v))


def channel(mem) -> dict:
    """One non-empty CHIRP Memory as a plain dict (configuration, not live state)."""
    rx = int(mem.freq)
    duplex = mem.duplex or ""
    tx = {"": rx, "+": rx + int(mem.offset), "-": rx - int(mem.offset), "split": int(mem.offset),
          "off": None}.get(duplex)
    return {
        "number": int(mem.number), "name": str(mem.name).rstrip(),
        "rx_freq_hz": rx, "duplex": duplex,
        "offset_hz": int(mem.offset) if duplex in ("+", "-") else 0, "tx_freq_hz": tx,
        "tmode": mem.tmode or "", "rtone_hz": _num(mem.rtone), "ctone_hz": _num(mem.ctone),
        "dtcs": int(mem.dtcs), "rx_dtcs": int(mem.rx_dtcs), "dtcs_polarity": mem.dtcs_polarity,
        "cross_mode": mem.cross_mode, "mode": mem.mode,
        "power": None if mem.power is None else str(mem.power), "skip": mem.skip or "",
    }


def decode(data: bytes, model=None, chirp=None, magic: bytes | None = None) -> dict:
    """Channel list of a UV-5R raw image, decoded by CHIRP. Raises ImageError or ChirpMissing.
    Without `model`, the image must fit exactly one CHIRP model, after narrowing by `magic` (the
    clone magic the radio answered) when given; an ambiguous image is refused (#252)."""
    facts = check_image(data)
    chirp = chirp or load_chirp()
    cls = _pick(chirp.classes, data, model, magic)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        radio = cls(chirp.MemoryMapBytes(bytes(data)))
        lo, hi = radio.get_features().memory_bounds
        mems = [radio.get_memory(n) for n in range(lo, hi + 1)]
    channels = [channel(m) for m in mems if not m.empty]
    return {"schema": SCHEMA, "kind": "configuration", "live": False, "note": NOTE,
            "image": facts,
            "decoder": {"upstream": "kk7ds-chirp", "pinned": CHIRP_COMMIT, "installed": chirp.commit,
                        "driver": DRIVER, "vendor": cls.VENDOR, "model": cls.MODEL},
            "bounds": [lo, hi], "empty": len(mems) - len(channels), "channels": channels}


def read_file(path) -> bytes:
    p = pathlib.Path(path)
    size = p.stat().st_size                     # refuse a wrong file before reading it
    if size != radio_clone.IMAGE_SIZE:
        raise ImageError(f"image has {size} bytes, a UV-5R raw image has {radio_clone.IMAGE_SIZE}")
    return p.read_bytes()


def decode_file(path, model=None, chirp=None, magic: bytes | None = None) -> dict:
    return decode(read_file(path), model=model, chirp=chirp, magic=magic)


# --- diff of two images, read only (#207 A: diff / preview) -----------------------------------
def byte_ranges(a: bytes, b: bytes) -> list:
    """Changed byte ranges [start, end) as image offsets and radio addresses; needs no CHIRP."""
    check_image(a)
    check_image(b)
    out, i, n = [], 0, len(a)
    while i < n:
        if a[i] == b[i]:
            i += 1
            continue
        j = i
        while j < n and a[j] != b[j]:
            j += 1
        out.append({"offset": i, "length": j - i, "address": _address(i)})
        i = j
    return out


def bit_changes(a: bytes, b: bytes) -> list:
    """Every changed byte with its bits (#252 test window): offset, radio address, old and new as
    8-bit strings MSB first, and the changed bit numbers (7 = MSB, the first field in CHIRP's
    bitwise notation). Needs no CHIRP; says nothing about what a field means."""
    check_image(a)
    check_image(b)
    out = []
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            d = x ^ y
            a_ = _address(i)
            out.append({"offset": i, "address": a_, "address_hex": None if a_ is None else f"0x{a_:04X}",
                        "old": f"{x:08b}", "new": f"{y:08b}",
                        "bits": [k for k in range(7, -1, -1) if d >> k & 1]})
    return out


def sequence(images) -> dict:
    """images: (label, data) in the order they were read. Each step against the one before, and
    for each image the first earlier image it equals byte for byte (a change undone, #252)."""
    items = list(images)
    if len(items) < 2:
        raise ImageError("a sequence needs at least two images")
    shas = []
    for _, d in items:
        shas.append(check_image(d)["sha256"])
    steps = []
    for k in range(1, len(items)):
        same = next((items[j][0] for j in range(k) if shas[j] == shas[k]), None)
        ch = bit_changes(items[k - 1][1], items[k][1])
        steps.append({"step": k, "from": items[k - 1][0], "to": items[k][0], "sha256": shas[k],
                      "bytes_changed": len(ch), "changes": ch, "equals_earlier": same})
    return {"schema": "borg.radio-image.sequence.v1", "first": items[0][0], "sha256_first": shas[0],
            "steps": steps}


def _address(offset: int):
    """Radio address of an image offset, or None inside the 8-byte ident."""
    main = radio_clone.MAIN[1] - radio_clone.MAIN[0]
    if offset < 8:
        return None
    if offset < 8 + main:
        return radio_clone.MAIN[0] + offset - 8
    return radio_clone.AUX[0] + offset - 8 - main


def diff(old: dict, new: dict) -> dict:
    """Channel-level difference of two decode() results: added, removed, changed fields."""
    a = {c["number"]: c for c in old["channels"]}
    b = {c["number"]: c for c in new["channels"]}
    changed = []
    for n in sorted(a.keys() & b.keys()):
        fields = {k: [a[n][k], b[n][k]] for k in a[n] if a[n][k] != b[n].get(k)}
        if fields:
            changed.append({"number": n, "fields": fields})
    return {"schema": "borg.radio-image.diff.v1", "kind": "configuration", "live": False,
            "old": old["image"]["sha256"], "new": new["image"]["sha256"],
            "added": [b[n] for n in sorted(b.keys() - a.keys())],
            "removed": [a[n] for n in sorted(a.keys() - b.keys())],
            "changed": changed}
