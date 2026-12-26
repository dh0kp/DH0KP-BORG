# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-mostly client for Hamlib's rigctld/rotctld TCP protocol (#46, PoC 1).

Standard library only. No Hamlib code is imported or linked: the adapter
talks to a separately started rigctld/rotctld process over loopback TCP
(process boundary, see ADR-0005 and docs/ADAPTERS.md).

Protocol form: every command is sent with the Extended Response prefix "+",
e.g. "+f\\n". rigctld then answers with a header line "<long_name>:",
"Key: value" lines and always a final "RPRT <code>" line. That gives an
explicit end marker and named fields for every command, also for get
commands, which in the default form answer with bare value lines and no
RPRT on success. Bare lines would force the client to know the line count
per command and to guess when a reply is short.

Safety boundaries (tested in tests/test_hamlib_adapter.py):
  * Loopback only. The host must be an IP literal that is loopback
    (127.0.0.0/8 or ::1); names and other addresses raise ValueError before
    any socket is opened.
  * Command allowlist. Only f, m, t (rig) and p (rotor) are read commands;
    F and M (rig) are sent only if the client was built with allow_tune=True.
    Everything else, in particular PTT (T, \\set_ptt) and rotor motion
    (P, M, K, S on rotctld), is refused before any byte is sent.
  * No PTT path. The adapter offers no PTT command at all. Keying belongs to
    the local guard (borg.guard.TxGuard, LOCAL source) and to a separate,
    gate-checked path that is not built yet.
  * Strict parsing. An unexpected reply, a negative RPRT, an over-long reply
    or a timeout raises an exception and drops the connection; the client
    never guesses a value.
"""
from __future__ import annotations

import ipaddress
import math
import re
import socket
import time
from dataclasses import dataclass

DEFAULT_RIG_PORT = 4532
DEFAULT_ROT_PORT = 4533
MAX_REPLY_BYTES = 4096
MAX_REPLY_LINES = 16

_RPRT = re.compile(r"^RPRT (-?[0-9]+)$")
_FIELD = re.compile(r"^([A-Za-z][A-Za-z0-9 _/-]*): (.*)$")
_ARG = re.compile(r"^[A-Za-z0-9.+-]+$")
_MODE = re.compile(r"^[A-Z][A-Z0-9]*$")
_HZ = re.compile(r"^[0-9]+(?:\.0+)?$")
_INT = re.compile(r"^-?[0-9]+$")
_FLOAT = re.compile(r"^-?[0-9]+(?:\.[0-9]+)?$")


class HamlibError(Exception):
    """Base class for all adapter errors."""


class HamlibProtocolError(HamlibError):
    """The daemon answered something the parser did not expect."""


class HamlibTimeout(HamlibError):
    """No complete reply within the timeout."""


RIG_ENAVAIL = -11   # Hamlib: feature not available


class HamlibRprtError(HamlibError):
    """The daemon reported a negative RPRT code."""

    def __init__(self, command: str, code: int):
        super().__init__(f"{command}: RPRT {code}")
        self.command = command
        self.code = code


class SafetyRefusal(HamlibError, PermissionError):
    """A command was refused locally; nothing was sent to the daemon."""


def require_loopback(host: str) -> str:
    """Return host if it is a loopback IP literal, else raise ValueError."""
    try:
        addr = ipaddress.ip_address(host)
    except (ValueError, TypeError):
        raise ValueError(f"host must be a loopback IP literal, got {host!r}") from None
    if not addr.is_loopback:
        raise ValueError(f"host {host!r} is not loopback; only 127.0.0.0/8 and ::1 are allowed")
    return str(addr)


@dataclass(frozen=True)
class Mode:
    mode: str
    passband_hz: int


@dataclass(frozen=True)
class Position:
    azimuth_deg: float
    elevation_deg: float


class _Client:
    # short command -> (long name, expected reply fields)
    _COMMANDS: dict[str, tuple[str, tuple[str, ...]]] = {}
    _WRITE: frozenset = frozenset()

    def __init__(self, host: str = "127.0.0.1", port: int = 0, timeout: float = 2.0,
                 allow_tune: bool = False):
        self.host = require_loopback(host)
        if not (isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536):
            raise ValueError(f"port must be 1..65535, got {port!r}")
        if not (isinstance(timeout, (int, float)) and timeout > 0):
            raise ValueError("timeout must be > 0")
        self.port = port
        self.timeout = float(timeout)
        self.allow_tune = allow_tune is True
        self._sock: socket.socket | None = None
        self._buf = b""

    # -- connection -------------------------------------------------------
    def _connect(self) -> socket.socket:
        if self._sock is None:
            try:
                s = socket.create_connection((self.host, self.port), timeout=self.timeout)
            except socket.timeout:
                raise HamlibTimeout(f"connect to {self.host}:{self.port} timed out") from None
            except OSError as exc:
                raise HamlibError(f"connect to {self.host}:{self.port} failed: {exc}") from None
            if not ipaddress.ip_address(s.getpeername()[0]).is_loopback:  # defensive
                s.close()
                raise ValueError("peer is not loopback")
            self._sock, self._buf = s, b""
        return self._sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock, self._buf = None, b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- protocol ---------------------------------------------------------
    def _check(self, cmd: str, args: tuple[str, ...]) -> None:
        if cmd not in self._COMMANDS:
            raise SafetyRefusal(f"command {cmd!r} is not offered by this adapter")
        if cmd in self._WRITE and not self.allow_tune:
            raise SafetyRefusal(f"{self._COMMANDS[cmd][0]} needs allow_tune=True")
        for a in args:
            if not (isinstance(a, str) and _ARG.fullmatch(a)):
                raise SafetyRefusal(f"argument {a!r} rejected")

    def _readline(self, deadline: float) -> str:
        sock = self._sock
        while b"\n" not in self._buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise HamlibTimeout("reply timed out")
            sock.settimeout(left)
            try:
                chunk = sock.recv(1024)
            except socket.timeout:
                raise HamlibTimeout("reply timed out") from None
            if not chunk:
                raise HamlibProtocolError("connection closed mid-reply")
            self._buf += chunk
            if len(self._buf) > MAX_REPLY_BYTES:
                raise HamlibProtocolError("reply too long")
        line, self._buf = self._buf.split(b"\n", 1)
        try:
            return line.decode("ascii").rstrip("\r")
        except UnicodeDecodeError:
            raise HamlibProtocolError("reply is not ASCII") from None

    def _transact(self, cmd: str, *args: str) -> dict[str, str]:
        """Send one allowlisted command and return its reply fields."""
        self._check(cmd, args)
        name, keys = self._COMMANDS[cmd]
        try:
            return self._exchange(cmd, name, keys, args)
        except BaseException:
            self.close()  # stream state unknown: never reuse it
            raise

    def _exchange(self, cmd, name, keys, args) -> dict[str, str]:
        sock = self._connect()
        if self._buf:
            raise HamlibProtocolError("unsolicited data before command")
        line = "+" + " ".join((cmd,) + tuple(args)) + "\n"
        deadline = time.monotonic() + self.timeout
        try:
            sock.settimeout(self.timeout)
            sock.sendall(line.encode("ascii"))
        except socket.timeout:
            raise HamlibTimeout("send timed out") from None
        except OSError as exc:
            raise HamlibError(f"send failed: {exc}") from None
        lines = []
        while True:
            ln = self._readline(deadline)
            m = _RPRT.fullmatch(ln)
            if m:
                code = int(m.group(1))
                break
            lines.append(ln)
            if len(lines) > MAX_REPLY_LINES:
                raise HamlibProtocolError("too many reply lines")
        if code != 0:
            raise HamlibRprtError(name, code)
        if self._buf:
            raise HamlibProtocolError("data after RPRT")
        if not lines or not (lines[0] == f"{name}:" or lines[0].startswith(f"{name}: ")):
            raise HamlibProtocolError(f"{name}: missing or wrong header in {lines[:1]!r}")
        fields: dict[str, str] = {}
        for ln in lines[1:]:
            fm = _FIELD.fullmatch(ln)
            if not fm or fm.group(1) in fields:
                raise HamlibProtocolError(f"{name}: unexpected line {ln!r}")
            fields[fm.group(1)] = fm.group(2).strip()
        if set(fields) != set(keys):
            raise HamlibProtocolError(f"{name}: expected fields {list(keys)}, got {list(fields)}")
        return fields


class RigctldClient(_Client):
    """rigctld client: frequency, mode/passband and PTT state are readable;
    frequency and mode are settable only with allow_tune=True. No PTT command."""

    _COMMANDS = {
        "f": ("get_freq", ("Frequency",)),
        "m": ("get_mode", ("Mode", "Passband")),
        "t": ("get_ptt", ("PTT",)),
        "F": ("set_freq", ()),
        "M": ("set_mode", ()),
    }
    _WRITE = frozenset({"F", "M"})

    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_RIG_PORT,
                 timeout: float = 2.0, allow_tune: bool = False):
        super().__init__(host, port, timeout, allow_tune)

    def get_frequency(self) -> int:
        v = self._transact("f")["Frequency"]
        if not _HZ.fullmatch(v) or int(v.split(".")[0]) <= 0:
            self.close()
            raise HamlibProtocolError(f"get_freq: bad frequency {v!r}")
        return int(v.split(".")[0])

    def get_mode(self) -> Mode:
        f = self._transact("m")
        if not _MODE.fullmatch(f["Mode"]) or not _INT.fullmatch(f["Passband"]) \
                or int(f["Passband"]) < 0:
            self.close()
            raise HamlibProtocolError(f"get_mode: bad reply {f!r}")
        return Mode(f["Mode"], int(f["Passband"]))

    def get_ptt(self) -> bool | None:
        """Read-only PTT state as reported by the rig (any keyed state -> True).

        None means the rig cannot report PTT (RPRT -11, RIG_ENAVAIL; seen with
        Hamlib's dummy model 1 in CI). None is "unknown", never "released":
        callers must not treat it as safe.
        """
        try:
            v = self._transact("t")["PTT"]
        except HamlibRprtError as exc:
            if exc.code == RIG_ENAVAIL:
                return None
            raise
        if v not in ("0", "1", "2", "3"):
            self.close()
            raise HamlibProtocolError(f"get_ptt: bad value {v!r}")
        return v != "0"

    def set_frequency(self, hz: int) -> None:
        if not (isinstance(hz, int) and not isinstance(hz, bool) and 0 < hz < 10**12):
            raise ValueError(f"frequency must be a positive integer in Hz, got {hz!r}")
        self._transact("F", str(hz))

    def set_mode(self, mode: str, passband_hz: int = 0) -> None:
        """passband_hz 0 lets the rig choose its normal passband."""
        if not (isinstance(mode, str) and _MODE.fullmatch(mode)):
            raise ValueError(f"mode must be an upper-case Hamlib mode name, got {mode!r}")
        if not (isinstance(passband_hz, int) and not isinstance(passband_hz, bool)
                and 0 <= passband_hz < 10**6):
            raise ValueError(f"passband must be 0..999999 Hz, got {passband_hz!r}")
        self._transact("M", mode, str(passband_hz))

    def set_ptt(self, *_args, **_kw):
        raise SafetyRefusal("PTT is not offered by the rigctld adapter; keying goes through "
                            "the local guard and a separate gate-checked path (docs/ADAPTERS.md)")


class RotctldClient(_Client):
    """rotctld client: position read only. Motion is not released."""

    _COMMANDS = {"p": ("get_pos", ("Azimuth", "Elevation"))}

    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_ROT_PORT,
                 timeout: float = 2.0):
        super().__init__(host, port, timeout, allow_tune=False)

    def get_position(self) -> Position:
        f = self._transact("p")
        if not (_FLOAT.fullmatch(f["Azimuth"]) and _FLOAT.fullmatch(f["Elevation"])):
            self.close()
            raise HamlibProtocolError(f"get_pos: bad reply {f!r}")
        az, el = float(f["Azimuth"]), float(f["Elevation"])
        if not (math.isfinite(az) and math.isfinite(el)):
            raise HamlibProtocolError(f"get_pos: bad reply {f!r}")
        return Position(az, el)

    def _refuse(self, *_args, **_kw):
        raise SafetyRefusal("rotor motion is not released; the adapter reads position only "
                            "(docs/ADAPTERS.md)")

    set_position = move = park = stop = _refuse


MODULE_ID = "BORG-ADAPTER-HAMLIB-01"


def capability_manifest() -> dict:
    """Capability manifest (borg.capability-manifest v1) of the adapter.

    Only borg.radio.status is declared: it is exempt from the S3 binding
    because it is read-only. Tuning (opt-in) and the rotor position read are
    deliberately not declared: borg.radio.* setters and borg.rotor.* are bound
    to the tx/actuator classes and need a guard, which this adapter is not.
    """
    return {
        "contract": "borg.capability-manifest",
        "schema_version": 1,
        "module": {"id": MODULE_ID, "role": "radio", "firmware_version": "0.1.0-poc"},
        "capabilities": [{
            "id": "radio.status.hamlib",
            "interface": "borg.radio.status",
            "interface_version": "0.1",
            "safety_class": "none",
            "default_state": "idle",
            "status": "simulated",
            "evidence": [{
                "kind": "simulation",
                "date": "2026-12-26",
                "ref": "tests/test_hamlib_adapter.py (fake rigctld; Hamlib dummy rig in CI)",
            }],
            "notes": ("Reads frequency, mode/passband and PTT state over the rigctld TCP "
                      "protocol, loopback only. No PTT command. No real hardware tested."),
        }],
    }
