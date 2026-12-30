#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Provision the BORG node's Wi-Fi over the USB console (#22). Run it yourself.

    python3 tools/node_provision.py --port /dev/ttyUSB0 --key-file ~/.config/borg/node.key
    python3 tools/node_provision.py --port /dev/ttyUSB0 --open --key-file ~/.config/borg/node.key
    python3 tools/node_provision.py --port /dev/ttyUSB0 --clear

Asks for SSID and passphrase on the terminal (the passphrase is not echoed and
not stored on the host). --open is for a network without a passphrase: anyone in
range can then read the telemetry and pose as that network (ADR-0015). Creates a random 32-byte telemetry key in --key-file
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
from borg.node.telemetry import passphrase_problem, prov_line  # noqa: E402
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


def prov_answer(text: str) -> str:
    """The first BORG PROV answer of a console line. On the bench (2026-12-27, #22) the
    answer arrived cut after 32 characters and repeated up to the 200-character cap of
    SerialLink; keep only the first copy and say when the line looks cut."""
    first = "BORG PROV" + text[len("BORG PROV"):].split("BORG ", 1)[0].rstrip()
    whole = "restart=" in first or "reason=" in first or first.endswith((" auth=open", " auth=wpa2"))
    if first != text or not whole:
        first += "  (Antwortzeile unvollständig empfangen)"
    return first


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True)
    ap.add_argument("--key-file", default=str(pathlib.Path.home() / ".config/borg/node.key"))
    ap.add_argument("--open", action="store_true", help="open network without passphrase (asked for explicitly, ADR-0015)")
    ap.add_argument("--baud", choices=("auto", "115200", "921600"), default="auto",
                    help="console rate: auto tries 921600 (firmware 0.7.0 and later, ADR-0019 amendment 3), "
                         "then 115200")
    ap.add_argument("--clear", action="store_true", help="factory reset: erase the whole NVS partition of the node (Wi-Fi settings and key)")
    a = ap.parse_args(argv)
    if a.clear:
        line = "PROV CLEAR"
    else:
        ssid = input("WLAN-SSID: ")
        psk = "" if a.open else getpass.getpass("WLAN-Passwort (wird nicht angezeigt): ")
        problem = None if a.open else passphrase_problem(psk)
        if not 1 <= len(ssid.encode()) <= 32:
            problem = "SSID muss 1 bis 32 Bytes haben."
        if problem:
            del psk
            print(problem + " Nichts gesendet.")
            return 2
        if a.open:
            print("Offenes WLAN: Telemetrie ist für alle im Netz lesbar (signiert, nicht verschlüsselt).")
        line = prov_line(ssid, psk, load_or_create_key(pathlib.Path(a.key_file).expanduser()), open_net=a.open)
        del psk
    link = SerialLink.auto(a.port) if a.baud == "auto" else SerialLink(a.port, baud=int(a.baud))
    # Opening the port can reset the board (DTR/RTS on the S3's CH343 bridge, bench 2026-12-29):
    # a line sent during the boot is lost. Wait for the PTT task's start line, at most 4 s.
    boot_end = time.monotonic() + 4
    while time.monotonic() < boot_end and not any(t.startswith("BORG PTT state=") for t in link.lines):
        time.sleep(0.1)
    time.sleep(0.3)
    link.send(line)
    del line
    end = time.monotonic() + 5
    while time.monotonic() < end:
        for text in list(link.lines):
            if text.startswith("BORG PROV"):
                answer = prov_answer(text)
                print(answer)            # the firmware prints lengths only, never the secrets
                if "need=clear" in answer:
                    print("Schon eingerichtet: erst mit --clear löschen, dann neu einrichten.")
                return 0 if "result=ok" in answer or "result=cleared" in answer else 1
        time.sleep(0.1)
    print("no answer from the node (firmware 0.4.0 or newer?). It may still have been set: a node "
          "that restarts with 'BORG WIFI state=starting' is provisioned; check with tools/node_listen.py.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
