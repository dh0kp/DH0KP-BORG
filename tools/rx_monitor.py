#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Listen live to the radio's receive audio in a browser (#23). Receive only.

    python3 tools/rx_monitor.py --device /dev/snd/pcmC1D0c [--port 8073] [--log levels.jsonl]
    python3 tools/rx_monitor.py --test-tone             # no device: a 700 Hz test signal

Binds to 127.0.0.1 only. Open http://127.0.0.1:8073/ on the host, or tunnel it
(ssh -L 8073:127.0.0.1:8073 HOST). The page plays the audio, shows level
(peak and RMS in dBFS, clipping) and a waterfall. Nothing is ever played to
the sound card: the capture module refuses playback devices.
"""
import argparse
import array
import json
import math
import pathlib
import queue
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio.alsa_capture import Capture  # noqa: E402
from borg.core.http import _host_header_ok  # noqa: E402  (same DNS-rebinding rule as the core API)

RATE, PERIOD = 48000, 1024
CLIP = 32000
# The page has inline script and style and no third-party content; it may only talk to itself.
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def level(pcm: bytes) -> tuple[float, float, int]:
    """Peak and RMS in dBFS and the number of samples at or above the clip level."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if not a:
        return -120.0, -120.0, 0
    peak = max(max(a), -min(a))
    rms = math.sqrt(sum(x * x for x in a) / len(a))
    db = lambda v: 20 * math.log10(v / 32768) if v > 0 else -120.0  # noqa: E731
    return round(db(peak), 1), round(db(rms), 1), sum(1 for x in a if abs(x) >= CLIP)


class Hub:
    """One capture thread, any number of listeners, and a level summary per second."""

    def __init__(self, source, log_path=None):
        self.source, self.log_path = source, log_path
        self.listeners: list[queue.Queue] = []
        self.lock = threading.Lock()
        self.status = {"peak_dbfs": None, "rms_dbfs": None, "clipped": 0, "overruns": 0,
                       "seconds": 0, "max_peak_dbfs": -120.0, "error": None}

    def run(self):
        """Capture until the source fails; then the status says so and listeners end."""
        try:
            self._run()
        except Exception as e:                  # e.g. ENODEV when the USB card is pulled
            self.status.update(error=f"{type(e).__name__}: {e}", peak_dbfs=None, rms_dbfs=None)
            print(f"rx_monitor: capture stopped: {self.status['error']}", file=sys.stderr, flush=True)
            try:
                if self.log_path:
                    with open(self.log_path, "a") as f:
                        f.write(json.dumps({"t": round(time.time(), 1), **self.status}) + "\n")
            finally:                         # listeners always get the end mark
                with self.lock:
                    for q in self.listeners:
                        try:
                            q.put_nowait(None)
                        except queue.Full:
                            pass

    def _run(self):
        sec = {"peak": -120.0, "ms": [], "clip": 0, "t": time.time()}
        while True:
            pcm = self.source.read()
            with self.lock:
                for q in list(self.listeners):
                    try:
                        q.put_nowait(pcm)
                    except queue.Full:            # a slow browser loses audio, not the hub
                        pass
            p, r, c = level(pcm)
            sec["peak"], sec["clip"] = max(sec["peak"], p), sec["clip"] + c
            sec["ms"].append((10 ** (r / 20)) ** 2 if r > -120 else 0.0)
            if time.time() - sec["t"] >= 1.0:
                ms = sum(sec["ms"]) / len(sec["ms"])       # RMS over the whole second
                rms = round(10 * math.log10(ms), 1) if ms > 0 else -120.0
                self.status.update(peak_dbfs=sec["peak"], rms_dbfs=rms, clipped=sec["clip"],
                                   overruns=getattr(self.source, "overruns", 0),
                                   seconds=self.status["seconds"] + 1,
                                   max_peak_dbfs=max(self.status["max_peak_dbfs"], sec["peak"]))
                if self.log_path:
                    with open(self.log_path, "a") as f:
                        f.write(json.dumps({"t": round(sec["t"], 1), **self.status}) + "\n")
                sec = {"peak": -120.0, "ms": [], "clip": 0, "t": time.time()}

    def subscribe(self) -> queue.Queue:
        q = queue.Queue(maxsize=64)
        with self.lock:                  # same lock as the failure notice: no listener is missed
            if self.status["error"]:
                q.put(None)
            self.listeners.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.listeners.remove(q)


class TestTone:
    """700 Hz with on/off keying like a CW identifier, no device needed."""
    overruns = 0

    def __init__(self):
        self.n = 0

    def read(self) -> bytes:
        time.sleep(PERIOD / RATE)
        a = array.array("h")
        for _ in range(PERIOD):
            on = (self.n // (RATE // 10)) % 3 != 2
            a.append(int(on * 8000 * math.sin(2 * math.pi * 700 * self.n / RATE)))
            self.n += 1
        return a.tobytes()


PAGE = """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><title>BORG RX-Monitor</title>
<style>body{font:15px system-ui,sans-serif;margin:1.5em;background:#111;color:#ddd}
button{font-size:1em;padding:.5em 1em}#meter{width:600px;height:22px;background:#333;position:relative}
#bar{height:100%;width:0;background:#4a4}#pk{position:absolute;top:0;width:2px;height:100%;background:#fff}
canvas{display:block;margin-top:1em;background:#000}td{padding:0 1em 0 0}.warn{color:#f66}</style></head>
<body><h1>BORG RX-Monitor</h1>
<p>Nur Empfang. Audio vom Funkgerät über den Aufnahmekanal der Soundkarte. Ziel: Spitzen um −6 dBFS, kein Clipping.</p>
<button id="go">Mithören starten</button> <label><input id="flt" type="checkbox" checked> Störfilter (Kerben im 1-kHz-Raster, Tiefpass 3,4 kHz)</label> <label>Lautstärke <input id="vol" type="range" min="0" max="2" step="0.05" value="1"></label>
<div id="meter" style="margin-top:1em"><div id="bar"></div><div id="pk"></div></div>
<table><tr><td>Spitze (1 s)</td><td id="p">–</td><td>RMS (1 s)</td><td id="r">–</td><td>Max. Spitze</td><td id="m">–</td>
<td>Clipping</td><td id="c">–</td><td>Overruns</td><td id="o">–</td></tr></table>
<canvas id="wf" width="600" height="300"></canvas><p>Wasserfall 0–3 kHz, neueste Zeile oben.</p>
<script>
const RATE=48000,NOTCH=1000;let ctx,gain,an,t0=0;
async function start(){ctx=new AudioContext({sampleRate:RATE});gain=ctx.createGain();an=ctx.createAnalyser();
an.fftSize=4096;
// Notches on the 1 kHz raster (USB full-speed frames: 1 ms) and a 3.4 kHz low-pass (FM voice band),
// in the browser so the host spends no CPU on it. Levels on the page stay unfiltered.
const raw=ctx.createGain(),flt=ctx.createGain();let prev=gain;const fl=[];
for(let f=NOTCH;f<RATE/2-1000;f+=NOTCH){const n=ctx.createBiquadFilter();n.type='notch';n.frequency.value=f;n.Q.value=30;prev.connect(n);prev=n;fl.push(n);}
const lp=ctx.createBiquadFilter();lp.type='lowpass';lp.frequency.value=3400;lp.Q.value=0.7;prev.connect(lp);lp.connect(flt);
gain.connect(raw);const out=ctx.createGain();out.connect(an);an.connect(ctx.destination);
const route=()=>{const on=document.getElementById('flt').checked;raw.disconnect();flt.disconnect();(on?flt:raw).connect(out);};
document.getElementById('flt').onchange=route;route();
document.getElementById('vol').oninput=e=>gain.gain.value=e.target.value;
const r=(await fetch('/pcm')).body.getReader();let rest=new Uint8Array(0);t0=ctx.currentTime+0.3;
draw();for(;;){const {value,done}=await r.read();if(done)break;
let b=new Uint8Array(rest.length+value.length);b.set(rest);b.set(value,rest.length);
const n=b.length>>1;rest=b.slice(n*2);const s=new Int16Array(b.buffer,0,n);
const ab=ctx.createBuffer(1,n,RATE),ch=ab.getChannelData(0);for(let i=0;i<n;i++)ch[i]=s[i]/32768;
const src=ctx.createBufferSource();src.buffer=ab;src.connect(gain);
if(t0<ctx.currentTime)t0=ctx.currentTime+0.1;if(t0>ctx.currentTime+1.0)t0=ctx.currentTime+0.3;
src.start(t0);t0+=ab.duration;}}
function draw(){const c=document.getElementById('wf'),g=c.getContext('2d'),d=new Uint8Array(an.frequencyBinCount);
an.getByteFrequencyData(d);g.drawImage(c,0,0,c.width,c.height-1,0,1,c.width,c.height-1);
const bins=Math.floor(3000/(RATE/an.fftSize));for(let x=0;x<c.width;x++){const v=d[Math.floor(x*bins/c.width)];
g.fillStyle=`rgb(${v},${Math.max(0,v-80)*1.5},${255-v})`;g.fillRect(x,0,1,1);}requestAnimationFrame(draw);}
document.getElementById('go').onclick=e=>{e.target.disabled=true;start();};
setInterval(async()=>{const s=await (await fetch('/status')).json();const f=v=>v===null?'–':v.toFixed(1)+' dBFS';
p.textContent=f(s.peak_dbfs);r.textContent=f(s.rms_dbfs);m.textContent=f(s.max_peak_dbfs);
c.textContent=s.clipped;c.className=s.clipped?'warn':'';o.textContent=s.overruns;
const w=x=>Math.max(0,Math.min(100,(x+60)/60*100));bar.style.width=w(s.rms_dbfs??-120)+'%';
pk.style.left=w(s.peak_dbfs??-120)+'%';if(s.error){document.body.style.background='#400';p.textContent='Aufnahme gestoppt: '+s.error;}bar.style.background=s.peak_dbfs>-1?'#c33':s.peak_dbfs>-6?'#cc3':'#4a4';},500);
</script></body></html>"""


def handler(hub):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        timeout = 10            # a stalled client cannot hold a handler thread forever

        def _headers(self, code, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            for k, v in (("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff"),
                         ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store")):
                self.send_header(k, v)
            self.end_headers()

        def _send(self, body, ctype, code=200):
            self._headers(code, ctype)
            self.wfile.write(body)

        def do_GET(self):
            if not _host_header_ok(self.headers.get("Host"), self.server.server_address[1]):
                return self._send(b"misdirected request\n", "text/plain", 421)   # DNS rebinding
            if self.path == "/":
                return self._send(PAGE.encode(), "text/html; charset=utf-8")
            if self.path == "/status":
                return self._send(json.dumps(hub.status).encode(), "application/json")
            if self.path != "/pcm":
                return self.send_error(404)
            self._headers(200, "application/octet-stream")
            q = hub.subscribe()
            try:
                while (pcm := q.get()) is not None:
                    self.wfile.write(pcm)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                hub.unsubscribe(q)
    return H


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--device", help="ALSA capture device, e.g. /dev/snd/pcmC1D0c")
    src.add_argument("--test-tone", action="store_true", help="test signal, no device")
    ap.add_argument("--port", type=int, default=8073)
    ap.add_argument("--log", help="append one JSON line of levels per second")
    a = ap.parse_args(argv)
    source = TestTone() if a.test_tone else Capture(a.device, RATE, 1, PERIOD)
    hub = Hub(source, a.log)
    capture = threading.Thread(target=hub.run, daemon=True)
    capture.start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), handler(hub))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"RX monitor on http://127.0.0.1:{a.port}/ ({a.device or 'test tone'})", flush=True)
    capture.join()                       # returns only when the capture failed
    time.sleep(2)                        # let browsers read the error status once
    srv.shutdown()
    return 1


if __name__ == "__main__":
    sys.exit(main())
