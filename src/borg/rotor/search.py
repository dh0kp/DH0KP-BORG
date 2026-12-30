# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Azimuth search on a measured signal (#14, stage A, docs/ROTOR.md).

Pieces:
  * `locator_heading()`: target direction (great-circle azimuth and distance)
    between two Maidenhead locators. It reuses borg.contest.locator and
    borg.logbook.geometry.
  * `AntennaPattern` and `SimSignal`: simulated antenna pattern and signal
    source with deterministic noise (seed), optional fading and outliers.
  * `RotorSearch`: state machine above the RotorController. It moves only
    through `RotorController.set_mech_target()` / `stop()`, so every motion is
    still decided by MotorGuard.

Search (docs/ROTOR.md, "Search"): start at the locator direction, coarse grid
in a window, settle + measurement window (N samples, median or mean) at every
position, fine grid around the coarse maximum, parabolic interpolation, final
positioning. The protocol (`RotorSearch.protocol`) records every measurement.

Safety rules:
  * `start()` needs a release by the LOCAL source (`release(LOCAL, now)`), given
    before and used once. A network source cannot release. The search never
    enables the guard; the guard needs its own local enable.
  * An operator stop (`stop()`, or `RotorController.stop()`) or a manual target
    on the controller aborts the search at once. A manual target is left to
    the controller; the search does not issue anything after it.
  * Any controller fault, any guard state other than ENABLED/MOVING, a lost
    position or signal reading, motion during a measurement, a refused target,
    the time limit or the move limit aborts the search and stops the controller.
  * No restart by itself: an ended search stays ended until a new local release.

Every number in SearchConfig, AntennaPattern and SimSignal is a PLACEHOLDER.
A simulated search is no acceptance of a real antenna, rotor or receiver.
"""
from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from borg.contest.locator import distance_km, validate_locator
from borg.guard import LOCAL, MotorState
from borg.logbook.geometry import azimuth_deg
from borg.rotor.controller import CtrlState, RotorController


# -- target direction -----------------------------------------------------------
def locator_heading(own: str, other: str) -> tuple[float, float]:
    """(azimuth 0..360, distance km) from the centre of `own` to the centre of
    `other`. Raises LocatorError for a bad locator, ValueError for one centre."""
    a, b = validate_locator(own), validate_locator(other)
    d = distance_km(a, b)
    if d == 0:
        raise ValueError("same locator centre: no direction")
    return azimuth_deg(a, b), d


def wrap180(x: float) -> float:
    """Angle difference in (-180, 180]."""
    y = math.fmod(x, 360.0)
    if y <= -180.0:
        y += 360.0
    elif y > 180.0:
        y -= 360.0
    return y


# -- simulated antenna and signal -------------------------------------------------
@dataclass(frozen=True)
class AntennaPattern:
    """Relative gain in dB over the angle off boresight (placeholder Yagi).

    Main lobe -12*(theta/hpbw)^2 dB (-3 dB at hpbw/2), side lobes at
    -sidelobe_db with nulls every hpbw, back lobes at -front_back_db for
    |theta| > 90, floor at -floor_db."""
    hpbw_deg: float = 30.0
    sidelobe_db: float = 18.0
    front_back_db: float = 25.0
    floor_db: float = 40.0

    def __post_init__(self):
        for f in ("hpbw_deg", "sidelobe_db", "front_back_db", "floor_db"):
            v = getattr(self, f)
            if not (math.isfinite(v) and v > 0):
                raise ValueError(f"{f} must be > 0")

    def gain_db(self, off_deg: float) -> float:
        th = abs(wrap180(off_deg))
        h = self.hpbw_deg
        main = -12.0 * (th / h) ** 2
        if th <= 90.0:
            level, ripple = -self.sidelobe_db, abs(math.sin(math.pi * th / h))
        else:
            level, ripple = -self.front_back_db, abs(math.cos(math.pi * (180.0 - th) / h))
        lobe = level + 20.0 * math.log10(max(ripple, 1e-3))
        return max(main, lobe, -self.floor_db)


@dataclass
class SimSignal:
    """A source at compass azimuth `source_az_deg`, seen through `pattern`.

    rssi = 10*log10(10^(S/10) + 10^(N/10)) + gauss(0, noise_db) + fading
           (+ outlier), S = source_dbm + gain, N = noise_floor_dbm.
    snr = rssi - noise_floor_dbm. One random generator with a fixed seed: the
    same sequence of calls gives the same values."""
    source_az_deg: float
    source_dbm: float = -95.0
    noise_floor_dbm: float = -120.0
    pattern: AntennaPattern = field(default_factory=AntennaPattern)
    noise_db: float = 1.0
    fade_db: float = 0.0           # slow fading amplitude (sine)
    fade_period_s: float = 20.0
    outlier_prob: float = 0.0      # probability of an impulse per sample
    outlier_db: float = 15.0
    seed: int = 1

    def __post_init__(self):
        self._rng = random.Random(self.seed)

    def rssi_dbm(self, antenna_az_deg: float, t: float) -> float:
        s = self.source_dbm + self.pattern.gain_db(antenna_az_deg - self.source_az_deg)
        p = 10.0 * math.log10(10.0 ** (s / 10.0) + 10.0 ** (self.noise_floor_dbm / 10.0))
        p += self._rng.gauss(0.0, self.noise_db) if self.noise_db else 0.0
        if self.fade_db:
            p += self.fade_db * math.sin(2.0 * math.pi * t / self.fade_period_s)
        if self.outlier_prob and self._rng.random() < self.outlier_prob:
            p += self.outlier_db if self._rng.random() < 0.5 else -self.outlier_db
        return p

    def snr_db(self, antenna_az_deg: float, t: float) -> float:
        return self.rssi_dbm(antenna_az_deg, t) - self.noise_floor_dbm

    def measure_fn(self, sim, metric: str = "snr") -> Callable[[float], Optional[float]]:
        """measure(now) for RotorSearch: reads the TRUE antenna azimuth of the model."""
        f = {"snr": self.snr_db, "rssi": self.rssi_dbm}[metric]
        return lambda now: f(sim.az % 360.0, now)


# -- search ---------------------------------------------------------------------------
class SearchState(str, Enum):
    IDLE = "idle"                # not started
    MOVING = "moving"            # controller drives to the next position
    SETTLING = "settling"        # at the position, waiting before measuring
    MEASURING = "measuring"      # collecting samples
    FOUND = "found"              # ended at the best azimuth
    NOT_FOUND = "not-found"      # no clear maximum in the window; back at the start azimuth
    ABORTED = "aborted"          # ended by a stop, override, fault or limit; rotor stopped


TERMINAL = (SearchState.FOUND, SearchState.NOT_FOUND, SearchState.ABORTED)


class Phase(str, Enum):
    COARSE = "coarse"
    FINE = "fine"
    FINAL = "final"
    RETURN = "return"


@dataclass(frozen=True)
class SearchConfig:
    window_deg: float = 60.0         # half width around the start azimuth
    coarse_step_deg: float = 15.0
    fine_step_deg: float = 5.0
    settle_s: float = 1.0            # after the controller reports at-target
    samples: int = 9                 # per measurement window
    sample_interval_s: float = 0.2
    statistic: str = "median"        # "median" or "mean"
    min_level: Optional[float] = 12.0   # best value must reach this (SNR dB by default); None: off
    min_prominence_db: float = 6.0   # best minus median of the coarse grid
    verify_final: bool = True        # measure once more at the final azimuth
    max_moves: int = 40
    max_duration_s: float = 240.0
    release_timeout_s: float = 30.0  # a local release not used within this expires

    def __post_init__(self):
        for f in ("window_deg", "coarse_step_deg", "fine_step_deg", "sample_interval_s",
                  "max_duration_s", "release_timeout_s"):
            v = getattr(self, f)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not (math.isfinite(v) and v > 0):
                raise ValueError(f"{f} must be > 0")
        if self.settle_s < 0 or self.min_prominence_db < 0:
            raise ValueError("settle_s and min_prominence_db must be >= 0")
        if self.window_deg > 180:
            raise ValueError("window_deg above 180 is not supported")
        if self.fine_step_deg >= self.coarse_step_deg:
            raise ValueError("fine_step_deg must be < coarse_step_deg")
        if not (isinstance(self.samples, int) and self.samples >= 1):
            raise ValueError("samples must be an int >= 1")
        if not (isinstance(self.max_moves, int) and self.max_moves >= 1):
            raise ValueError("max_moves must be an int >= 1")
        if self.statistic not in ("median", "mean"):
            raise ValueError("statistic must be median or mean")


@dataclass(frozen=True)
class Measurement:
    phase: str
    target_mech: float     # commanded mechanical azimuth
    position: float        # sensor reading at the start of the window
    t_start: float
    t_end: float
    samples: tuple
    value: float           # median or mean of the samples


class Abort(str, Enum):
    OPERATOR_STOP = "operator-stop"
    MANUAL_OVERRIDE = "manual-override"        # controller got another target or a stop
    CONTROLLER_FAULT = "controller-fault"
    GUARD = "guard-not-enabled"                # guard STOPPED or LOCKOUT
    NO_POSITION = "no-position"
    NO_SIGNAL = "no-signal-reading"
    MOTION_DURING_MEASUREMENT = "motion-during-measurement"
    TARGET_REJECTED = "target-rejected"
    MOVE_LIMIT = "move-limit"
    TIME_LIMIT = "time-limit"


@dataclass
class RotorSearch:
    controller: RotorController
    measure: Callable[[float], Optional[float]]
    start_az_deg: float                      # compass start, e.g. from locator_heading()
    config: SearchConfig = field(default_factory=SearchConfig)
    events: list = field(default_factory=list)

    def __post_init__(self):
        if isinstance(self.start_az_deg, bool) or not isinstance(self.start_az_deg, (int, float)) \
                or not (math.isfinite(self.start_az_deg) and 0 <= self.start_az_deg <= 360):
            raise ValueError("start_az_deg must be a compass azimuth 0..360")
        self.state = SearchState.IDLE
        self.reason = ""
        self.protocol: list[Measurement] = []
        self.moves = 0
        self.released_at: Optional[float] = None
        self.started_at: Optional[float] = None
        self.ended_at: Optional[float] = None
        self.best_mech: Optional[float] = None
        self.best_value: Optional[float] = None
        self.window: Optional[tuple] = None
        self.center_mech: Optional[float] = None
        self._plan: list = []
        self._phase: Optional[Phase] = None
        self._cmd: Optional[float] = None
        self._since = None
        self._samples: list = []
        self._next_sample = None
        self._pos = None
        self._t_meas = None

    # -- bookkeeping ---------------------------------------------------------------
    def _log(self, now, event: str) -> None:
        self.events.append((now, event))

    @property
    def done(self) -> bool:
        return self.state in TERMINAL

    @property
    def best_compass(self) -> Optional[float]:
        return None if self.best_mech is None else self.best_mech % 360.0

    @property
    def guard(self):
        return self.controller.guard

    # -- operator interface ----------------------------------------------------------
    def release(self, source: str, now: float) -> bool:
        """Local release for ONE start. Only the LOCAL source counts."""
        if source != LOCAL:
            self._log(now, f"deny-release:{source}")
            return False
        if self.state not in (SearchState.IDLE, *TERMINAL):
            self._log(now, "deny-release:running")
            return False
        self.released_at = now
        self._log(now, "release:local")
        return True

    def start(self, now: float) -> bool:
        """Start the search. Needs a fresh local release; nothing moves otherwise."""
        c, g = self.controller, self.guard
        rel, self.released_at = self.released_at, None   # used (or dropped) by this call
        why = None
        if self.state not in (SearchState.IDLE, *TERMINAL):
            why = "running"
        elif rel is None:
            why = "no-local-release"
        elif not 0 <= now - rel <= self.config.release_timeout_s:
            why = "release-expired"
        elif g.state is not MotorState.ENABLED:
            why = f"guard-{g.state.value}"
        elif c.state not in (CtrlState.IDLE, CtrlState.AT_TARGET):
            why = f"controller-{c.state.value}"
        if why is None:
            pos = c.read_azimuth(now)
            if pos is None:
                why = "no-position"
        if why is None:
            center, window = self._window(pos)
            if center is None:
                why = "start-azimuth-unreachable"
        if why is not None:
            self._log(now, f"deny-start:{why}")
            return False
        self.state, self.reason = SearchState.IDLE, ""
        self.protocol, self.moves = [], 0
        self.best_mech = self.best_value = None
        self.started_at, self.ended_at = now, None
        self.center_mech, self.window = center, window
        self._phase = Phase.COARSE
        self._plan = self._coarse_plan(center, window)
        self._log(now, f"start:az:{self.start_az_deg:g}:mech:{center:g}:window:"
                       f"{window[0]:g}..{window[1]:g}:pos:{pos:g}")
        self._next_position(now)
        return not self.done          # False if the first move was already refused

    def stop(self, now: float, reason: str = "operator") -> None:
        """Operator stop: the rotor stops and the search ends (ABORTED)."""
        if not self.done and self.state is not SearchState.IDLE:
            self._abort(now, Abort.OPERATOR_STOP, reason)
        else:
            self.controller.stop(now)

    # -- planning ------------------------------------------------------------------------
    def _window(self, pos: float):
        """Mechanical centre for the start azimuth and the clipped window. Of the
        candidates az + k*360 inside the range, the one with the widest window,
        then the nearest to the position."""
        cc, w = self.controller.config, self.config.window_deg
        best = None
        for k in range(-2, 3):
            m = self.start_az_deg + 360.0 * k
            if not cc.min_az_deg <= m <= cc.max_az_deg:
                continue
            lo, hi = max(cc.min_az_deg, m - w), min(cc.max_az_deg, m + w)
            key = (-(hi - lo), abs(m - pos), m)
            if best is None or key < best[0]:
                best = (key, m, (lo, hi))
        return (None, None) if best is None else (best[1], best[2])

    def _coarse_plan(self, center: float, window: tuple) -> list:
        """Centre first, then CCW to the lower edge, then CW from centre+step."""
        s, (lo, hi) = self.config.coarse_step_deg, window
        down = [center - k * s for k in range(0, int((center - lo) / s + 1e-9) + 1)]
        up = [center + k * s for k in range(1, int((hi - center) / s + 1e-9) + 1)]
        return down + up

    def _fine_plan(self, best: float, pos: float) -> list:
        f, s = self.config.fine_step_deg, self.config.coarse_step_deg
        lo, hi = self.window
        n = int((s - 1e-9) / f)
        pts = [best + k * f for k in range(-n, n + 1) if k]
        pts = [p for p in pts if lo <= p <= hi]
        if pts and abs(pts[-1] - pos) < abs(pts[0] - pos):
            pts.reverse()                  # sweep from the nearer end
        return pts

    # -- moving -------------------------------------------------------------------------
    def _goto(self, mech: float, now: float) -> None:
        c = self.controller
        pos = c.read_azimuth(now)
        if pos is None:
            return self._abort(now, Abort.NO_POSITION, "before move")
        if abs(mech - pos) > c.config.deadband_deg:
            if self.moves >= self.config.max_moves:
                return self._abort(now, Abort.MOVE_LIMIT, f"{self.moves} moves")
            self.moves += 1
        r = c.set_mech_target(mech, now)
        if not r.ok:
            return self._abort(now, Abort.TARGET_REJECTED, r.reason)
        self._cmd = r.mech_target
        self._set(now, SearchState.MOVING, f"{self._phase.value}:goto:{mech:g}")

    def _next_position(self, now: float) -> None:
        if self._plan:
            return self._goto(self._plan.pop(0), now)
        if self._phase is Phase.COARSE:
            return self._after_coarse(now)
        if self._phase is Phase.FINE:
            return self._after_fine(now)
        if self._phase is Phase.FINAL:
            return self._end(now, SearchState.FOUND, f"best {self.best_compass:.1f}")

    def _after_coarse(self, now: float) -> None:
        pts = [(m.position, m.value) for m in self.protocol if m.phase == Phase.COARSE.value]
        best = max(pts, key=lambda p: p[1])
        floor = statistics.median(v for _, v in pts)
        cfg = self.config
        if cfg.min_level is not None and best[1] < cfg.min_level:
            return self._not_found(now, f"below-min-level:{best[1]:.1f}<{cfg.min_level:g}")
        if best[1] - floor < cfg.min_prominence_db:
            return self._not_found(now, f"no-peak:{best[1] - floor:.1f}dB")
        self._phase = Phase.FINE
        best_target = min((m for m in self.protocol if m.phase == Phase.COARSE.value),
                          key=lambda m: (-m.value, m.target_mech)).target_mech
        pos = self.controller.read_azimuth(now)
        self._plan = self._fine_plan(best_target, best_target if pos is None else pos)
        self._log(now, f"coarse-best:{best_target:g}:{best[1]:.2f}")
        self._next_position(now)

    def _after_fine(self, now: float) -> None:
        pts = sorted((m.position, m.value) for m in self.protocol
                     if m.phase in (Phase.COARSE.value, Phase.FINE.value))
        i = max(range(len(pts)), key=lambda k: pts[k][1])
        x, v = pts[i]
        lo, hi = self.window
        edge = self.config.fine_step_deg / 2.0
        if x - lo <= edge or hi - x <= edge:
            return self._not_found(now, f"peak-at-window-edge:{x:g}")
        near = [p for p in pts if abs(p[0] - x) <= self.config.coarse_step_deg + 1e-9]
        x = _parabola_vertex(near, x)
        self.best_mech, self.best_value = min(max(x, lo), hi), v
        self._log(now, f"fine-best:{self.best_mech:.2f}:{v:.2f}")
        self._phase = Phase.FINAL
        if self.config.verify_final:
            self._plan = [self.best_mech]
            return self._next_position(now)
        self._goto(self.best_mech, now)

    def _not_found(self, now: float, why: str) -> None:
        self.reason = why
        self._log(now, f"not-found:{why}")
        self._phase = Phase.RETURN
        self._plan = []
        self._goto(self.center_mech, now)

    # -- ending ---------------------------------------------------------------------------
    def _set(self, now, state: SearchState, why: str) -> None:
        if state is not self.state:
            self._log(now, f"{self.state.value}->{state.value}:{why}")
        self.state = state

    def _end(self, now, state: SearchState, why: str) -> None:
        if not self.reason:
            self.reason = why
        self.ended_at = now
        self._plan = []
        self._set(now, state, why)

    def _abort(self, now, why: Abort, detail: str = "") -> None:
        if why is not Abort.MANUAL_OVERRIDE:
            self.controller.stop(now)    # stops the motor; a controller fault stays latched
        self.reason = f"{why.value}:{detail}" if detail else why.value
        self._end(now, SearchState.ABORTED, self.reason)

    # -- periodic ---------------------------------------------------------------------------
    def update(self, now: float) -> None:
        """Call once per period, before the controller's update."""
        if self.state is SearchState.IDLE or self.done:
            return
        c, g = self.controller, self.guard
        if c.state is CtrlState.FAULT:
            return self._abort(now, Abort.CONTROLLER_FAULT, f"{c.fault.value}:{c.fault_reason}")
        if g.state not in (MotorState.ENABLED, MotorState.MOVING):
            return self._abort(now, Abort.GUARD, g.state.value)
        if c.target is None or c.state is CtrlState.IDLE:
            return self._abort(now, Abort.OPERATOR_STOP, "controller stopped")
        if c.target != self._cmd:
            return self._abort(now, Abort.MANUAL_OVERRIDE, f"target {c.target:g}")
        if now - self.started_at >= self.config.max_duration_s:
            return self._abort(now, Abort.TIME_LIMIT, f"{now - self.started_at:g} s")
        if self.state is SearchState.MOVING:
            if c.state is CtrlState.AT_TARGET:
                if self._phase is Phase.RETURN:
                    return self._end(now, SearchState.NOT_FOUND, self.reason)
                if self._phase is Phase.FINAL and not self.config.verify_final:
                    return self._end(now, SearchState.FOUND, f"best {self.best_compass:.1f}")
                self._since = now
                self._set(now, SearchState.SETTLING, "at-target")
            return
        if g.drive is not None:
            return self._abort(now, Abort.MOTION_DURING_MEASUREMENT, g.drive.value)
        if self.state is SearchState.SETTLING:
            if now - self._since + 1e-9 < self.config.settle_s:
                return
            self._pos = c.read_azimuth(now)
            if self._pos is None:
                return self._abort(now, Abort.NO_POSITION, "at measurement")
            self._samples, self._next_sample, self._t_meas = [], now, now
            self._set(now, SearchState.MEASURING, f"pos:{self._pos:g}")
        if self.state is SearchState.MEASURING and now + 1e-9 >= self._next_sample:
            v = self.measure(now)
            if v is None or not math.isfinite(v):
                return self._abort(now, Abort.NO_SIGNAL, repr(v))
            self._samples.append(float(v))
            self._next_sample += self.config.sample_interval_s
            if len(self._samples) >= self.config.samples:
                self._record(now)
                self._next_position(now)

    def _record(self, now: float) -> None:
        s = tuple(self._samples)
        val = statistics.median(s) if self.config.statistic == "median" else statistics.fmean(s)
        m = Measurement(self._phase.value, self._cmd, self._pos, self._t_meas, now, s, val)
        self.protocol.append(m)
        self._log(now, f"measure:{m.phase}:{m.position:g}:{val:.2f}")


def _parabola_vertex(pts, fallback: float) -> float:
    """x of the vertex of the least-squares parabola y = a x^2 + b x + c through
    `pts` [(x, y)], clamped to the span of the points; `fallback` with fewer
    than three points or when the fit has no maximum (a >= 0)."""
    if len(pts) < 3:
        return fallback
    x0 = fallback                       # centre the abscissa for a well-conditioned fit
    xs = [p[0] - x0 for p in pts]
    ys = [p[1] for p in pts]
    s = [sum(x ** k for x in xs) for k in range(5)]
    t = [sum(y * x ** k for x, y in zip(xs, ys)) for k in range(3)]
    m = [[s[4], s[3], s[2], t[2]], [s[3], s[2], s[1], t[1]], [s[2], s[1], s[0], t[0]]]
    for col in range(3):                # Gauss-Jordan with partial pivoting
        piv = max(range(col, 3), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return fallback
        m[col], m[piv] = m[piv], m[col]
        for r in range(3):
            if r != col:
                f = m[r][col] / m[col][col]
                m[r] = [a - f * b for a, b in zip(m[r], m[col])]
    a, b = m[0][3] / m[0][0], m[1][3] / m[1][1]
    if a >= 0:
        return fallback
    return min(max(x0 - b / (2 * a), min(p[0] for p in pts)), max(p[0] for p in pts))


def run(loop, search: RotorSearch, max_s: float) -> bool:
    """Step a SimLoop with the search until the search ends (True) or max_s passes."""
    for _ in range(int(round(max_s / loop.dt))):
        if search.done:
            return True
        search.update(loop.t)
        loop.step()
    return search.done
