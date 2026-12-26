#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only preflight for running borg-core on a shared Linux host (#24).

Changes nothing: it creates no files or directories, installs nothing and
starts no service. The only side effect is a short bind() to the chosen
loopback port to check that it is free (closed immediately).

    python3 tools/preflight.py [--port 8740] [--data DIR] [--min-free-mb 200] [--json]

Exit 0 = all checks passed, 1 = at least one check failed. Output contains
no hostnames, user names or addresses, so it can be pasted into a public issue.
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import shutil
import socket
import sys

MIN_PYTHON = (3, 11)


def check_python(version=None) -> dict:
    v = tuple((version or sys.version_info)[:3])
    ok = v[:2] >= MIN_PYTHON
    return {"check": "python", "ok": ok, "detail": f"{'.'.join(map(str, v))} (need >= "
            f"{'.'.join(map(str, MIN_PYTHON))})"}


def check_not_root(euid=None) -> dict:
    euid = os.geteuid() if euid is None else euid
    return {"check": "not-root", "ok": euid != 0,
            "detail": "running unprivileged" if euid != 0 else "must not run as root"}


def _bind_error(family: int, host: str, port: int) -> OSError | None:
    """Return the error of a short test bind, or None if it worked. Creating
    the socket can fail too (e.g. IPv6 disabled in the kernel)."""
    try:
        s = socket.socket(family, socket.SOCK_STREAM)
    except OSError as exc:
        return exc
    try:
        # Same option the HTTP server uses, so TIME_WAIT sockets of a previous
        # run do not make a restart fail; a listening socket still blocks.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        s.bind((host, port))
        return None
    except OSError as exc:
        return exc
    finally:
        s.close()


def check_port_free(port: int) -> dict:
    """The port must be free on IPv4 and, where the host has it, IPv6 loopback,
    so the conflict matrix also catches a service listening on [::1]."""
    err = _bind_error(socket.AF_INET, "127.0.0.1", port)
    if err is not None:
        return {"check": "port", "ok": False,
                "detail": f"loopback port {port} not available on IPv4 ({err.strerror})"}
    # Only "address in use" counts on IPv6; no IPv6 at all (EAFNOSUPPORT,
    # EADDRNOTAVAIL, ...) means nothing can listen there, so the check is skipped.
    if socket.has_ipv6:
        err6 = _bind_error(socket.AF_INET6, "::1", port)
        if err6 is not None and err6.errno == errno.EADDRINUSE:
            return {"check": "port", "ok": False,
                    "detail": f"loopback port {port} in use on IPv6 ({err6.strerror})"}
    return {"check": "port", "ok": True, "detail": f"loopback port {port} is free"}


def _existing_parent(path: str) -> str:
    p = os.path.abspath(path)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def check_data_dir(path: str, min_free_mb: int) -> list[dict]:
    base = _existing_parent(path)
    free_mb = shutil.disk_usage(base).free // (1024 * 1024)
    if os.path.exists(path) and not os.path.isdir(path):
        dir_check = {"check": "data-dir", "ok": False, "detail": "exists but is not a directory"}
    elif os.path.isdir(path):
        ok = os.access(path, os.W_OK)
        dir_check = {"check": "data-dir", "ok": ok,
                     "detail": "exists and is writable" if ok else "not writable for this account"}
    else:
        # The unit's ReadWritePaths= needs the directory before start.
        dir_check = {"check": "data-dir", "ok": False,
                     "detail": "does not exist; create it before installing (docs/DEPLOY.md)"}
    return [
        dir_check,
        {"check": "disk-free", "ok": free_mb >= min_free_mb,
         "detail": f"{free_mb} MiB free (need >= {min_free_mb})"},
    ]


def check_memory(min_avail_mb: int, meminfo: str = "/proc/meminfo") -> dict:
    try:
        with open(meminfo, encoding="ascii") as f:
            vals = {line.split(":")[0]: int(line.split()[1]) for line in f if ":" in line}
        avail = vals["MemAvailable"] // 1024
    except (OSError, KeyError, ValueError, IndexError):
        return {"check": "memory", "ok": False, "detail": "MemAvailable not readable"}
    return {"check": "memory", "ok": avail >= min_avail_mb,
            "detail": f"{avail} MiB available (need >= {min_avail_mb})"}


def run(port: int, data: str, min_free_mb: int, min_mem_mb: int) -> list[dict]:
    return [check_python(), check_not_root(), check_port_free(port),
            *check_data_dir(data, min_free_mb), check_memory(min_mem_mb)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8740)
    ap.add_argument("--data", default=os.path.expanduser("~/.local/share/borg-core"))
    ap.add_argument("--min-free-mb", type=int, default=200)
    ap.add_argument("--min-mem-mb", type=int, default=256)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    results = run(a.port, a.data, a.min_free_mb, a.min_mem_mb)
    ok = all(r["ok"] for r in results)
    if a.json:
        print(json.dumps({"preflight": "borg-core", "ok": ok, "checks": results}, indent=2))
    else:
        for r in results:
            print(f"[{'ok' if r['ok'] else 'FAIL'}] {r['check']}: {r['detail']}")
        print("preflight:", "passed" if ok else "FAILED (nothing was changed)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
