"""
tuning_model.py – a channel change as a broadcast receiver does it: the
tuner leaves one station and settles on the next, and what is seen and
heard follows from the receiver's own maths, a few numbers a frame.

    m = TuneIn("pal", sec=1.2, fade=0.5)          # one change, its own
    m.at(t)   # t: seconds since the key → {"old_vol", "hiss", "new_vol",
              #   "snow", "picture", "roll", "tear", "chroma", "bright",
              #   "smear", "bars", ...}

The chain (a set of the 1970s-80s, intercarrier sound):

  tuner     a second-order PLL: the frequency error after a step is
            Δf(t) = Δf0·e^(−ζωn·t)·cos(ωd·t + φ)  (a slight overshoot,
            then lock); leaving, the same loop carries it away.
  IF        the set's IF filter passes the picture carrier by how far
            off-tune it is (the Nyquist slope: a narrow passband).  The
            sound is intercarrier – the beat of the sound carrier (7-13 dB
            under the picture's, by standard and station) with the picture carrier – so it is there
            only with the picture carrier, and FM's limiter makes it as
            good as soon as it clears its threshold.
  snow      the receiver's thermal noise on the video: amplitude
            σ = 10^(−CNR/20) against the picture's; with no carrier the AGC
            turns the noise up to full screen.
  AGC       a first-order loop: as the carrier comes in the gain is still
            high, so the picture comes up too bright and settles.
  sync      horizontal: the line PLL locks above ~12 dB – below, tearing;
            vertical: the field oscillator free-runs off the station's
            rate (the picture rolls) and is pulled in above ~18 dB.
  colour    the burst PLL locks and the colour killer lets colour through
            once the burst stands clear of the noise (~25 dB): colour last.
  sound     FM's threshold: above ~10 dB the output SNR is
            3β²(β+1)·CNR (Taub & Schilling's form, with the click noise
            below threshold) – the hiss is gone while the picture is still
            snowy: the station's sound leads its picture, by itself.

Every change is its own: a TuneIn draws small variations (the tuner's
start, the loop's damping, the station's strength and loudness, the
fades, the field oscillator) – a few per cent, a fraction of a dB – from
its own random source.  Pass rng (random.Random(n)) to repeat one.
"""
from __future__ import annotations

import math
import random

# per standard: sound carrier above the picture's (MHz), field rate (Hz),
# FM deviation / top audio (β), the colour system's name
STANDARDS = {
    # sound_db: the sound carrier's power under the picture's – US stations
    # ran it at 10-22 % of the vision power (7-10 dB), PAL B/G at 10:1 or
    # 20:1 (10-13 dB); each station its own
    "ntsc": {"sound_mhz": 4.5, "field_hz": 60000 / 1001, "beta": 25 / 15, "colour": "NTSC", "sound_db": (6.5, 10.0)},
    "pal":  {"sound_mhz": 5.5, "field_hz": 50.0, "beta": 50 / 15, "colour": "PAL", "sound_db": (9.5, 13.0)},
    "":     {"sound_mhz": 4.5, "field_hz": 60.0, "beta": 25 / 15, "colour": "NTSC", "sound_db": (6.5, 10.0)},
}

# the receiver (typical figures; each change varies them a little)
PASS_MHZ = 0.2            # the IF passband: flat this far either side of tune
SKIRT_DB_PER_MHZ = 40.0   # beyond it the skirt falls off, linear in dB
CNR_STATION_DB = 42.0     # a good local station, tuned
H_LOCK_DB = 12.0          # line PLL locks above
V_LOCK_DB = 18.0          # field sync pulls in above
BURST_DB = 25.0           # colour killer releases above
FM_THRESHOLD_DB = 10.0    # (where Taub & Schilling's click term takes over)
AGC_TAU = 0.08            # s
AGC_RANGE = (0.8, 1.3)    # the gain it can give (of the right level)
V_PULL_TAU = 0.07         # s: the roll settling once pulled in
COLOUR_TAU = 0.10         # s: the colour coming on once released
FAR_MHZ = 3.0             # how far off the station the tuner is "between stations"
# how much snow is seen for a noise amplitude σ = 10^(−CNR/20): k·σ/(1 + k·σ),
# k set by the TASO picture grades (excellent ~43 dB, passable ~28,
# marginal ~23, unusable under ~12): faint at 40 dB, a picture half lost in
# the snow at ~10 dB, gone at ~−20
SNOW_K = 3.0
CLEAN_SNOW = 0.05         # a picture this clean: tuned in


def snow_of(cnr_db: float) -> float:
    """The share of the snow in what is seen, for a picture carrier at *cnr_db*."""
    ks = SNOW_K * 10 ** (-cnr_db / 20)
    return ks / (1.0 + ks)


def cnr_of_snow(snow: float) -> float:
    """The CNR (dB) at which *snow* of what is seen is snow."""
    return -20 * math.log10(snow / (SNOW_K * (1.0 - snow)))


def _db(x: float) -> float:
    return 20.0 * math.log10(max(x, 1e-9))


def fm_snr_db(cnr_db: float, beta: float) -> float:
    """FM output SNR (dB) for a carrier-to-noise ratio *cnr_db* and index β:
    3β²(β+1)·γ / (1 + 12β/√(2π)·γ·e^(−γ/(2(β+1)))) – the gain above
    threshold, the clicks below it."""
    g = 10.0 ** (cnr_db / 10.0)
    gain = 3 * beta * beta * (beta + 1)
    clicks = 12 * beta / math.sqrt(2 * math.pi) * g * math.exp(-g / (2 * (beta + 1)))
    return 10.0 * math.log10(max(gain * g / (1.0 + clicks), 1e-9))


class TuneIn:
    """One channel change, *sec* long (the look's time), with *fade* the
    time the tuner takes to leave a station and to settle on one."""

    def __init__(self, standard: str = "", sec: float = 1.2, fade: float = 0.5,
                 rng: random.Random | None = None):
        r = rng or random.Random()
        v = lambda x, rel: x * (1.0 + r.uniform(-rel, rel))      # a few per cent either way
        self.std = STANDARDS.get(standard, STANDARDS[""])
        self.sec = float(sec)
        # the fades: leaving and arriving, each its own length
        self.fade_out = v(fade, 0.08)
        self.fade_in = v(fade, 0.08)
        # the tuner: leaves the old station, comes in on the new one (from
        # below or above), with a slight overshoot; how fast is set so that
        # each sound crossfade takes its own fade (see _calibrate)
        self.zeta = r.uniform(0.72, 0.85)
        self.side = r.choice((-1, 1))
        self.far = v(FAR_MHZ, 0.1)
        # the station: its strength, its loudness; the hiss's
        self.cnr = CNR_STATION_DB + r.uniform(-1.5, 1.5)
        self.sound_db = r.uniform(*self.std["sound_db"])          # this station's sound carrier
        self.loud = 10 ** (r.uniform(-1.2, 0.0) / 20)            # (never past full: a player's volume stops there)
        self.hiss = 10 ** (r.uniform(-0.5, 0.5) / 20)
        # the field oscillator free-runs a little off the station's rate
        self.v_free = r.uniform(0.6, 1.4) * r.choice((-1, 1))     # Hz off
        self.v_phase0 = r.uniform(0.0, 1.0)
        self.h_thr = H_LOCK_DB + r.uniform(-1, 1)
        self.v_thr = V_LOCK_DB + r.uniform(-1.5, 1.5)
        self.burst_thr = BURST_DB + r.uniform(-1.5, 1.5)
        self._state = None
        self.tau_out = self._calibrate(self.fade_out, leaving=True)
        # the old station starts to go a moment after the key (the tuner's
        # reaction), whatever the departure's shape
        t97 = self.tau_out * math.log(self._off_for(self._cnr_for(0.97)) / (PASS_MHZ * 0.5))
        self.t_pre = t97 - r.uniform(0.02, 0.06)
        self.tau_in = self._calibrate(self.fade_in, leaving=False)
        # it arrives so the picture is clean (snow under 5 %) at the look's
        # end, give or take a little
        self.t_arrive = 0.0
        clean = self._clean_after()
        self.t_arrive = max(0.0, self.sec * v(1.0, 0.04) - clean)

    def hurry(self, fade_in: float) -> None:
        """The arrival held (its video late): the tuner has been searching
        all along, so it settles faster once the station is there – the rest
        of the approach over *fade_in* (call before it can be noticed)."""
        if fade_in < self.fade_in:
            self.fade_in = fade_in
            self.tau_in = self._calibrate(fade_in, leaving=False)

    # ── the tuner ───────────────────────────────────────────────────────
    def _approach(self, t: float, tau: float) -> float:
        """How far off the new station (MHz, signed), *t* s into its
        approach: the loop's error, e^(−t/τ) with its overshoot."""
        if t <= 0:
            return self.side * (PASS_MHZ + self.far)
        wd = math.sqrt(1.0 - self.zeta ** 2) / (self.zeta * tau)
        e = math.exp(-t / tau) * (math.cos(wd * t) + self.zeta / math.sqrt(1 - self.zeta ** 2) * math.sin(wd * t))
        return self.side * self.far * e

    def _leave(self, t: float, tau: float) -> float:
        """How far off the old station (MHz): leaving it the other way."""
        if t <= 0:
            return 0.0
        return -self.side * min(PASS_MHZ + self.far, PASS_MHZ * 0.5 * math.exp(t / tau))

    def detune(self, t: float) -> tuple[float, float]:
        """(off the old station, off the new one), MHz, at *t*."""
        if t < 0:
            return 0.0, self._approach(-1.0, self.tau_in)
        return self._leave(t + self.t_pre, self.tau_out), self._approach(t - self.t_arrive, self.tau_in)

    def _sound_of_cnr(self, cnr: float) -> float:
        """The station's share of the sound for a picture carrier at *cnr* dB."""
        s = 10 ** (fm_snr_db(cnr - self.sound_db, self.std["beta"]) / 20)
        return s / (1.0 + s)

    def _sound_of(self, off: float) -> float:
        return self._sound_of_cnr(self._cnr(off))

    @staticmethod
    def _solve(f, lo: float, hi: float, n: int = 40) -> float:
        """x in [lo, hi] where the increasing *f* crosses 0 (bisection)."""
        for _ in range(n):
            mid = 0.5 * (lo + hi)
            lo, hi = (mid, hi) if f(mid) < 0 else (lo, mid)
        return 0.5 * (lo + hi)

    def _cnr_for(self, share: float) -> float:
        """The picture carrier's CNR (dB) at which the sound is *share* of full."""
        return self._solve(lambda c: self._sound_of_cnr(c) - share, -40.0, self.cnr)

    def _off_for(self, cnr: float) -> float:
        """How far off-tune (MHz) the picture carrier has *cnr*."""
        return PASS_MHZ + max(0.0, (self.cnr - cnr) / SKIRT_DB_PER_MHZ)

    def _approach_reaches(self, off: float, tau: float) -> float:
        """When the approach first comes within *off* MHz (before its overshoot)."""
        return self._solve(lambda t: off - abs(self._approach(t, tau)), 0.0, 20.0 * tau)

    def _calibrate(self, fade: float, leaving: bool) -> float:
        """τ such that the station's sound goes 3 → 97 % (or back) in *fade*:
        the whole fade, as a listener hears it.  The motion depends on t/τ
        only, so the fade's length is τ times its length at τ = 1."""
        near, far = self._off_for(self._cnr_for(0.97)), self._off_for(self._cnr_for(0.03))
        if leaving:                             # off = PASS/2 · e^(t/τ)
            span1 = math.log(far / near)
        else:
            span1 = self._approach_reaches(near, 1.0) - self._approach_reaches(far, 1.0)
        return fade / max(span1, 1e-6)

    def first_after(self) -> float:
        """Seconds from the approach's start to the first of the new station
        anyone could notice: its sound at 3 %, or its picture through the snow
        at 3 % (CNR −30 dB) – before that it is not there to see or hear."""
        off = max(self._off_for(self._cnr_for(0.03)), self._off_for(cnr_of_snow(0.97)))
        return self._approach_reaches(off, self.tau_in)

    def _clean_after(self) -> float:
        """Seconds from the approach's start to a clean picture (snow < 5 %)."""
        return self._approach_reaches(self._off_for(min(self.cnr - 0.5, cnr_of_snow(CLEAN_SNOW))), self.tau_in)

    # ── what the set does with it ───────────────────────────────────────
    def _cnr(self, off: float) -> float:
        """CNR (dB) of a station *off* MHz off-tune, through the IF."""
        return self.cnr - SKIRT_DB_PER_MHZ * max(0.0, abs(off) - PASS_MHZ)

    def at(self, t: float) -> dict:
        old_off, new_off = self.detune(t)
        cv_old, cv_new = self._cnr(old_off), self._cnr(new_off)
        cs_old, cs_new = cv_old - self.sound_db, cv_new - self.sound_db
        # the picture: the stronger station's, the snow its noise (amplitude)
        new_on = cv_new >= cv_old
        cv = cv_new if new_on else cv_old
        snow = snow_of(cv)                      # noise share of what is seen
        picture = 1.0 - snow
        # sound: FM, each station's through the threshold
        beta = self.std["beta"]

        def heard(cs):
            s = 10 ** (fm_snr_db(cs, beta) / 20)
            return s / (1.0 + s)                # the station's share (amplitude)
        a_old, a_new = heard(cs_old), heard(cs_new)
        old_vol = a_old * (1.0 - a_new)
        new_vol = a_new * self.loud
        hiss = max(0.0, 1.0 - max(a_old, a_new)) * self.hiss
        # the loops, stepped (each at() moves them on from the last t)
        st = self._state
        if st is None or t < st["t"]:            # at the key: locked on the old station, in colour
            st = {"t": t, "gain": 1.0, "roll": 0.0, "colour": 1.0}
        dt = max(0.0, t - st["t"])
        st["t"] = t
        # AGC: holds the level of what comes in (picture and noise together),
        # within its range; lagging, it brings a station up a little bright
        level = math.sqrt(picture ** 2 + snow ** 2)
        target = min(AGC_RANGE[1], max(AGC_RANGE[0], 1.0 / max(level, 1e-3)))
        st["gain"] += (target - st["gain"]) * (1 - math.exp(-dt / AGC_TAU))
        bright = st["gain"] * level
        tear = max(0.0, min(1.0, (self.h_thr + 6.0 - cv) / 6.0))
        if cv > self.v_thr:                                   # pulled in: the roll settles to 0
            r0 = st["roll"] - round(st["roll"])
            st["roll"] = r0 * math.exp(-dt / V_PULL_TAU)
        else:                                                 # free-running
            st["roll"] = (st["roll"] + self.v_free * dt) % 1.0
        roll = st["roll"] - round(st["roll"])                 # −0.5…0.5 of the picture
        want = 1.0 if cv > self.burst_thr else 0.0
        st["colour"] += (want - st["colour"]) * (1 - math.exp(-dt / COLOUR_TAU))
        self._state = st
        off = new_off if new_on else old_off
        return {"old_vol": old_vol, "hiss": hiss, "new_vol": new_vol,
                "snow": snow, "picture": picture, "new_picture": new_on,
                "cnr": cv, "roll": roll, "tear": tear, "chroma": st["colour"], "bright": bright,
                # off-tune: one side smears, the other draws the sound beat in
                "smear": max(0.0, min(1.0, off / 1.0)) * picture,
                "bars": max(0.0, min(1.0, -off / 1.0)) * picture}

    def timeline(self, step: float = 0.005, after: float = 0.6) -> list[tuple[float, dict]]:
        self._state = None
        n = int((self.sec + after) / step) + 1
        return [(i * step, self.at(i * step)) for i in range(n)]

    def summary(self) -> dict:
        """When the new station is heard and seen (50 %), clean, in colour."""
        tl = self.timeline()
        first = lambda f: next((t for t, s in tl if f(s)), None)
        heard = first(lambda s: s["new_vol"] > 0.97 * self.loud)           # its sound clear
        seen = first(lambda s: s["new_picture"] and s["snow"] < CLEAN_SNOW)  # its picture clear
        return {"heard": heard, "seen": seen,
                "lead": (seen - heard) if heard is not None and seen is not None else None,
                "clean": first(lambda s: s["new_picture"] and s["snow"] < CLEAN_SNOW and abs(s["roll"]) < 0.01),
                "colour": first(lambda s: s["new_picture"] and s["chroma"] > 0.9),
                "old_gone": first(lambda s: s["old_vol"] < 0.05),
                "fade_out": self.fade_out, "fade_in": self.fade_in, "loud_db": _db(self.loud)}
