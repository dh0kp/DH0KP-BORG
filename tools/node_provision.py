#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Provision the BORG node's Wi-Fi over the USB console (#22). Run it yourself.

    python3 tools/node_provision.py --port /dev/ttyUSB0 --key-file ~/.config/borg/node.key
    python3 tools/node_provision.py --port /dev/ttyUSB0 --clear

Asks for SSID and passphrase on the terminal (the passphrase is not echoed and
not stored on the host). Creates a random 32-byte telemetry key in --key-file
(mode 600) unless it exists. Nothing goes into the repository.
"""
import argparse
import getpass
import os
import pathlib
import secrets
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.node.telemetry import prov_line  # noqa: E402
from borg.radio_tx import SerialLink  # noqa: E402


def load_or_create_key(path: pathlib.Path) -> bytes:
    if path.exists():
        if path.stat().st_mode & 0o077:
            raise SystemExit(f"{path}: readable by others, expected mode 600")
        key = bytes.fromhex(path.read_text().strip())
        if len(key) != 32:
            raise SystemExit(f"{path}: expected a 32-byte key")
        return key
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex() + "\n")
    return key


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True)
    ap.add_argument("--key-file", default=str(pathlib.Path.home() / ".config/borg/node.key"))
    ap.add_argument("--clear", action="store_true", help="factory reset: erase the whole NVS partition of the node (Wi-Fi settings and key)")
    a = ap.parse_args(argv)
    if a.clear:
        line = "PROV CLEAR"
    else:
        ssid = input("WLAN-SSID: ")
        psk = getpass.getpass("WLAN-Passwort (wird nicht angezeigt): ")
        line = prov_line(ssid, psk, load_or_create_key(pathlib.Path(a.key_file).expanduser()))
        del psk
    link = SerialLink(a.port)
    link.send(line)
    del line
    end = time.monotonic() + 5
    while time.monotonic() < end:
        for text in list(link.lines):
            if text.startswith("BORG PROV"):
                print(text)              # the firmware prints lengths only, never the secrets
                if "need=clear" in text:
                    print("Schon eingerichtet: erst mit --clear löschen, dann neu einrichten.")
                return 0 if "result=ok" in text or "result=cleared" in text else 1
        time.sleep(0.1)
    print("no answer from the node (firmware 0.4.0 or newer?)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
