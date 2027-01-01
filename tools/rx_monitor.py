#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Listen live to the radio's receive audio in a browser (#23); optional operator-keyed TX (#30).

    python3 tools/rx_monitor.py --device /dev/snd/pcmC1D0c [--port 8073] [--log levels.jsonl]
    python3 tools/rx_monitor.py --test-tone             # no device: a 700 Hz test signal
    ... --squelch                                       # also run the RX chain (#9): squelch, segments
    ... --reconnect                                     # reopen the card after it was pulled (RX only)
    ... --squelch --cw --rx-policy FILE                 # also decode CW per segment (#20), candidates only;
                                                        # FILE must open the live_processing gate
    ... --tx-serial /dev/ttyUSB0 --tx-device /dev/snd/pcmC1D0p   # adds the TX buttons
    python3 tools/rx_monitor.py --node borg-xxxxxx [--tx-node]    # audio (and TX) over Wi-Fi (ADR-0019)

With --node the receive audio comes from the node over Wi-Fi (signed R datagrams,
key from --key-file); --tx-node then sends PTT and TX audio over the same signed link.
Without --tx-serial and --tx-device (or --tx-node) it is receive only. With them the page gets
a 1750 Hz button and a talk button, each transmitting only while it is held
(operator decision #30: every press is a GO). Safety layers: borg.radio_tx.

Binds to 127.0.0.1 only. Open http://127.0.0.1:8073/ on the host, or tunnel it
(ssh -L 8073:127.0.0.1:8073 HOST). The page plays the audio, shows level
(peak and RMS in dBFS, clipping) and a waterfall. Nothing is ever played to
the sound card unless TX is enabled: the capture module refuses playback devices.
"""
import argparse
import errno
import os
import signal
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
from borg.audio import cards  # noqa: E402
from borg.audio.rxchain import RxChain  # noqa: E402
from borg.audio.reconnect import Reconnecting  # noqa: E402
from borg.ear.cw import CwDecoder, text_of  # noqa: E402
from borg.ear.events import cw_event  # noqa: E402
from borg.ear.segclass import RATES as SEGCLASS_RATES, SegmentClassifier  # noqa: E402
from borg.ear.policy import Policy, load as load_policy  # noqa: E402
from borg import radio_tx  # noqa: E402
from borg import radio_clone  # noqa: E402
from borg.audio.alsa_playback import Playback  # noqa: E402
from borg.node import link as nodelink  # noqa: E402
from borg.node import txpath, usbframe  # noqa: E402
from borg import release_gates  # noqa: E402  (stage E: --tailnet-tx only with remote/hf-tx open)
from borg.core.http import _host_header_ok  # noqa: E402  (same DNS-rebinding rule as the core API)

RATE, PERIOD = 48000, 1024
CW_KEEP = 5                    # decoded segments shown; in memory only, never logged
RESYNC_S = 2.0          # well above the squelch hang time (0.5 s)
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

    def __init__(self, source, log_path=None, chain=None, cw=False, policy=None):
        self.source, self.log_path, self.chain = source, log_path, chain
        # Live CW needs the live_processing gate (#20); without a policy it is closed.
        self.policy = policy if policy is not None else Policy.deny_all()
        # CW (#20): one decoder per squelch segment, fed from a fanout consumer. The
        # decoded text is a candidate, kept in memory for /status only and never written
        # to the level log. Each segment is also classed (borg.ear.segclass) from the same
        # frames; text is shown only from segments classed tonal_keyed. Of the others only
        # the class and the number of characters the decoder gave are kept, no text.
        self.cw = bool(cw and chain is not None)
        self.cw_results = []
        self.cw_suppressed = []        # [{segment, class, reason, chars}], no text
        self.cw_last_class = None      # class of the last segment, with or without characters
        self._cw_dec, self._cw_tag, self._cw_events, self._cw_gap = None, None, [], 0
        self._cw_cls = None
        self._cw_t0 = 0.0
        self.cw_error = None
        if self.cw:
            chain.fanout.add("cw", maxlen=2000)
        self.listeners: list[queue.Queue] = []
        self.lock = threading.Lock()
        self.status = {"peak_dbfs": None, "rms_dbfs": None, "clipped": 0, "overruns": 0,
                       "seconds": 0, "max_peak_dbfs": -120.0, "error": None}
        # The RX chain (#9) runs in its own thread behind a bounded queue: the capture
        # loop never waits for it. If the chain falls behind, frames are dropped and counted.
        self.chain_q = queue.Queue(maxsize=100) if chain is not None else None
        self.chain_drops = 0
        self.chain_error = None
        self._chain_thread = None
        self._t_next = None
        self._reconnects_seen = 0
        self._wall_offset = time.time() - time.monotonic()
        if chain is not None:
            self.status["squelch"] = self._squelch_status()

    def snapshot(self) -> dict:
        """The status for /status, with the source's live health (also during an outage)."""
        st = dict(self.status)
        if self.cw:          # added here, not to self.status: the level log never gets the text
            st["cw"] = {"note": "candidates, not confirmed; text only from segments classed "
                                "tonal_keyed (synthetic thresholds)",
                        "decoded": list(self.cw_results), "suppressed": list(self.cw_suppressed),
                        "last_class": self.cw_last_class, "error": self.cw_error}
        health = getattr(self.source, "health", None)
        if health is not None:
            st["source"] = health()
            if st["source"].get("state") != "open":   # no stale levels during an outage
                st.update(peak_dbfs=None, rms_dbfs=None)
        return st

    def _cw_step(self, segment_ended):
        """Run CW on what the chain gave. A CW error stops CW only: squelch and segments
        go on in this thread, and the error shows on /status."""
        if not self.cw or self.cw_error is not None:
            return
        why = self.policy.why_not("live_processing", time.time())
        if why is not None:                         # closed or ended: CW stops, the rest goes on
            self._cw_stop(why)
            return
        try:
            self._cw_drain(segment_ended)
        except Exception as e:
            self._cw_stop(f"{type(e).__name__}: {e}")

    def _cw_stop(self, why):
        """Stop CW for good: drop its state and its fanout consumer, so no audio frames
        collect in memory for a decoder that no longer runs."""
        self.cw_error = why
        self._cw_dec, self._cw_events, self._cw_tag, self._cw_cls = None, [], None, None
        self.chain.fanout.remove("cw")
        print(f"rx_monitor: CW stopped: {why}", file=sys.stderr, flush=True)

    def _cw_drain(self, segment_ended):
        rate = self.chain.out_rate
        while (it := self.chain.fanout.get("cw")) is not None:
            if it.tag != self._cw_tag:              # a new segment: a new decoder
                self._cw_finish()
                self._cw_tag, self._cw_t0 = it.tag, it.t     # decoder times: from the segment start
                self._cw_dec = CwDecoder(rate) if rate in (8000, 16000) else None
                self._cw_cls = SegmentClassifier(rate) if rate in SEGCLASS_RATES else None
            self._cw_gap += it.gap_before          # frames lost to this consumer
            if self._cw_dec is not None:
                self._cw_events += self._cw_dec.feed(it.t - self._cw_t0, it.frame)
            if self._cw_cls is not None:
                self._cw_cls.feed(it.frame)
        if segment_ended:
            self._cw_finish()

    def _cw_finish(self):
        if self._cw_dec is None:
            return
        ev = self._cw_events + self._cw_dec.flush()
        chars = [e for e in ev if e["kind"] == "char"]
        dropped = self._cw_tag in self.chain.dropped_ids
        # The class of the whole segment decides whether its text is shown at all.
        cls = self._cw_cls.result() if self._cw_cls is not None else None
        kind = cls.kind if cls is not None else "unknown"
        if not dropped:
            self.cw_last_class = {"segment": self._cw_tag, "class": kind,
                                  "reason": cls.reason if cls else "no classifier for this rate",
                                  "features": dict(cls.features) if cls else {}}
        # A burst the chain dropped as too short is no segment: no candidate from it.
        if chars and not dropped and kind != "tonal_keyed":
            # Characters from voice, noise, a carrier or an unsure segment: dropped, only
            # counted. Neither text nor decode event is kept.
            self.cw_suppressed = (self.cw_suppressed + [{
                "segment": self._cw_tag, "class": kind, "reason": self.cw_last_class["reason"],
                "chars": len(chars)}])[-CW_KEEP:]
        elif chars and not dropped:
            # RX decode event v1 (#180, ADR-0018): a candidate, radio values unknown here
            event = cw_event(ev, utc_start=self._cw_t0, source="rx_monitor",
                             segment_id=self._cw_tag if isinstance(self._cw_tag, int) else None,
                             pitch_hz=self._cw_dec.pitch_hz, frames_lost=self._cw_gap)
            self.cw_results = (self.cw_results + [{
                "segment": self._cw_tag, "start": round(self._cw_t0 + chars[0]["t"], 2),
                "text": text_of(ev)[:200],
                "unknown": sum(not c["known"] for c in chars), "wpm": chars[-1]["wpm"],
                "pitch_hz": self._cw_dec.pitch_hz,
                "carriers": sum(e["kind"] == "carrier" for e in ev),
                "frames_lost": self._cw_gap,
                # the first character may miss elements (it began right after a crash)
                "first_char_uncertain": bool(chars[0].get("uncertain_start")),
                "class": kind, "event": event}])[-CW_KEEP:]
        self._cw_dec, self._cw_events, self._cw_tag, self._cw_gap = None, [], None, 0
        self._cw_cls = None

    def _squelch_status(self):
        h = self.chain.health()        # read from another thread: values may be a frame apart
        last = self.chain.segments[-1] if self.chain.segments else None
        return {"open": h["squelch_open"] and self.chain_error is None, "segments": h["segments"],
                "dropped_short": h["dropped_short"], "level_dbfs": h["level_dbfs"],
                "chain_drops": self.chain_drops, "error": self.chain_error,
                "last": None if last is None else {"start": round(last.start, 2),
                                                   "duration_s": round(last.duration, 2),
                                                   "peak_dbfs": last.peak_dbfs}}

    def _chain_worker(self):
        try:
            while True:
                item = self.chain_q.get()
                if item is None:
                    self.chain.flush()
                    self._cw_step(True)
                    return
                ended = self.chain.push(*item)
                self._cw_step(bool(ended))
        except Exception as e:          # report it; the capture and the listeners go on
            self.chain_error = f"{type(e).__name__}: {e}"
            print(f"rx_monitor: RX chain stopped: {self.chain_error}", file=sys.stderr, flush=True)

    def run(self):
        """Capture until the source fails; then the status says so and listeners end."""
        if self.chain is not None:
            self._chain_thread = threading.Thread(target=self._chain_worker, daemon=True)
            self._chain_thread.start()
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
                if self.chain is not None:
                    try:
                        self.chain_q.put(None, timeout=1)
                        self._chain_thread.join(5)
                    except queue.Full:
                        pass
                    self.status["squelch"] = self._squelch_status()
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
            if self.chain is not None:
                # Time of the frame's first sample: counted in samples, so frames that arrive
                # in a burst keep their spacing. Resynced to the wall clock only when the count
                # is more than RESYNC_S behind (a real dropout, so the segmenter sees the gap);
                # well above the squelch hang time, so clock drift or an NTP step does not split
                # a transmission. Time on a monotonic clock, offset to wall time once.
                dur = len(pcm) // 2 / RATE
                now = time.monotonic() + self._wall_offset - dur
                rc = getattr(self.source, "reconnects", 0)      # after a reopen: always resync
                t = now if self._t_next is None or now - self._t_next > RESYNC_S \
                    or rc != self._reconnects_seen else self._t_next
                self._reconnects_seen = rc
                self._t_next = t + dur
                if self.chain_error is None:   # a failed chain gets nothing, listeners still do
                    try:
                        self.chain_q.put_nowait((t, pcm))
                    except queue.Full:
                        self.chain_drops += 1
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
                if self.chain is not None:
                    self.status["squelch"] = self._squelch_status()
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


MAGIC_OPTIONS = "".join(f'<option value="{n}">nur {n}</option>' for n, _ in radio_clone.MAGICS)   # #252
PAGE = """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><title>BORG RX-Monitor</title>
<style>body{font:15px system-ui,sans-serif;margin:1.5em;background:#111;color:#ddd}
button{font-size:1em;padding:.5em 1em}#meter{width:600px;height:22px;background:#333;position:relative}
#bar{height:100%;width:0;background:#4a4}#pk{position:absolute;top:0;width:2px;height:100%;background:#fff}
canvas{display:block;margin-top:1em;background:#000}td{padding:0 1em 0 0}.warn{color:#f66}</style></head>
<body><h1>BORG RX-Monitor</h1>
<p>Nur Empfang. Audio vom Funkgerät über den Aufnahmekanal der Soundkarte. Ziel: Spitzen um −6 dBFS, kein Clipping.</p>
<button id="go">Mithören starten</button> <label><input id="flt" type="checkbox" checked> Störfilter (Kerben 1–4 kHz, Tiefpass 3,4 kHz)</label> <label>Lautstärke <input id="vol" type="range" min="0" max="2" step="0.05" value="1"></label>
<div id="meter" style="margin-top:1em"><div id="bar"></div><div id="pk"></div></div>
<table><tr><td>Spitze (1 s)</td><td id="p">–</td><td>RMS (1 s)</td><td id="r">–</td><td>Max. Spitze</td><td id="m">–</td>
<td>Clipping</td><td id="c">–</td><td>Overruns</td><td id="o">–</td></tr></table>
<p id="cw" hidden>CW-Kandidaten <small>(unbestätigt; Text nur aus Durchgängen der Klasse „getasteter Ton“, Schwellen synthetisch)</small>: <span id="cwt">–</span><br><small>Letzter Durchgang: <span id="cwc">–</span> · verworfen: <span id="cws">–</span></small></p>
<p id="sq" hidden>Squelch: <b id="sqs">–</b> · Durchgänge <span id="sqn">0</span> · Letzter: <span id="sql">–</span> <small>(Energie-Squelch, Schwellen nicht gemessen)</small></p>
<div id="tx" hidden style="margin-top:1em;padding:.6em;border:1px solid #844">
<b>Senden</b> (nur mit dir am Gerät; jeder Druck ist dein GO, #30). <button id="mic">Mikrofon freigeben</button>
<label>TX-Pegel <input id="lvl" type="range" min="-60" max="-6" step="1" value="-40"> <span id="lv">−40</span> dBFS</label><br>
<label><input id="txf" type="checkbox" checked> TX-Bandpass (300 Hz–3 kHz)</label>
<label><input id="txk" type="checkbox" checked> TX-Kammfilter (Kerben 1, 2, 3, 4 kHz)</label>
<label><input id="mute" type="checkbox"> Mikro stumm (Prüfung: nur Träger, kein Ton)</label><br>
<button id="t1750" style="margin-top:.5em;touch-action:none">1750 Hz (halten)</button>
<button id="ptt" disabled style="margin-top:.5em;padding:1em 2em;user-select:none;touch-action:none">Sprechen (gedrückt halten)</button>
<span id="txs">–</span>
<div style="margin-top:.6em;border-top:1px solid #844;padding-top:.4em"><b>Funkgerät-Daten (K1)</b>
<button id="cid" hidden>Kennung lesen (Klon-Handshake)</button> <select id="cmg" hidden title="Magic für Kennung lesen (#252)"><option value="">alle Magics</option>__MAGIC_OPTIONS__</select> <button id="cimg" hidden>Speicher sichern (nur lesen, ~30 s)</button><br><select id="cup" hidden title="gesichertes Abbild (#6)"></select> <button id="cupb" hidden>Unverändert zurückschreiben (nur bytegleich, Dummy-Load!)</button> <span id="cupr"></span><br><small>schreibt auf BLAU, PTT dabei gesperrt; Dummy-Load nach der Regel in #6</small>
<pre id="nlog" style="max-height:14em;overflow:auto;background:#111;padding:.4em;font-size:.85em">–</pre></div></div>
<canvas id="wf" width="600" height="300"></canvas><p>Wasserfall 0–3 kHz, neueste Zeile oben.</p>
<script>
const RATE=48000,NOTCH=1000;let ctx,gain,an,t0=0;
async function start(){ctx=new AudioContext({sampleRate:RATE});gain=ctx.createGain();an=ctx.createAnalyser();
an.fftSize=4096;
// Notches on the 1 kHz raster up to 4 kHz (assumed: USB full-speed frames, 1 ms) and a 3.4 kHz low-pass,
// in the browser so the host spends no CPU on it. Levels on the page stay unfiltered.
const raw=ctx.createGain(),flt=ctx.createGain();let prev=gain;const fl=[];
for(let f=NOTCH;f<=4000;f+=NOTCH){const n=ctx.createBiquadFilter();n.type='notch';n.frequency.value=f;n.Q.value=30;prev.connect(n);prev=n;fl.push(n);}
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
// TX: the talk button transmits only while held; every event that ends the hold stops it.
let mic=null,press=0,held=false,buf=[],bufn=0,vseq=0;const H={'X-BORG-TX':'1'};
const post=(u,b)=>fetch(u,{method:'POST',headers:H,body:b}).catch(()=>{});
lvl.oninput=()=>{lv.textContent=lvl.value.replace('-','−');if(mic)mic.g.gain.value=Math.pow(10,lvl.value/20);};
document.getElementById('mic').onclick=async e=>{const ac=ctx||new AudioContext({sampleRate:RATE});ctx=ctx||ac;
const st=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false}});
const s=ac.createMediaStreamSource(st),g=ac.createGain(),sp=ac.createScriptProcessor(2048,1,1);g.gain.value=Math.pow(10,lvl.value/20);
// TX chain: mic -> (band-pass) -> (comb) -> level -> sender, each switchable on its own (#23). The band-pass
// keeps rumble and hiss off the air, the comb the 1 kHz raster in the browser audio. A tone that arises after
// the browser (node, sound card, ground, RF) is not reached by either.
const hp=ac.createBiquadFilter();hp.type='highpass';hp.frequency.value=300;
const lp2=ac.createBiquadFilter();lp2.type='lowpass';lp2.frequency.value=3000;hp.connect(lp2);
const kf=[];for(let f=1000;f<=4000;f+=1000){const n=ac.createBiquadFilter();n.type='notch';n.frequency.value=f;n.Q.value=30;if(kf.length)kf[kf.length-1].connect(n);kf.push(n);}
const k0=kf[0],k1=kf[kf.length-1];
const txroute=()=>{s.disconnect();lp2.disconnect();k1.disconnect();let o=s;
if(txf.checked){o.connect(hp);o=lp2;}if(txk.checked){o.connect(k0);o=k1;}o.connect(g);};
txf.onchange=txroute;txk.onchange=txroute;txroute();
g.connect(sp);sp.connect(ac.destination);mic={g,sp};e.target.disabled=true;ptt.disabled=false;
sp.onaudioprocess=ev=>{ev.outputBuffer.getChannelData(0).fill(0);if(!held)return;const x=ev.inputBuffer.getChannelData(0);
const a=new Int16Array(x.length);if(!mute.checked)for(let i=0;i<x.length;i++)a[i]=Math.max(-1,Math.min(1,x[i]))*32767;
post('/tx/voice?press='+press+'&seq='+(vseq++),a.buffer);};};
const down=e=>{e.preventDefault();if(held||tH||ptt.disabled)return;held=true;press=Date.now();vseq=0;if(gain)gain.gain.value=0;ptt.style.background='#c33';};
const up=()=>{if(!held)return;held=false;ptt.style.background='';post('/tx/stop?press='+press);if(gain)gain.gain.value=vol.value;};
ptt.addEventListener('pointerdown',down);['pointerup','pointercancel','pointerleave'].forEach(t=>ptt.addEventListener(t,up));
window.addEventListener('blur',up);document.addEventListener('visibilitychange',()=>{if(document.hidden)up();});
ptt.oncontextmenu=e=>e.preventDefault();
// 1750 Hz while held (operator 2026-12-29, #23): the tone goes out as voice audio of its own press,
// paced by the clock so it has no gaps; release, blur or a hidden tab stop it like the talk button.
let tH=false,tT=null,tPh=0,tSent=0,tT0=0;
const tdown=e=>{e.preventDefault();if(tH||held)return;tH=true;press=Date.now();vseq=0;tPh=0;tSent=0;tT0=performance.now();
t1750.style.background='#c33';const amp=Math.pow(10,lvl.value/20),step=2*Math.PI*1750/RATE;
const tick=()=>{if(!tH)return;const n=Math.min(Math.floor((performance.now()-tT0)/1000*RATE)+960-tSent,9600);if(n<=0)return;
const a=new Int16Array(n);for(let i=0;i<n;i++){a[i]=Math.sin(tPh)*amp*32767;tPh+=step;}tPh%=2*Math.PI;tSent+=n;
post('/tx/voice?press='+press+'&seq='+(vseq++),a.buffer);};tick();tT=setInterval(tick,20);};
const tup=()=>{if(!tH)return;tH=false;clearInterval(tT);t1750.style.background='';post('/tx/stop?press='+press);};
t1750.addEventListener('pointerdown',tdown);['pointerup','pointercancel','pointerleave'].forEach(t=>t1750.addEventListener(t,tup));
window.addEventListener('blur',tup);document.addEventListener('visibilitychange',()=>{if(document.hidden)tup();});
t1750.oncontextmenu=e=>e.preventDefault();
cid.onclick=async()=>{cid.disabled=true;try{await post('/radio/ident?press='+Date.now()+(cmg.value?'&magic='+encodeURIComponent(cmg.value):''));}finally{cid.disabled=false;}};
cimg.onclick=async()=>{cimg.disabled=true;try{await post('/radio/image?press='+Date.now());}finally{cimg.disabled=false;cupLoad();}};
// #6 unchanged upload: the server writes only if the radio already holds this image byte for byte,
// then reads it back once (verify_ok). Operator release 2026-12-31: one bench test, dummy load.
let cupL=false;
const cupLoad=async()=>{cupL=true;let l;try{l=await (await fetch('/radio/images')).json();}catch(e){return;}const v=cup.value;cup.textContent='';
for(const x of l){const o=document.createElement('option');o.value=x.file;o.textContent=x.file+' ('+x.size+' B)';cup.appendChild(o);}
if(l.some(x=>x.file===v))cup.value=v;cupb.disabled=!l.length;};
cupb.onclick=async()=>{const f=cup.value;if(!f)return;
if(!confirm('Abbild '+f+' unverändert zurückschreiben?\\nGeschrieben wird nur, wenn das Gerät genau dieses Abbild enthält. Dummy-Load angeschlossen?'))return;
cupb.disabled=true;cupr.className='';cupr.textContent='läuft (Lesen, Schreiben, Prüflesung, ~90 s) …';
try{const r=await post('/radio/upload?press='+Date.now()+'&file='+encodeURIComponent(f));const t=r?await r.text():'';let j=null;try{j=JSON.parse(t);}catch(e){}
if(!j){cupr.textContent='Abgelehnt: '+(r?r.status+' '+t:'keine Antwort');cupr.className='warn';}
else{cupr.textContent=(j.ok?'OK':'NICHT OK')+' · Blöcke geschrieben: '+(j.written_blocks??'–')+' · Prüflesung: '+(j.verify_ok===true?'bytegleich':j.verify_ok===false?'WEICHT AB':'–')+(j.error?' · '+j.error:'');cupr.className=j.ok?'':'warn';}}
finally{cupb.disabled=false;cupLoad();}};
setInterval(async()=>{let l;try{l=await (await fetch('/node/log')).json();}catch(e){return;}
nlog.textContent=l.length?l.map(x=>new Date(x[0]*1000).toLocaleTimeString()+'  '+x[1]).join('\\n'):'– (noch keine Zeilen vom Knoten außer Herzschlag)';},1000);
setInterval(async()=>{let s;try{s=await (await fetch('/tx/status')).json();}catch(e){return;}if(!s.enabled)return;tx.hidden=false;
txs.textContent=(s.mode?('SENDET ('+s.mode+', '+s.seconds+' s)'):'Empfang')+(s.ptt_confirmed?' · ESP: PTT an':' · ESP: PTT aus')+
(s.locked?' · Ende braucht neuen Tastendruck':'')+(s.audio?' · Audio (diese bzw. letzte Aussendung): umsortiert '+s.audio.reordered+', verloren '+s.audio.lost+', zu spät '+s.audio.late+', doppelt '+s.audio.duplicates+', Puffer leer '+s.audio.underruns:'')+(s.path?' · Weg: '+(s.path==='usb'?'USB':'WLAN'):'')+(s.link_alive===false?' · S3 nicht erreichbar (Senden und K1 gesperrt)':'')+(s.last_end?' · Ende: '+s.last_end:'');
txs.className=s.mode?'warn':'';cid.hidden=cimg.hidden=cmg.hidden=cup.hidden=cupb.hidden=!s.clone;if(s.clone&&!cupL)cupLoad();},300);
setInterval(async()=>{const s=await (await fetch('/status')).json();const f=v=>v===null?'–':v.toFixed(1)+' dBFS';
p.textContent=f(s.peak_dbfs);r.textContent=f(s.rms_dbfs);m.textContent=f(s.max_peak_dbfs);
c.textContent=s.clipped;c.className=s.clipped?'warn':'';o.textContent=s.overruns;
const w=x=>Math.max(0,Math.min(100,(x+60)/60*100));bar.style.width=w(s.rms_dbfs??-120)+'%';
pk.style.left=w(s.peak_dbfs??-120)+'%';if(s.cw){cw.hidden=false;cwt.textContent=s.cw.decoded.length?s.cw.decoded.slice().reverse().map(d=>(d.first_char_uncertain?'?':'')+d.text+' ('+d.wpm+' WPM, '+d.pitch_hz+' Hz'+(d.unknown?', '+d.unknown+' unbekannt':'')+')').join(' · '):'–';cwc.textContent=s.cw.last_class?s.cw.last_class.class:'–';cws.textContent=s.cw.suppressed.length?s.cw.suppressed.slice().reverse().map(d=>'#'+d.segment+' '+d.class+' ('+d.chars+' Zeichen)').join(' · '):'–';}if(s.squelch){sq.hidden=false;sqs.textContent=s.squelch.open?'offen':'zu';sqs.className=s.squelch.open?'warn':'';sqn.textContent=s.squelch.segments;sql.textContent=s.squelch.last?(s.squelch.last.duration_s.toFixed(1)+' s, '+s.squelch.last.peak_dbfs.toFixed(1)+' dBFS'):'–';}if(s.source&&s.source.state==='reconnecting'){p.textContent='Aufnahme unterbrochen, neuer Versuch ('+s.source.seconds_down+' s): '+s.source.last_error;p.className='warn';}else p.className='';if(s.error){document.body.style.background='#400';p.textContent='Aufnahme gestoppt: '+s.error;}bar.style.background=s.peak_dbfs>-1?'#c33':s.peak_dbfs>-6?'#cc3':'#4a4';},500);
</script></body></html>"""


MAX_TX_BODY = 64 * 1024
_clone_lock = threading.Lock()
IMAGE_DIR = pathlib.Path.home() / ".local/share/borg/radio-images"   # private, never in the repo (#207)
IMAGE_NAME = radio_clone.IMAGE_NAME   # what radio_clone.save_image writes
IMAGE_LIST_MAX = 10
VERIFY_PAUSE_S = 3.0   # between the upload session and the verify download; an assumption, not measured
# passed to radio_clone at call time, so a test can set 0; the defaults are radio_clone's own (#302)
CLONE_SETTLE_S = radio_clone.SETTLE_S
CLONE_RETRY_S = radio_clone.RETRY_S


def _image_list() -> list:
    """The newest IMAGE_LIST_MAX saved images in IMAGE_DIR as {file, sha8, size}: names only, never
    content; regular files only, no symlinks; the sha8 is the one in the name."""
    out = []
    try:
        with os.scandir(IMAGE_DIR) as it:
            for e in it:
                if IMAGE_NAME.fullmatch(e.name) and e.is_file(follow_symlinks=False):
                    out.append({"file": e.name, "sha8": e.name[17:25],
                                "size": e.stat(follow_symlinks=False).st_size})
    except OSError:
        return []
    return sorted(out, key=lambda x: x["file"], reverse=True)[:IMAGE_LIST_MAX]


def _read_image(name: str) -> bytes:
    """A saved image by name (#6 upload): strict name, no symlink anywhere in IMAGE_DIR/name,
    a regular file of exactly radio_clone.IMAGE_SIZE bytes whose sha256 starts with the name's sha8.
    Raises ValueError with the reason."""
    import hashlib
    import stat
    if not IMAGE_NAME.fullmatch(name):
        raise ValueError("bad image name")
    try:
        dfd = os.open(IMAGE_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        raise ValueError(f"image directory: {e.strerror}") from None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError as e:
        raise ValueError(f"image: {e.strerror}") from None
    finally:
        os.close(dfd)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("image is not a regular file")
        data = f.read(radio_clone.IMAGE_SIZE + 1)
    if len(data) != radio_clone.IMAGE_SIZE:
        raise ValueError(f"image has {len(data)} bytes, not {radio_clone.IMAGE_SIZE}")
    if hashlib.sha256(data).hexdigest()[:8] != name[17:25]:
        raise ValueError("image content does not match the sha8 in its name")
    return data


def _upload(link, image: bytes) -> dict:
    """#6: write `image` back unchanged (radio_clone.upload_unchanged), then verify with a fresh
    download() in a second clone session (after VERIFY_PAUSE_S). The verify image is saved like /radio/image. Caller holds
    _clone_lock. ok is true only if the upload succeeded and the verify sha256 equals the image's."""
    import hashlib
    log = lambda m: link.finder.note("HOST CLONE " + m)     # noqa: E731
    res = {"ok": False, "written_blocks": None, "sha256": hashlib.sha256(image).hexdigest(),
           "verify_sha256": None, "verify_ok": None, "verify_file": None, "error": None}
    try:
        up = radio_clone.upload_unchanged(link, image, log=log, settle=CLONE_SETTLE_S, retry_s=CLONE_RETRY_S)
    except (OSError, radio_clone.CloneError) as e:
        res["error"] = str(e)
        return res
    res["written_blocks"] = up["written_blocks"]
    time.sleep(VERIFY_PAUSE_S)
    try:
        v = radio_clone.download(link, log=log, settle=CLONE_SETTLE_S, retry_s=CLONE_RETRY_S)
    except (OSError, radio_clone.CloneError) as e:
        res["error"] = f"verify: {e}"
        return res
    res["verify_sha256"], res["verify_ok"] = v["sha256"], v["sha256"] == res["sha256"]
    res["ok"] = res["verify_ok"]
    if not res["verify_ok"]:
        res["error"] = "verify: the radio's memory differs from the image after the upload"
    try:
        res["verify_file"] = radio_clone.save_image(v, IMAGE_DIR).name
    except OSError as e:
        res["error"] = (res["error"] + "; " if res["error"] else "") + f"verify image not saved: {e}"
    return res


def _origin_ok(origin, port) -> bool:
    """POSTs only from this page: no Origin (same-origin fetch may omit it) or our own."""
    return origin is None or origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")


def _tailnet_ok(headers, tailnet) -> bool:
    """--tailnet NAME --tailnet-login LOGIN: `tailscale serve` proxies the operator's browser to
    this loopback port and sets Tailscale-User-Login (it drops one the client sent). Every request
    must then carry exactly that login, and a Host of the node name or loopback. Receive only."""
    name, login = tailnet
    host = headers.get("Host") or ""
    hname, _, hport = host.rpartition(":") if host.count(":") == 1 else (host, "", "")
    host_ok = (hname == name and (hport == "" or hport.isdigit())) or host in ("127.0.0.1", "localhost") \
        or (hname in ("127.0.0.1", "localhost") and hport.isdigit())
    return host_ok and headers.get("Tailscale-User-Login") == login


def handler(hub, tx=None, tailnet=None, tailnet_tx=False, link=None, clone=False):
    if tailnet is not None and tx is not None and not tailnet_tx:
        raise ValueError("--tailnet with TX needs --tailnet-tx (operator decision 2026-12-29, ADR-0014)")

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
            if tailnet is not None:
                if not _tailnet_ok(self.headers, tailnet):
                    return self._send(b"forbidden\n", "text/plain", 403)
            elif not _host_header_ok(self.headers.get("Host"), self.server.server_address[1]):
                return self._send(b"misdirected request\n", "text/plain", 421)   # DNS rebinding
            if self.path == "/":
                return self._send(PAGE.replace("__MAGIC_OPTIONS__", MAGIC_OPTIONS).encode(),
                                  "text/html; charset=utf-8")
            if self.path == "/status":
                return self._send(json.dumps(hub.snapshot()).encode(), "application/json")
            if self.path == "/node/log":
                lines = link.finder.log_lines() if link is not None else []
                return self._send(json.dumps(lines[::-1]).encode(), "application/json")
            if self.path == "/tx/status":
                st = {"enabled": False} if tx is None else {"enabled": True, **tx.status,
                                                            "clone": bool(clone and link is not None)}
                return self._send(json.dumps(st).encode(), "application/json")
            if self.path == "/radio/images":
                # names of saved images for the upload selector (#6); never their content
                if not clone or link is None:
                    return self._send(b"clone handshake not released (--k1-clone, #6)\n", "text/plain", 403)
                return self._send(json.dumps(_image_list()).encode(), "application/json")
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
        def do_POST(self):
            port = self.server.server_address[1]
            if tailnet is not None:
                # --tailnet-tx: only the operator's login, only from the page on the tailnet name
                # TX needs the Host of the tailnet name (not loopback) and the gate remote/hf-tx open
                # at this very request: closing or breaking the register stops keying at once.
                path0 = self.path.partition("?")[0]
                gate_ok = path0 == "/tx/stop" or release_gates.check("remote", "hf-tx").open
                if (tx is None or not tailnet_tx or not _tailnet_ok(self.headers, tailnet)
                        or self.headers.get("Host") != tailnet[0] or not gate_ok
                        or self.headers.get("X-BORG-TX") != "1"
                        or self.headers.get("Origin") != f"https://{tailnet[0]}"):
                    return self._send(b"forbidden\n", "text/plain", 403)
            elif not _host_header_ok(self.headers.get("Host"), port):
                return self._send(b"misdirected request\n", "text/plain", 421)
            # The custom header forces a CORS preflight that this server never answers,
            # so another web page in the operator's browser cannot key the radio.
            elif (tx is None or self.headers.get("X-BORG-TX") != "1"
                    or not _origin_ok(self.headers.get("Origin"), port)):
                return self._send(b"forbidden\n", "text/plain", 403)
            path, _, query = self.path.partition("?")
            args = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                press = int(args.get("press", "0"))
                seq = int(args["seq"]) if "seq" in args else None
            except ValueError:
                return self._send(b"bad request\n", "text/plain", 400)
            if not 0 <= n <= MAX_TX_BODY:
                return self._send(b"too large\n", "text/plain", 413)
            body = self.rfile.read(n)
            if path == "/tx/voice":
                ok = tx.voice(body, press, seq)
            elif path == "/tx/stop":
                tx.stop(press)
                ok = True
            elif path == "/radio/image":
                # whole memory, read only (#207), stored on this host only
                if not clone or link is None:
                    return self._send(b"clone handshake not released (--k1-clone, #6)\n", "text/plain", 403)
                if tx.status.get("mode") or not _clone_lock.acquire(blocking=False):
                    return self._send(b"busy\n", "text/plain", 409)
                try:
                    res = radio_clone.download(link, log=lambda m: link.finder.note("HOST CLONE " + m),
                                              settle=CLONE_SETTLE_S, retry_s=CLONE_RETRY_S)
                    path_ = radio_clone.save_image(res, IMAGE_DIR)
                    res = {k: v for k, v in res.items() if k not in ("image", "steps")} | {"ok": True, "file": path_.name}
                except (OSError, radio_clone.CloneError) as e:
                    res = {"ok": False, "error": str(e)}
                finally:
                    _clone_lock.release()
                link.finder.note("HOST CLONE Abbild " + json.dumps(res))
                return self._send(json.dumps(res).encode(), "application/json", 200 if res.get("ok") else 409)
            elif path == "/radio/upload":
                # write a saved image back unchanged (#6, operator release 2026-12-31, dummy load)
                if not clone or link is None:
                    return self._send(b"clone handshake not released (--k1-clone, #6)\n", "text/plain", 403)
                try:
                    image = _read_image(args.get("file", ""))
                except ValueError as e:
                    return self._send(f"{e}\n".encode(), "text/plain", 400)
                if tx.status.get("mode") or not _clone_lock.acquire(blocking=False):
                    return self._send(b"busy\n", "text/plain", 409)
                try:
                    res = {"file": args["file"]} | _upload(link, image)
                finally:
                    _clone_lock.release()
                link.finder.note("HOST CLONE Upload " + json.dumps(res, ensure_ascii=False))
                return self._send(json.dumps(res).encode(), "application/json", 200 if res["ok"] else 409)
            elif path == "/radio/ident":
                # clone handshake (#6): only from the node link, only while not transmitting
                if not clone or link is None:
                    return self._send(b"clone handshake not released (--k1-clone, #6)\n", "text/plain", 403)
                if tx.status.get("mode") or not _clone_lock.acquire(blocking=False):
                    return self._send(b"busy\n", "text/plain", 409)
                only = args.get("magic") or None
                if only is not None and only not in {n for n, _ in radio_clone.MAGICS}:
                    _clone_lock.release()
                    return self._send(b"unknown magic\n", "text/plain", 400)
                try:
                    res = radio_clone.ident(link, log=lambda m: link.finder.note("HOST CLONE " + m), only=only,
                                           settle=CLONE_SETTLE_S, retry_s=CLONE_RETRY_S)
                except OSError as e:
                    res = {"ok": False, "error": str(e)}
                finally:
                    _clone_lock.release()
                link.finder.note("HOST CLONE Ergebnis " + json.dumps(res, ensure_ascii=False))
                return self._send(json.dumps(res).encode(), "application/json", 200 if res.get("ok") else 409)
            elif path == "/tx/tone":
                try:
                    ok = tx.start_tone(float(args.get("level", "-20")))
                except ValueError:
                    return self._send(b"bad level\n", "text/plain", 400)
            else:
                return self.send_error(404)
            return self._send(json.dumps({"ok": ok}).encode(), "application/json", 200 if ok else 409)
    return H


def _card_missing(e: Exception) -> bool:
    return isinstance(e, cards.CardMissing)


def _usb_path(tty, finder):
    """The USB frame link if the console passes the check (ADR-0019 amendment 3), else None."""
    try:
        serial = radio_tx.SerialLink(tty, baud=921600)
    except OSError as e:
        print(f"rx_monitor: --tx-usb {tty}: {e}; TX stays on Wi-Fi", file=sys.stderr, flush=True)
        return None
    ok, why = txpath.check_console(serial, finder)
    if not ok:
        serial.close()
        print(f"rx_monitor: --tx-usb {tty}: {why}; TX stays on Wi-Fi", file=sys.stderr, flush=True)
        return None
    print(f"rx_monitor: TX over USB ({tty}): {why}", flush=True)
    return usbframe.UsbLink(serial)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--device", help="ALSA capture device, e.g. /dev/snd/pcmC1D0c")
    src.add_argument("--card-id", help="capture card by its stable ALSA id (/proc/asound/cards, e.g. Device) instead of the index")
    src.add_argument("--test-tone", action="store_true", help="test signal, no device")
    src.add_argument("--node", help="node id (borg-xxxxxx): receive audio over Wi-Fi (ADR-0019)")
    ap.add_argument("--pcm-device", type=int, default=0, help="PCM device number on --card-id (default 0)")
    ap.add_argument("--port", type=int, default=8073)
    ap.add_argument("--log", help="append one JSON line of levels per second")
    ap.add_argument("--reconnect", action="store_true",
                    help="reopen the capture after a failure (card pulled), with growing delay; "
                         "receive only, not with --tx-serial")
    ap.add_argument("--cw", action="store_true",
                    help="with --squelch: decode CW per segment (#20); shown on /status as unconfirmed "
                         "candidates, kept in memory only, never logged")
    ap.add_argument("--rx-policy", metavar="FILE",
                    help="operator RX policy (borg.rx-policy v1, read only); --cw needs its "
                         "live_processing gate open. Without it every gate is closed")
    ap.add_argument("--squelch", action="store_true",
                    help="also run the RX chain (#9): energy squelch and segments on /status; "
                         "placeholder thresholds, not measured")
    ap.add_argument("--tx-serial", help="ESP32 console UART with the PTT firmware, e.g. /dev/ttyUSB0")
    ap.add_argument("--tx-usb", metavar="TTY",
                    help="with --tx-node: the node's console (only with a lab allocation, JAR-JAR #15). If it passes "
                         "the check at 921600 baud and is the same node, PTT and TX audio go over USB, else over "
                         "Wi-Fi (ADR-0019 amendment 3). Opening it can reset the node.")
    ap.add_argument("--tx-baud", choices=("auto", "115200", "921600"), default="auto",
                    help="console rate of --tx-serial: auto tries 921600 (firmware 0.7.0 and later), then 115200")
    ap.add_argument("--tx-device", help="ALSA playback device to the radio's mic, e.g. /dev/snd/pcmC1D0p")
    ap.add_argument("--tx-node", action="store_true",
                    help="with --node: PTT and TX audio over the signed Wi-Fi link to the node")
    ap.add_argument("--key-file", default=str(pathlib.Path.home() / ".config/borg/node.key"),
                    help="node key, hex (--node)")
    ap.add_argument("--tailnet", metavar="NAME",
                    help="serve the page through `tailscale serve` on this MagicDNS name (receive only unless --tailnet-tx); "
                         "needs --tailnet-login. Without it the page answers loopback only")
    ap.add_argument("--k1-clone", action="store_true",
                    help="offer the clone handshake, the memory download and the unchanged upload on the page; only "
                         "after the operator's release in #6 (ADR-0019 amendment 1): it sends bytes on BLAU, "
                         "the PTT line")
    ap.add_argument("--tailnet-tx", action="store_true",
                    help="with --tailnet and --tx-node/--tx-serial: the operator may key from the page on the "
                         "tailnet (operator decision 2026-12-29); every press is the GO")
    ap.add_argument("--tailnet-login", metavar="LOGIN",
                    help="the operator's Tailscale login: every request must carry it (Tailscale-User-Login)")
    ap.add_argument("--node-wait", type=float, default=30.0,
                    help="seconds to wait for the node's telemetry at start (--node)")
    a = ap.parse_args(argv)
    if bool(a.tx_serial) != bool(a.tx_device):
        ap.error("TX needs both --tx-serial and --tx-device")
    if a.tx_node and not a.node:
        ap.error("--tx-node needs --node")
    if a.tx_usb and not a.tx_node:
        ap.error("--tx-usb needs --tx-node (Wi-Fi stays the fallback)")
    if a.tx_node and a.tx_serial:
        ap.error("--tx-node and --tx-serial/--tx-device exclude each other")
    if bool(a.tailnet) != bool(a.tailnet_login):
        ap.error("--tailnet and --tailnet-login go together")
    if a.tailnet and (a.tx_serial or a.tx_node) and not a.tailnet_tx:
        ap.error("--tailnet with TX needs --tailnet-tx (ADR-0014 amendment 2026-12-29)")
    if a.k1_clone and not a.tx_node:
        ap.error("--k1-clone needs --tx-node")
    if a.tailnet_tx and not (a.tailnet and (a.tx_serial or a.tx_node)):
        ap.error("--tailnet-tx needs --tailnet and --tx-node or --tx-serial")
    if a.tailnet_tx and not (g := release_gates.check("remote", "hf-tx")).open:
        ap.error(f"--tailnet-tx needs the release gate remote/hf-tx open (docs/RELEASE_GATES.md): {g.reason}")
    if a.cw and not a.squelch:
        ap.error("--cw needs --squelch (it decodes squelch segments)")
    policy = load_policy(a.rx_policy)
    if a.cw and (why := policy.why_not("live_processing", time.time())) is not None:
        ap.error(f"--cw needs --rx-policy with live_processing open (#20): {why}")
    if a.reconnect and a.tx_serial:
        ap.error("--reconnect is receive only with --tx-serial: there a capture failure stops TX and the monitor")
    # With --tx-node the node guards PTT itself (1 s watchdog, PTT_MAX_MS: 185 s from 0.6.8,
    # release on link loss, ADR-0019); waiting for its audio does not keep anything keyed (review of #205).
    if a.reconnect and a.test_tone:
        ap.error("--reconnect needs --device, --card-id or --node")
    if a.pcm_device != 0 and not a.card_id:
        ap.error("--pcm-device only works with --card-id")
    if a.card_id:
        try:
            a.device = cards.capture_path(a.card_id, a.pcm_device)
            print(f"rx_monitor: card {a.card_id} -> {a.device}", flush=True)
        except cards.CardError as e:
            # Only a missing card is worth waiting for; a bad id, device number or an
            # ambiguous id never fixes itself.
            if not (a.reconnect and _card_missing(e)):
                ap.error(str(e))
            print(f"rx_monitor: {e}; waiting for it (--reconnect)", file=sys.stderr, flush=True)
    link = None
    if a.node:
        try:
            key = bytes.fromhex(pathlib.Path(a.key_file).expanduser().read_text().strip())
            finder = nodelink.NodeFinder(key, a.node)
            link = nodelink.NodeLink(key, finder, want_audio=True)
        except (OSError, ValueError) as e:
            ap.error(f"--node: {e}")
        finder.start()
        cur = finder.wait(a.node_wait)
        if cur is None and not a.reconnect:
            link.close()
            finder.close()
            ap.error(f"no telemetry from {a.node} within {a.node_wait:g} s (key, network, port 47801?)")
        if cur is None:
            # --reconnect: the page runs without the node; the link opens the session when its
            # telemetry arrives. Until then TX and K1 refuse (no session), nothing keys.
            print(f"rx_monitor: no telemetry from {a.node} within {a.node_wait:g} s (key, network, "
                  "port 47801?); page runs, waiting for the node (--reconnect)", file=sys.stderr, flush=True)
        elif not link.wait_session(10.0):
            if not a.reconnect:
                link.close()
                finder.close()
                ap.error(f"{a.node} did not answer the session opening (signed BORG/1S) within 10 s")
            print(f"rx_monitor: {a.node} did not answer the session opening within 10 s; "
                  "page runs, retrying (--reconnect)", file=sys.stderr, flush=True)
        else:
            print(f"rx_monitor: node {a.node} at {cur[0]}, boot {cur[1]}, session open", flush=True)
    if a.test_tone:
        source = TestTone()
    elif link is not None and a.reconnect:
        # no sound card at the node yet, or Wi-Fi gone: wait for audio instead of exiting
        source = Reconnecting(lambda: nodelink.NodeAudioSource(link, owns_link=False),
                              log=lambda m: print(f"rx_monitor: {m}", file=sys.stderr, flush=True))
    elif link is not None:
        source = nodelink.NodeAudioSource(link)
    elif a.reconnect:
        def open_capture():
            # The card index can change when the card comes back: resolve the id again.
            try:
                dev = cards.capture_path(a.card_id, a.pcm_device) if a.card_id else a.device
            except cards.CardError as e:      # card not back yet: retried like a failed open
                if not _card_missing(e):
                    raise
                raise OSError(errno.ENODEV, str(e)) from e
            return Capture(dev, RATE, 1, PERIOD)
        source = Reconnecting(open_capture, log=lambda m: print(f"rx_monitor: {m}", file=sys.stderr, flush=True))
    else:
        source = Capture(a.device, RATE, 1, PERIOD)
    chain = RxChain(in_rate=RATE, channels=1, out_rate=16000) if a.squelch else None
    hub = Hub(source, a.log, chain, cw=a.cw, policy=policy)
    capture = threading.Thread(target=hub.run, daemon=True)
    capture.start()
    tx = None
    if a.tx_serial or a.tx_node:
        if a.tx_node:
            usb = None
            if a.tx_usb:
                usb = _usb_path(a.tx_usb, link.finder)
            plink = txpath.PathLink(link, usb)
            tx = radio_tx.Transmitter(plink, nodelink.sink_factory(plink))
        else:
            tx = radio_tx.Transmitter((radio_tx.SerialLink.auto(a.tx_serial) if a.tx_baud == "auto"
                                       else radio_tx.SerialLink(a.tx_serial, baud=int(a.tx_baud))),
                                      lambda: Playback(a.tx_device, radio_tx.RATE, 2))

        def _term(signum, frame):            # kill, systemd stop, Ctrl-C: release before exiting
            try:
                tx.link.send("PTT U")
            finally:
                os._exit(1)
        signal.signal(signal.SIGTERM, _term)
        signal.signal(signal.SIGHUP, _term)
        signal.signal(signal.SIGINT, _term)
    tailnet = (a.tailnet, a.tailnet_login) if a.tailnet else None
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), handler(hub, tx, tailnet, a.tailnet_tx, link if a.tx_node else None,
                                                             clone=a.k1_clone))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    what = "test tone" if a.test_tone else f"node {a.node}" if a.node else a.device or f"waiting for card {a.card_id}"
    print(f"RX monitor on http://127.0.0.1:{a.port}/ ({what})", flush=True)
    capture.join()                       # returns only when the capture failed
    if tx is not None:
        tx.abort("receive stopped")
    time.sleep(2)                        # let browsers read the error status once
    srv.shutdown()
    return 1


if __name__ == "__main__":
    sys.exit(main())
