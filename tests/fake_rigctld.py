# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal fake rigctld/rotctld for tests (#46). Test helper, not a test module.

Listens on 127.0.0.1:0 in a background thread and answers f, m, F, M, t
(rig) and p (rotor) in the Extended Response form ("+" prefix). Every line
that arrives is recorded in `received`, so tests can prove that a command
never reached the daemon. Unknown commands get "RPRT -11" like rigctld.

Fault injection per command via `faults[cmd]`:
  "rprt"     -> "<name>:" then "RPRT -1"
  "garbage"  -> non-protocol text then "RPRT 0"
  "noheader" -> fields without the header line
  "badvalue" -> a field with a malformed value
  "hang"     -> no reply at all
"""
from __future__ import annotations

import socket
import threading

NAMES = {"f": "get_freq", "m": "get_mode", "t": "get_ptt", "F": "set_freq",
         "M": "set_mode", "p": "get_pos"}


class FakeDaemon:
    def __init__(self):
        self.received: list[str] = []
        self.faults: dict[str, str] = {}
        self.freq = 145000000
        self.mode, self.passband = "FM", 15000
        self.ptt = 0
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(4)
        self._srv.settimeout(0.1)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(2)
        self._srv.close()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn):
        conn.settimeout(0.1)
        buf = b""
        with conn:
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(1024)
                except socket.timeout:
                    continue
                except OSError:
                    return
                if not chunk:
                    return
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("ascii", "replace")
                    with self._lock:
                        self.received.append(line)
                    reply = self._answer(line)
                    if reply is not None:
                        try:
                            conn.sendall(reply.encode("ascii"))
                        except OSError:
                            return

    def _answer(self, line: str):
        body = line[1:] if line.startswith("+") else line
        parts = body.split()
        if not parts or parts[0] not in NAMES:
            return "RPRT -11\n"
        cmd, args = parts[0], parts[1:]
        name = NAMES[cmd]
        fault = self.faults.get(cmd)
        if fault == "hang":
            return None
        if fault == "rprt":
            return f"{name}:\nRPRT -1\n"
        if fault == "enavail":
            return f"{name}:\nRPRT -11\n"
        if fault == "garbage":
            return "hello there\nRPRT 0\n"
        if cmd == "f":
            v = "fourteen" if fault == "badvalue" else str(self.freq)
            fields = [f"Frequency: {v}"]
        elif cmd == "m":
            fields = [f"Mode: {self.mode}", f"Passband: {self.passband}"]
        elif cmd == "t":
            fields = [f"PTT: {'X' if fault == 'badvalue' else self.ptt}"]
        elif cmd == "p":
            fields = ["Azimuth: 0.000000", "Elevation: 0.000000"]
        elif cmd == "F":
            if len(args) != 1:
                return f"{name}:\nRPRT -1\n"
            self.freq = int(args[0])
            return f"{name}: {args[0]}\nRPRT 0\n"
        else:  # M
            if len(args) != 2:
                return f"{name}:\nRPRT -1\n"
            self.mode, pb = args[0], int(args[1])
            self.passband = pb or 2400
            return f"{name}: {args[0]} {args[1]}\nRPRT 0\n"
        head = "" if fault == "noheader" else f"{name}:\n"
        return head + "\n".join(fields) + "\nRPRT 0\n"
