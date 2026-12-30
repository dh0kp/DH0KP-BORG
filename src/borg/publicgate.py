# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Public content and privacy gate, fail closed (#25 section 5).

Scans text files for secrets and private infrastructure details and image
files for embedded metadata. Every other binary file, every unreadable file
and every image that cannot be parsed is a finding, never skipped.

Exceptions live only in ``contracts/public-gate-allow.json``; there are no
inline markers. An exception needs a reason and must still match a finding,
otherwise the exception itself is a finding.

Findings never carry the full matched text: ``masked`` keeps at most two
leading characters. Line 0 means the whole file.
"""
import fnmatch
import ipaddress
import json
import os
import re
import struct
import subprocess
import zlib
from dataclasses import dataclass, field
from pathlib import Path

ALLOWLIST = "contracts/public-gate-allow.json"

TEXT_RULES = (
    "secret-private-key", "secret-token", "secret-assignment", "wifi-psk",
    "private-ipv4", "private-ipv6", "tailnet-name", "mac-address",
    "serial-by-id", "coordinates",
)
FILE_RULES = (
    "metadata", "metadata-gps", "image-broken", "binary-unreviewed", "unreadable",
)
GATE_RULES = ("allowlist-invalid", "allowlist-stale")
RULES = TEXT_RULES + FILE_RULES + GATE_RULES

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff"}
# Code files: unquoted ``NAME = value`` is an expression there, not a literal.
CODE_EXT = {".py", ".c", ".h", ".cc", ".cpp", ".js", ".ts", ".rs", ".go", ".java"}

MAX_BYTES = 20 * 1024 * 1024


@dataclass
class Finding:
    path: str
    line: int
    rule: str
    detail: str = ""
    text: str = field(default="", repr=False)  # raw match, never printed

    @property
    def masked(self):
        if not self.text:
            return ""
        keep = self.text[:2] if len(self.text) > 4 else ""
        return keep + "*" * min(max(len(self.text) - len(keep), 1), 8)

    def as_dict(self):
        out = {"path": self.path, "line": self.line, "rule": self.rule}
        if self.detail:
            out["detail"] = self.detail
        if self.text:
            out["masked"] = self.masked
        return out

    def format(self):
        extra = [x for x in (self.detail, self.masked) if x]
        tail = " (" + ", ".join(extra) + ")" if extra else ""
        return f"{self.path}:{self.line}: {self.rule}{tail}"


# ---------------------------------------------------------------- text rules

PLACEHOLDER = re.compile(
    r"""^(
        | <[^<>]*>            # <your-password>
        | \$\{[^}]*\}         # ${VAR}
        | \$[A-Za-z_]\w*      # $VAR
        | \{\{[^}]*\}\}       # {{ var }}
        | %\(?\w*\)?s?        # %s, %(name)s
        | x{3,}|X{3,}         # xxx
        | \*{3,}|\.{3}|…      # ***, ...
        | changeme|change[-_]me|placeholder|redacted|example|dummy|secret|password
        | none|null|unset|todo|tbd|test
    )$""", re.X | re.I)

PRIVATE_KEY = re.compile(r"-----BEGIN[A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----")
TOKENS = re.compile(
    r"(?<![A-Za-z0-9_])("
    r"gh[pousr]_[A-Za-z0-9]{36,}"
    r"|github_pat_[A-Za-z0-9_]{22,}"
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r")(?![A-Za-z0-9_])")
SECRET_WORD = r"(?:password|passwd|passphrase|psk|secret|token|api[_-]?key)"
# key = "value" / "key": "value" / key: 'value'
ASSIGN_QUOTED = re.compile(
    r"""(?ix)(?<![A-Za-z0-9])["']?(?:[a-z0-9]+[_.-])*""" + SECRET_WORD +
    r"""["']?\s*(?::=|=|:)\s*(?P<q>["'])(?P<v>[^"'\n]*)(?P=q)""")
# KEY=value without quotes, outside code files (.env, .conf, sdkconfig, shell)
ASSIGN_BARE = re.compile(
    r"""(?ix)^\s*(?:export\s+)?(?:[a-z0-9]+[_.-])*""" + SECRET_WORD +
    r"""\s*[=:]\s*(?P<v>[^\s"'#;]+)\s*(?:[#;].*)?$""")
WIFI_PSK = re.compile(
    r"""(?ix)^\s*(?:psk|wpa_passphrase|wpa_psk|sae_password|802-11-wireless-security\.psk|wifi\.psk)"""
    r"""\s*[=:]\s*["']?(?P<v>[^"'\s]+)["']?\s*$""")
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\.?\d)")
IPV6 = re.compile(
    r"(?<![\w:.])([0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})(?:%[\w.-]+)?(?![\w:])")
TAILNET = re.compile(r"(?i)(?<![\w.-])[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)*\.ts\.net\b")
MAC = re.compile(r"(?<![\w:.-])[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![\w:.-])")
SERIAL_BY_ID = re.compile(r"/dev/serial/by-id/(?P<v>[^\s\"'`)<>\],;]*)")
COORD = re.compile(r"(?<![\w.])(-?\d{1,3}\.\d{4,})\s*[,;/ ]\s*(-?\d{1,3}\.\d{4,})(?![\w.])")

# Built from integers so that this file does not carry the literals it hunts.
PRIVATE_V4 = [
    ipaddress.IPv4Network((10 << 24, 8)),                 # RFC 1918
    ipaddress.IPv4Network((172 << 24 | 16 << 16, 12)),    # RFC 1918
    ipaddress.IPv4Network((192 << 24 | 168 << 16, 16)),   # RFC 1918
    ipaddress.IPv4Network((100 << 24 | 64 << 16, 10)),    # RFC 6598 shared/CGNAT (tailnets)
    ipaddress.IPv4Network((169 << 24 | 254 << 16, 16)),   # RFC 3927 link-local
]
PRIVATE_V6 = [
    ipaddress.IPv6Network((0xFD << 120, 8)),              # unique local, locally assigned
    ipaddress.IPv6Network((0xFE80 << 112, 10)),           # link-local
]
# Documentation / broadcast MACs (RFC 7042 documentation block, all-zero, all-ones)
ALLOWED_MAC_PREFIX = ("00:00:5e:00:53:",)
ALLOWED_MAC = {"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"}


def is_placeholder(value):
    """Empty, templated or too short (< 4 characters) to be a credential."""
    value = value.strip()
    return len(value) < 4 or bool(PLACEHOLDER.match(value))


def _serial_concrete(name):
    if not name or name.endswith("/"):
        return False
    return not re.search(r"[<>*$?{}]|\.\.\.|…", name)


def scan_line(line, code):
    """Yield (rule, detail, matched text) for one line of text."""
    m = PRIVATE_KEY.search(line)
    if m:
        yield "secret-private-key", "", m.group(0)
    for m in TOKENS.finditer(line):
        yield "secret-token", "", m.group(1)
    m = WIFI_PSK.match(line)
    if m:  # a Wi-Fi line is reported once, as wifi-psk
        if not is_placeholder(m.group("v")):
            yield "wifi-psk", "", m.group("v")
    else:
        hit_assign = False
        for m in ASSIGN_QUOTED.finditer(line):
            if not is_placeholder(m.group("v")):
                hit_assign = True
                yield "secret-assignment", "", m.group("v")
        if not code and not hit_assign:
            m = ASSIGN_BARE.match(line)
            if m and not is_placeholder(m.group("v")):
                yield "secret-assignment", "", m.group("v")
    for m in IPV4.finditer(line):
        try:
            addr = ipaddress.IPv4Address(m.group(0))
        except ValueError:
            continue
        if any(addr in net for net in PRIVATE_V4):
            yield "private-ipv4", "", m.group(0)
    for m in IPV6.finditer(line):
        try:
            addr = ipaddress.IPv6Address(m.group(1))
        except ValueError:
            continue
        if any(addr in net for net in PRIVATE_V6):
            yield "private-ipv6", "", m.group(1)
    for m in TAILNET.finditer(line):
        yield "tailnet-name", "", m.group(0)
    for m in MAC.finditer(line):
        mac = m.group(0).lower().replace("-", ":")
        if mac in ALLOWED_MAC or mac.startswith(ALLOWED_MAC_PREFIX):
            continue
        yield "mac-address", "", m.group(0)
    for m in SERIAL_BY_ID.finditer(line):
        if _serial_concrete(m.group("v")):
            yield "serial-by-id", "", m.group("v")
    for m in COORD.finditer(line):
        lat, lon = float(m.group(1)), float(m.group(2))
        # Both below 1 degree: number lists (band edges, gains), not a place.
        if abs(lat) <= 90 and abs(lon) <= 180 and max(abs(lat), abs(lon)) >= 1:
            yield "coordinates", "", m.group(0)


def scan_text(path, text):
    code = Path(path).suffix.lower() in CODE_EXT
    out = []
    for no, line in enumerate(text.splitlines(), 1):
        for rule, detail, hit in scan_line(line, code):
            out.append(Finding(path, no, rule, detail, hit))
    return out


# ---------------------------------------------------------------- images

class Broken(Exception):
    pass


def _tiff_has_gps(data):
    """True if a TIFF/Exif structure has a GPS IFD pointer in IFD0."""
    tags = _tiff_ifd0_tags(data)
    return 0x8825 in tags


def _tiff_ifd0_tags(data):
    if len(data) < 8:
        raise Broken("short TIFF header")
    order = data[:2]
    if order == b"II":
        end = "<"
    elif order == b"MM":
        end = ">"
    else:
        raise Broken("bad TIFF byte order")
    magic, off = struct.unpack(end + "HI", data[2:8])
    if magic != 42:
        raise Broken("bad TIFF magic")
    if off + 2 > len(data):
        raise Broken("IFD0 out of range")
    (count,) = struct.unpack(end + "H", data[off:off + 2])
    if off + 2 + 12 * count > len(data):
        raise Broken("IFD0 truncated")
    return {struct.unpack(end + "H", data[off + 2 + 12 * i: off + 4 + 12 * i])[0] for i in range(count)}


def _xmp_has_gps(payload):
    return b"GPSLatitude" in payload or b"GPSLongitude" in payload or b"exif:GPS" in payload


def scan_jpeg(data):
    """Return a list of (rule, detail) for a JPEG byte string."""
    if data[:2] != b"\xff\xd8":
        raise Broken("no JPEG SOI")
    out = []
    pos = 2
    while True:
        if pos + 4 > len(data):
            raise Broken("truncated before SOS")
        if data[pos] != 0xFF:
            raise Broken("marker expected")
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker == 0xD9:
            raise Broken("EOI before SOS")
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            pos += 2
            continue
        (length,) = struct.unpack(">H", data[pos + 2:pos + 4])
        if length < 2 or pos + 2 + length > len(data):
            raise Broken("segment length out of range")
        payload = data[pos + 4:pos + 2 + length]
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            out.append(("metadata", "jpeg exif"))
            if _tiff_has_gps(payload[6:]):
                out.append(("metadata-gps", "jpeg exif gps"))
        elif marker == 0xE1 and payload.startswith(b"http://ns.adobe.com/"):
            out.append(("metadata", "jpeg xmp"))
            if _xmp_has_gps(payload):
                out.append(("metadata-gps", "jpeg xmp gps"))
        elif marker == 0xE1:
            out.append(("metadata", "jpeg app1"))
        elif marker == 0xED:
            out.append(("metadata", "jpeg iptc"))
        elif marker == 0xFE:
            out.append(("metadata", "jpeg comment"))
        if marker == 0xDA:
            break
        pos += 2 + length
    if data.rstrip(b"\x00")[-2:] != b"\xff\xd9":
        raise Broken("no JPEG EOI")
    return out


def scan_png(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise Broken("no PNG signature")
    out = []
    pos = 8
    seen_ihdr = False
    while True:
        if pos + 12 > len(data):
            raise Broken("truncated chunk")
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        if pos + 12 + length > len(data):
            raise Broken("chunk length out of range")
        body = data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])
        if zlib.crc32(ctype + body) & 0xFFFFFFFF != crc:
            raise Broken("chunk CRC mismatch")
        if not seen_ihdr and ctype != b"IHDR":
            raise Broken("IHDR not first")
        seen_ihdr = True
        if ctype == b"eXIf":
            out.append(("metadata", "png exif"))
            if _tiff_has_gps(body):
                out.append(("metadata-gps", "png exif gps"))
        elif ctype in (b"tEXt", b"iTXt", b"zTXt"):
            keyword = body.split(b"\x00", 1)[0].decode("latin-1", "replace")
            xmp = keyword == "XML:com.adobe.xmp"
            out.append(("metadata", "png xmp" if xmp else f"png {ctype.decode()}"))
            if xmp and _xmp_has_gps(body):
                out.append(("metadata-gps", "png xmp gps"))
        pos += 12 + length
        if ctype == b"IEND":
            break
    return out


def scan_webp(data):
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise Broken("no RIFF/WEBP header")
    (size,) = struct.unpack("<I", data[4:8])
    if size + 8 > len(data) or size < 4:
        raise Broken("RIFF size out of range")
    out = []
    pos, end = 12, 8 + size
    if pos >= end:
        raise Broken("no chunks")
    while pos < end:
        if pos + 8 > end:
            raise Broken("truncated chunk")
        ctype, length = struct.unpack("<4sI", data[pos:pos + 8])
        if pos + 8 + length > end:
            raise Broken("chunk length out of range")
        body = data[pos + 8:pos + 8 + length]
        if ctype == b"EXIF":
            out.append(("metadata", "webp exif"))
            tiff = body[6:] if body.startswith(b"Exif\x00\x00") else body
            if _tiff_has_gps(tiff):
                out.append(("metadata-gps", "webp exif gps"))
        elif ctype == b"XMP ":
            out.append(("metadata", "webp xmp"))
            if _xmp_has_gps(body):
                out.append(("metadata-gps", "webp xmp gps"))
        pos += 8 + length + (length & 1)
    return out


def _gif_subblocks(data, pos):
    chunks = []
    while True:
        if pos >= len(data):
            raise Broken("truncated sub-blocks")
        n = data[pos]
        pos += 1
        if n == 0:
            return pos, b"".join(chunks)
        if pos + n > len(data):
            raise Broken("sub-block out of range")
        chunks.append(data[pos:pos + n])
        pos += n


def scan_gif(data):
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 13:
        raise Broken("no GIF header")
    out = []
    flags = data[10]
    pos = 13 + (3 * (2 << (flags & 7)) if flags & 0x80 else 0)
    while True:
        if pos >= len(data):
            raise Broken("no GIF trailer")
        kind = data[pos]
        if kind == 0x3B:
            return out
        if kind == 0x21:
            if pos + 2 > len(data):
                raise Broken("truncated extension")
            label = data[pos + 1]
            pos, body = _gif_subblocks(data, pos + 2)
            if label == 0xFE:
                out.append(("metadata", "gif comment"))
            elif label == 0xFF:
                if body.startswith(b"XMP DataXMP"):
                    out.append(("metadata", "gif xmp"))
                    if _xmp_has_gps(body):
                        out.append(("metadata-gps", "gif xmp gps"))
                elif not body.startswith((b"NETSCAPE2.0", b"ANIMEXTS1.0")):
                    out.append(("metadata", "gif application extension"))
        elif kind == 0x2C:
            if pos + 10 > len(data):
                raise Broken("truncated image descriptor")
            lflags = data[pos + 9]
            pos += 10 + (3 * (2 << (lflags & 7)) if lflags & 0x80 else 0)
            pos += 1  # LZW minimum code size
            pos, _ = _gif_subblocks(data, pos)
        else:
            raise Broken("unknown GIF block")


def scan_tiff(data):
    tags = _tiff_ifd0_tags(data)
    out = []
    for tag, name in ((0x8769, "tiff exif"), (0x02BC, "tiff xmp"), (0x83BB, "tiff iptc")):
        if tag in tags:
            out.append(("metadata", name))
    if 0x8825 in tags:
        out.append(("metadata", "tiff gps"))
        out.append(("metadata-gps", "tiff gps"))
    return out


IMAGE_SCANNERS = {
    ".jpg": scan_jpeg, ".jpeg": scan_jpeg, ".png": scan_png, ".webp": scan_webp,
    ".gif": scan_gif, ".tif": scan_tiff, ".tiff": scan_tiff,
}


def scan_image(path, data):
    scanner = IMAGE_SCANNERS[Path(path).suffix.lower()]
    try:
        hits = scanner(data)
    except (Broken, struct.error, IndexError) as exc:
        return [Finding(path, 0, "image-broken", str(exc) if isinstance(exc, Broken) else "parse error")]
    return [Finding(path, 0, rule, detail) for rule, detail in hits]


# ---------------------------------------------------------------- files

def decode_text(data):
    """Return text, or None for binary content."""
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan_file(root, rel):
    full = Path(root) / rel
    try:
        if full.is_symlink():
            data = os.readlink(full).encode("utf-8", "surrogateescape")
        else:
            if full.stat().st_size > MAX_BYTES:
                return [Finding(rel, 0, "unreadable", "file too large")]
            data = full.read_bytes()
    except OSError as exc:
        return [Finding(rel, 0, "unreadable", type(exc).__name__)]
    if Path(rel).suffix.lower() in IMAGE_EXT and not full.is_symlink():
        return scan_image(rel, data)
    text = decode_text(data)
    if text is None:
        return [Finding(rel, 0, "binary-unreviewed")]
    return scan_text(rel, text)


# ---------------------------------------------------------------- allowlist

@dataclass
class Exception_:
    index: int
    path: str
    rule: str
    match: object  # str or None
    reason: str
    used: bool = False

    def covers(self, f):
        if f.rule != self.rule:
            return False
        if not (f.path == self.path or fnmatch.fnmatchcase(f.path, self.path)):
            return False
        return self.match is None or f.text == self.match


def load_allowlist(root):
    """Return (entries, findings). A missing file means no exceptions."""
    full = Path(root) / ALLOWLIST
    if not full.exists():
        return [], []
    try:
        doc = json.loads(full.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return [], [Finding(ALLOWLIST, 0, "allowlist-invalid", type(exc).__name__)]
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("entries"), list):
        return [], [Finding(ALLOWLIST, 0, "allowlist-invalid", "need version 1 and an entries list")]
    entries, findings = [], []
    for i, e in enumerate(doc["entries"]):
        where = f"entry {i}"
        if not isinstance(e, dict):
            findings.append(Finding(ALLOWLIST, 0, "allowlist-invalid", f"{where}: not an object"))
            continue
        unknown = set(e) - {"path", "rule", "match", "reason"}
        problems = []
        if unknown:
            problems.append("unknown keys " + ",".join(sorted(unknown)))
        if not isinstance(e.get("path"), str) or not e.get("path", "").strip():
            problems.append("path missing")
        if e.get("rule") not in TEXT_RULES + FILE_RULES:
            problems.append("rule missing or unknown")
        if "match" in e and (not isinstance(e["match"], str) or not e["match"]):
            problems.append("match must be a non-empty string")
        if not isinstance(e.get("reason"), str) or len(e.get("reason", "").strip()) < 10:
            problems.append("reason missing or too short")
        if problems:
            findings.append(Finding(ALLOWLIST, 0, "allowlist-invalid", f"{where}: " + "; ".join(problems)))
            continue
        entries.append(Exception_(i, e["path"], e["rule"], e.get("match"), e["reason"]))
    return entries, findings


def apply_allowlist(findings, entries, scanned, full_scan):
    kept = []
    match_texts = {e.match for e in entries if e.match}
    for f in findings:
        if f.path == ALLOWLIST and f.text in match_texts:
            continue  # the exception text itself, recorded right here
        hit = next((e for e in entries if e.covers(f)), None)
        if hit:
            hit.used = True
        else:
            kept.append(f)
    for e in entries:
        if e.used:
            continue
        relevant = full_scan or any(p == e.path or fnmatch.fnmatchcase(p, e.path) for p in scanned)
        if relevant:
            kept.append(Finding(ALLOWLIST, 0, "allowlist-stale", f"entry {e.index} ({e.rule}, {e.path}) matches nothing"))
    return kept


# ---------------------------------------------------------------- entry

def git_files(root):
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True,
                         capture_output=True, timeout=60).stdout
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def expand(root, paths):
    root = Path(root).resolve()
    out = []
    for p in paths:
        full = Path(p) if Path(p).is_absolute() else Path.cwd() / p
        if full.is_dir() and not full.is_symlink():
            for dirpath, dirs, files in os.walk(full):
                dirs[:] = sorted(d for d in dirs if d != ".git")
                for name in sorted(files):
                    out.append(_rel(root, Path(dirpath) / name))
        else:
            out.append(_rel(root, full))
    return out


def _rel(root, full):
    try:
        return Path(os.path.abspath(full)).relative_to(root).as_posix()
    except ValueError:
        return Path(os.path.abspath(full)).as_posix()


def run(root, paths=None):
    """Scan ``paths`` (relative to root) or every git-tracked file. Returns findings."""
    root = Path(root)
    full_scan = paths is None
    files = git_files(root) if full_scan else list(paths)
    findings = []
    for rel in files:
        findings.extend(scan_file(root, rel))
    entries, problems = load_allowlist(root)
    findings = apply_allowlist(findings, entries, files, full_scan) + problems
    findings.sort(key=lambda f: (f.path, f.line, f.rule))
    return findings
