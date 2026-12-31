# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the read-only core API with simulated nodes, in the foreground:

    PYTHONPATH=src python3 -m borg.core --manifests contracts/examples [--port 8740]
    [--node-keys /path/outside/repo/node-keys.json [--node-counters /path/counters.json]]
    [--rigctld-port 4532] [--radio-images DIR] [--logbook /path/to/logbook.sqlite]
    [--spectrum-sim | --spectrum-iq FILE --spectrum-iq-format cs16 --spectrum-rate HZ]
    [--spectrum-centre-hz HZ] [--spectrum-bins 1024] [--rx-monitor-url URL]

--rigctld-port gives GET /v0/radio (COMMAND DECK RADIO, #275) a read-only
backend: a rigctld on 127.0.0.1 that is asked only f, m and t. Without it the
RADIO view shows UNKNOWN/RX.

--radio-images gives the RADIO view (k1_image) the directory where the RX
Monitor saves K1 clone images (private data, outside the repository). It is
opened read-only for each read and never created or changed; the view lists
at most the 20 newest images with name, size, UTC time and sha256, never the
image bytes or the path. Without it, or when the directory cannot be read,
k1_image reports available false.

--logbook gives GET /v0/log (COMMAND DECK LOG, #275) a logbook (#31) to show.
It is opened read-only (SQLite mode=ro) for each read and never created or
changed. Without it, or when the file cannot be read, the LOG view reports
available false.

--spectrum-sim or --spectrum-iq give GET /v0/spectrum (COMMAND DECK SPECTRUM,
#275) a simulation source: synthetic test tones, or the start of a recorded IQ
file (opened read-only; rate and centre frequency from the options, the file
has none). Both are labelled source "simulation"; the core has no live
spectrum source. Without one the SPECTRUM view reports available false.

--rx-monitor-url gives the module manifest (GET /v0/deck/modules, #49) the
address of the RX Monitor, a separate application: an http or https URL
without credentials. The deck shows it as a plain link and the core never
requests, checks or proxies it. Without it the deck shows "not configured".

--node-keys enables authenticated POST /v0/nodes/register and /heartbeat
(file format in borg.core.auth, mode 0600). Without it nothing changes.
Loopback only. Stops with Ctrl-C. Not a system service (see #24).
"""
from __future__ import annotations

import argparse
import signal
import sys
import threading
import time

from . import deck
from .auth import CounterStore, KeyringError, NodeKeyring
from .http import CoreServer, check_allow_host
from .k1_images import ImageDir
from .log_view import LogReader
from .radio_view import RigReader
from .registry import Registry
from .spectrum_view import DEFAULT_BINS, IqFileSpectrum, SyntheticSpectrum
from .sim import SimulatedNodes, load_manifests


def reload_keyring(auth, path) -> bool:
    """SIGHUP: load the keyring file again. On any error no node is accepted
    until a valid file is loaded (fail closed); the old keys are not kept, so a
    broken edit can never leave a revoked key valid."""
    try:
        new = NodeKeyring.load(path)
    except Exception as e:   # any error, also an unexpected one: never keep the old keys
        auth.replace_keyring(NodeKeyring({}))
        reason = str(e) if isinstance(e, (KeyringError, OSError)) else type(e).__name__
        print(f"borg.core: keyring reload failed, all nodes refused until fixed: {reason}",
              file=sys.stderr, flush=True)
        return False
    auth.replace_keyring(new)
    print(f"borg.core: keyring reloaded, authenticated nodes: {len(new)}",
          file=sys.stderr, flush=True)
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="borg.core", description=__doc__.splitlines()[0])
    ap.add_argument("--manifests", help="directory with *.json manifests (simulated); "
                    "required unless --node-keys is given")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0, help="0 = pick a free port")
    ap.add_argument("--ttl", type=float, default=10.0)
    ap.add_argument("--beat", type=float, default=2.0, help="simulated heartbeat period (s)")
    ap.add_argument("--node-keys", metavar="PATH",
                    help="node keyring (borg.core.node-keys, mode 0600, outside the repository)")
    ap.add_argument("--node-counters", metavar="PATH",
                    help="persistent replay-counter store (mode 0600); requires --node-keys")
    ap.add_argument("--max-skew", type=float, default=30.0,
                    help="allowed node timestamp deviation in seconds")
    ap.add_argument("--rigctld-port", type=int, metavar="PORT",
                    help="read-only rig backend for the RADIO view: rigctld on 127.0.0.1:PORT "
                    "(only f, m, t are sent)")
    ap.add_argument("--radio-images", metavar="DIR",
                    help="K1 clone image directory of the RX Monitor for the RADIO view, opened "
                    "read-only; never created or changed; only sha256 values are shown")
    ap.add_argument("--logbook", metavar="PATH",
                    help="logbook (#31) for the LOG view, opened read-only (SQLite mode=ro); "
                    "never created or changed")
    sp = ap.add_mutually_exclusive_group()
    sp.add_argument("--spectrum-sim", action="store_true",
                    help="synthetic spectrum source for the SPECTRUM view (labelled simulation)")
    sp.add_argument("--spectrum-iq", metavar="PATH",
                    help="recorded IQ file for the SPECTRUM view, opened read-only "
                    "(labelled simulation)")
    ap.add_argument("--spectrum-iq-format", choices=("cu8", "cs16", "cf32"), default="cs16")
    ap.add_argument("--spectrum-rate", type=int, metavar="HZ",
                    help="sample rate of the IQ file (required with --spectrum-iq; "
                    "synthetic default 48000)")
    ap.add_argument("--spectrum-centre-hz", type=int, default=0, metavar="HZ",
                    help="centre frequency shown for the source (default 0 = baseband)")
    ap.add_argument("--spectrum-bins", type=int, default=DEFAULT_BINS,
                    help="FFT bins, a power of two 64..4096")
    ap.add_argument("--rx-monitor-url", metavar="URL",
                    help="link to the RX Monitor (separate application) shown in the deck; "
                    "http or https, no credentials; never requested by the core")
    ap.add_argument("--allow-host", metavar="NAME[:PORT]",
                    help="one extra Host header accepted for GET (a local reverse proxy that "
                    "forwards its own name, #24); the bind stays loopback")
    args = ap.parse_args(argv)
    if args.allow_host is not None:
        try:
            check_allow_host(args.allow_host)
        except ValueError as e:
            ap.error(f"--allow-host: {e}")
    if args.rx_monitor_url is not None:
        try:
            deck.check_link_url(args.rx_monitor_url)
        except ValueError as e:
            ap.error(f"--rx-monitor-url: {e}")
    if args.manifests is None and args.node_keys is None:
        ap.error("--manifests is required unless --node-keys is given")
    if args.node_counters is not None and args.node_keys is None:
        ap.error("--node-counters requires --node-keys")
    keyring = counters = None
    if args.node_keys is not None:
        try:
            keyring = NodeKeyring.load(args.node_keys)
            counters = CounterStore(args.node_counters)
        except KeyringError as e:
            print(f"borg.core: {e}", file=sys.stderr)
            return 2
        if not counters.persistent:
            print("borg.core: warning: no --node-counters, replay counters reset on restart "
                  "(replay then bounded only by --max-skew)", file=sys.stderr, flush=True)
    try:
        rig = RigReader(args.rigctld_port) if args.rigctld_port is not None else None
    except ValueError as e:
        ap.error(f"--rigctld-port: {e}")
    spectrum = None
    try:
        if args.spectrum_iq is not None:
            if args.spectrum_rate is None:
                ap.error("--spectrum-iq requires --spectrum-rate")
            spectrum = IqFileSpectrum(args.spectrum_iq, args.spectrum_iq_format, args.spectrum_rate,
                                      args.spectrum_centre_hz, args.spectrum_bins)
        elif args.spectrum_sim:
            spectrum = SyntheticSpectrum(args.spectrum_bins, args.spectrum_rate or 48_000,
                                         args.spectrum_centre_hz)
    except ValueError as e:
        ap.error(f"spectrum source: {e}")
    lock = threading.Lock()
    reg = Registry(heartbeat_ttl_s=args.ttl)
    manifests = load_manifests(args.manifests) if args.manifests is not None else []
    sim = SimulatedNodes(reg, manifests, time.monotonic, lock).run(args.beat)
    srv = CoreServer(reg, args.host, args.port, lock=lock, keyring=keyring, counters=counters,
                     max_skew_s=args.max_skew, rig=rig,
                     radio_images=ImageDir(args.radio_images) if args.radio_images else None,
                     logbook=LogReader(args.logbook) if args.logbook else None,
                     spectrum=spectrum, rx_monitor_url=args.rx_monitor_url,
                     allow_host=args.allow_host).start()
    if keyring is not None and hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: reload_keyring(srv.auth, args.node_keys))
    host, port = srv.address
    auth = f", authenticated nodes: {len(keyring)}" if keyring is not None else ""
    print(f"borg.core read-only API on http://{host}:{port}/health (simulated nodes: {len(sim.ids)}"
          f"{auth})", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()
        sim.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
