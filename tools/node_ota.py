#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build, sign and serve a BORG node OTA image over Wi-Fi (ADR-0019, #23).

    python3 tools/node_ota.py --keygen ~/.config/borg/ota-signing.pem
    python3 tools/node_ota.py --build borg-node.bin --profile borg-node-esp32s3-n16r8-ota --out borg-node.ota
    python3 tools/node_ota.py --serve borg-node.ota --node borg-xxxxxx [--key-file ~/.config/borg/node.key]

--keygen writes a new ECDSA P-256 private key (mode 0600, never inside this repository)
and prints its public key; --install-pubkey also writes that public key to
firmware/borg-node/main/ota_pubkey.pem. --build appends the signed 118-byte trailer.
--serve waits for the node's telemetry, sends a signed cmd=ota, serves the file once
over TCP to the node's address only, then waits for the node to come back on a new boot.
The node checks SHA-256, board id, signature and the app image itself; it refuses OTA
while PTT is keyed. Nothing here transmits on the radio.
"""
import argparse
import hashlib
import json
import os
import pathlib
import socket
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.node import link as L  # noqa: E402

DEFAULT_SIGNING_KEY = pathlib.Path.home() / ".config/borg/ota-signing.pem"
DEFAULT_NODE_KEY = pathlib.Path.home() / ".config/borg/node.key"
PUBKEY_PATH = ROOT / "firmware/borg-node/main/ota_pubkey.pem"
ESP_IMAGE_MAGIC = 0xE9


def _inside_repo(p: pathlib.Path) -> bool:
    try:
        p.expanduser().resolve().relative_to(ROOT)
        return True
    except ValueError:
        return False


def known_profiles():
    out = set()
    for f in (ROOT / "hardware/builds").glob("*.json"):
        try:
            out.add(json.loads(f.read_text())["id"])
        except (OSError, ValueError, KeyError):
            pass
    return out


def need_cryptography():
    try:
        import cryptography  # noqa: F401
    except ImportError:
        raise SystemExit("node_ota: the Python package 'cryptography' is missing; it is needed to create keys "
                         "and sign images (Debian: apt install python3-cryptography)") from None


def public_pem(private_key) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return private_key.public_key().public_bytes(serialization.Encoding.PEM,
                                                 serialization.PublicFormat.SubjectPublicKeyInfo)


def keygen(path: pathlib.Path):
    need_cryptography()
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    path = path.expanduser()
    if _inside_repo(path):
        raise SystemExit("node_ota: refusing to write a private key inside the repository")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)     # never overwrites a key
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return key


def load_signing_key(path: pathlib.Path):
    need_cryptography()
    from cryptography.hazmat.primitives import serialization
    path = path.expanduser()
    if _inside_repo(path):
        raise SystemExit("node_ota: the signing key must not live inside the repository")
    st = path.stat()
    if st.st_mode & 0o077:
        raise SystemExit(f"node_ota: {path} is readable by others (mode {st.st_mode & 0o777:o}); chmod 600")
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def read_node_key(path: pathlib.Path) -> bytes:
    path = path.expanduser()
    if path.stat().st_mode & 0o077:
        raise SystemExit(f"node_ota: {path} is readable by others; chmod 600")
    key = bytes.fromhex(path.read_text().strip())
    if len(key) != 32:
        raise SystemExit("node_ota: node key must be 32 bytes hex")
    return key


def build(app_path: pathlib.Path, profile: str, signing_key) -> bytes:
    app = app_path.read_bytes()
    if not app or app[0] != ESP_IMAGE_MAGIC:
        raise SystemExit(f"node_ota: {app_path} is not an ESP app image (first byte 0x{ESP_IMAGE_MAGIC:02X})")
    if profile not in known_profiles():
        raise SystemExit(f"node_ota: unknown build profile {profile!r} (hardware/builds: {sorted(known_profiles())})")
    return L.build_ota(app, profile, signing_key)


def local_ip_towards(ip: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, L.CONTROL_PORT))         # no datagram is sent; only picks the route
        return s.getsockname()[0]
    finally:
        s.close()


OTA_TCP_PORT = 47803   # fixed, so a host firewall can allow exactly this port from the node (ADR-0019)


def serve(blob: bytes, link: "L.NodeLink", timeout: float = 30.0, retries: int = 5,
          bind_ip: str | None = None, log=print, tcp_port: int = OTA_TCP_PORT) -> bool:
    """Send cmd=ota and serve blob once to the node's address. True when all bytes went out."""
    if not link.wait_session(timeout):
        log(f"node_ota: no session with {link.finder.node} (no signed 1S answer)")
        return False
    ip, nboot = link._target()
    sha = hashlib.sha256(blob).hexdigest()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((bind_ip or local_ip_towards(ip), tcp_port))
        srv.listen(1)
        srv.settimeout(timeout / retries)
        port = srv.getsockname()[1]
        for attempt in range(1, retries + 1):
            link.command("ota", f"port={port} size={len(blob)} sha={sha}")
            log(f"node_ota: cmd=ota sent to {link.finder.node} boot {nboot} (attempt {attempt}), port {port}")
            try:
                conn, peer = srv.accept()
            except socket.timeout:
                continue
            if peer[0] != ip:                   # only the node may fetch the image
                conn.close()
                log(f"node_ota: refused a connection from {peer[0]}")
                continue
            with conn:
                conn.settimeout(timeout)
                conn.sendall(blob)
                conn.shutdown(socket.SHUT_WR)
            log(f"node_ota: served {len(blob)} bytes sha256={sha}")
            return True
        log(f"node_ota: the node did not connect to TCP port {port} "
            "(does the host firewall let the node in on that port?)")
        return False
    finally:
        srv.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    act = ap.add_mutually_exclusive_group(required=True)
    act.add_argument("--keygen", metavar="PATH", help="create a new P-256 signing key (mode 0600)")
    act.add_argument("--build", metavar="BIN", help="ESP app image (build/borg-node.bin) to sign")
    act.add_argument("--serve", metavar="OTA", help="signed OTA file to serve to --node")
    ap.add_argument("--install-pubkey", action="store_true",
                    help=f"with --keygen: also write the public key to {PUBKEY_PATH.relative_to(ROOT)}")
    ap.add_argument("--profile", help="build profile id (hardware/builds), e.g. borg-node-esp32s3-n16r8-ota")
    ap.add_argument("--sign-key", default=str(DEFAULT_SIGNING_KEY), help="private signing key (PEM)")
    ap.add_argument("--out", help="output OTA file (--build)")
    ap.add_argument("--node", help="node id, e.g. borg-4f7e04 (--serve)")
    ap.add_argument("--key-file", default=str(DEFAULT_NODE_KEY), help="node key, hex (--serve)")
    ap.add_argument("--wait", type=float, default=30.0, help="seconds to wait for the node's telemetry")
    ap.add_argument("--tcp-port", type=int, default=OTA_TCP_PORT,
                    help=f"TCP port the node fetches the image from (default {OTA_TCP_PORT}; 0: any free port)")
    a = ap.parse_args(argv)

    if a.keygen or a.build:
        need_cryptography()
    if a.keygen:
        key = keygen(pathlib.Path(a.keygen))
        pub = public_pem(key)
        sys.stdout.write(pub.decode())
        if a.install_pubkey:
            PUBKEY_PATH.write_bytes(pub)
            print(f"node_ota: public key written to {PUBKEY_PATH}", file=sys.stderr)
        return 0
    if a.install_pubkey:
        ap.error("--install-pubkey only with --keygen")

    if a.build:
        if not a.profile or not a.out:
            ap.error("--build needs --profile and --out")
        if _inside_repo(pathlib.Path(a.sign_key)):
            ap.error("the signing key must not live inside the repository")
        blob = build(pathlib.Path(a.build), a.profile, load_signing_key(pathlib.Path(a.sign_key)))
        pathlib.Path(a.out).write_bytes(blob)
        print(f"node_ota: {a.out}: {len(blob)} bytes, profile {a.profile}, "
              f"sha256={hashlib.sha256(blob).hexdigest()}")
        return 0

    if not a.node:
        ap.error("--serve needs --node")
    blob = pathlib.Path(a.serve).read_bytes()
    p = L.parse_ota(blob)
    if p is None:
        ap.error(f"{a.serve} is not a signed OTA file (trailer)")
    print(f"node_ota: {a.serve}: profile {p['board']}, app {len(p['app'])} bytes")
    finder = L.NodeFinder(read_node_key(pathlib.Path(a.key_file)), a.node).start()
    link = L.NodeLink(finder.rx.key, finder, want_audio=False)
    try:
        cur = finder.wait(a.wait)
        if cur is None:
            print(f"node_ota: no telemetry from {a.node} within {a.wait:g} s", file=sys.stderr)
            return 1
        print(f"node_ota: {a.node} at {cur[0]}, boot {cur[1]}")
        if not serve(blob, link, tcp_port=a.tcp_port):
            return 1
        back = finder.wait(120.0, newer_than=cur[1])
        if back is None:
            print("node_ota: the node did not come back on a new boot within 120 s", file=sys.stderr)
            return 1
        print(f"node_ota: {a.node} is back on boot {back[1]}; the image marks itself valid "
              "after 30 s of Wi-Fi without a fault (else rollback)")
        return 0
    finally:
        link.closed = True                      # no PTT U needed: OTA never keys; just stop the threads
        link.sock.close()
        finder.close()


if __name__ == "__main__":
    sys.exit(main())
