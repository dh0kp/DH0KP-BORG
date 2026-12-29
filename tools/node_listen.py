#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Receive the BORG node's signed Wi-Fi telemetry (#22). Receive only.

    python3 tools/node_listen.py --key-file ~/.config/borg/node.key [--seconds 30]

Prints every correctly signed, non-replayed line; counts the rest. At the end one
line per node and boot: received, lost (gaps in seq) and the seq range.
"""
import argparse
import pathlib
import socket
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.node.telemetry import MAX_DATAGRAM, PORT, LinkStats, Receiver  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--key-file", default=str(pathlib.Path.home() / ".config/borg/node.key"))
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--seconds", type=float, default=0, help="stop after this time (0: run)")
    a = ap.parse_args(argv)
    rx = Receiver(bytes.fromhex(pathlib.Path(a.key_file).expanduser().read_text().strip()))
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # next to borg-monitor (#23): both get the broadcast
    s.bind(("", a.port))
    s.settimeout(1.0)
    end = time.monotonic() + a.seconds if a.seconds else None
    ok = 0
    stats = LinkStats()
    while end is None or time.monotonic() < end:
        try:
            data, _ = s.recvfrom(MAX_DATAGRAM + 1)
        except socket.timeout:
            continue
        msg = rx.accept(data)
        if msg:
            ok += 1
            stats.add(msg)
            print(f"{time.strftime('%H:%M:%S')} {msg['node']} seq={msg['seq']} {msg['payload']}", flush=True)
    print(f"accepted {ok}, rejected {rx.rejected}")
    for b in stats.summary():
        print(f"boot {b['node']} {b['boot']}: received {b['received']}, lost {b['lost']}, "
              f"seq {b['first_seq']}..{b['last_seq']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
