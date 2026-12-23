/*
 * tuning.js – a channel change as a broadcast receiver does it: the
 * browser's twin of tuning_model.py (the maths and its reasoning are there),
 * line for line, so the web and the local player tune in alike.
 *
 *   const m = new PyTune.TuneIn('pal', 1.2, 0.5);   // one change, its own
 *   m.at(t)   // t: s since the key → { old_vol, hiss, new_vol, snow,
 *             //   picture, new_picture, cnr, roll, tear, chroma, bright, smear, bars }
 *
 * rnd: () → [0, 1) – the draws, in tuning_model.py's order (each uniform
 * and each choice one draw); utilities/test_tuning_twin.py feeds both the
 * same and compares.
 */
'use strict';
(function () {
  const STANDARDS = {
    ntsc: { sound_mhz: 4.5, field_hz: 60000 / 1001, beta: 25 / 15, colour: 'NTSC', sound_db: [6.5, 10.0] },
    pal: { sound_mhz: 5.5, field_hz: 50.0, beta: 50 / 15, colour: 'PAL', sound_db: [9.5, 13.0] },
    '': { sound_mhz: 4.5, field_hz: 60.0, beta: 25 / 15, colour: 'NTSC', sound_db: [6.5, 10.0] },
  };
  const PASS_MHZ = 0.2, SKIRT_DB_PER_MHZ = 40.0, CNR_STATION_DB = 42.0;
  const H_LOCK_DB = 12.0, V_LOCK_DB = 18.0, BURST_DB = 25.0;
  const AGC_TAU = 0.08, AGC_RANGE = [0.8, 1.3], V_PULL_TAU = 0.07, COLOUR_TAU = 0.10;
  const FAR_MHZ = 3.0, SNOW_K = 3.0, CLEAN_SNOW = 0.05;

  const snowOf = (cnr) => { const ks = SNOW_K * 10 ** (-cnr / 20); return ks / (1 + ks); };
  const cnrOfSnow = (snow) => -20 * Math.log10(snow / (SNOW_K * (1 - snow)));
  function fmSnrDb(cnr, beta) {
    const g = 10 ** (cnr / 10);
    const gain = 3 * beta * beta * (beta + 1);
    const clicks = 12 * beta / Math.sqrt(2 * Math.PI) * g * Math.exp(-g / (2 * (beta + 1)));
    return 10 * Math.log10(Math.max(gain * g / (1 + clicks), 1e-9));
  }
  // Python's round(): halves to even
  const pyRound = (x) => { const r = Math.round(x); return (Math.abs(x % 1) === 0.5 && r % 2) ? r - 1 : r; };
  const solve = (f, lo, hi, n = 40) => {
    for (let i = 0; i < n; i++) {
      const mid = 0.5 * (lo + hi);
      if (f(mid) < 0) lo = mid; else hi = mid;
    }
    return 0.5 * (lo + hi);
  };

  class TuneIn {
    constructor(standard = '', sec = 1.2, fade = 0.5, rnd = Math.random) {
      const uniform = (a, b) => a + (b - a) * rnd();
      const choice = (a, b) => (rnd() < 0.5 ? a : b);
      const v = (x, rel) => x * (1 + uniform(-rel, rel));
      this.std = STANDARDS[standard] || STANDARDS[''];
      this.sec = Number(sec);
      this.fade_out = v(fade, 0.08);
      this.fade_in = v(fade, 0.08);
      this.zeta = uniform(0.72, 0.85);
      this.side = choice(-1, 1);
      this.far = v(FAR_MHZ, 0.1);
      this.cnr = CNR_STATION_DB + uniform(-1.5, 1.5);
      this.sound_db = uniform(this.std.sound_db[0], this.std.sound_db[1]);
      this.loud = 10 ** (uniform(-1.2, 0.0) / 20);
      this.hiss = 10 ** (uniform(-0.5, 0.5) / 20);
      this.v_free = uniform(0.6, 1.4) * choice(-1, 1);
      this.v_phase0 = uniform(0.0, 1.0);
      this.h_thr = H_LOCK_DB + uniform(-1, 1);
      this.v_thr = V_LOCK_DB + uniform(-1.5, 1.5);
      this.burst_thr = BURST_DB + uniform(-1.5, 1.5);
      this._state = null;
      this.tau_out = this._calibrate(this.fade_out, true);
      const t97 = this.tau_out * Math.log(this._offFor(this._cnrFor(0.97)) / (PASS_MHZ * 0.5));
      this.t_pre = t97 - uniform(0.02, 0.06);
      this.tau_in = this._calibrate(this.fade_in, false);
      this.t_arrive = 0;
      const clean = this.cleanAfter();
      this.t_arrive = Math.max(0, this.sec * v(1.0, 0.04) - clean);
    }

    /** the arrival held (its video late): the rest of the approach over *fadeIn* – see tuning_model.py */
    hurry(fadeIn) {
      if (fadeIn < this.fade_in) { this.fade_in = fadeIn; this.tau_in = this._calibrate(fadeIn, false); }
    }

    _approach(t, tau) {
      if (t <= 0) return this.side * (PASS_MHZ + this.far);
      const z = this.zeta;
      const wd = Math.sqrt(1 - z * z) / (z * tau);
      const e = Math.exp(-t / tau) * (Math.cos(wd * t) + z / Math.sqrt(1 - z * z) * Math.sin(wd * t));
      return this.side * this.far * e;
    }
    _leave(t, tau) {
      if (t <= 0) return 0;
      return -this.side * Math.min(PASS_MHZ + this.far, PASS_MHZ * 0.5 * Math.exp(t / tau));
    }
    detune(t) {
      if (t < 0) return [0, this._approach(-1, this.tau_in)];
      return [this._leave(t + this.t_pre, this.tau_out), this._approach(t - this.t_arrive, this.tau_in)];
    }
    _soundOfCnr(cnr) { const s = 10 ** (fmSnrDb(cnr - this.sound_db, this.std.beta) / 20); return s / (1 + s); }
    _cnrFor(share) { return solve((c) => this._soundOfCnr(c) - share, -40, this.cnr); }
    _offFor(cnr) { return PASS_MHZ + Math.max(0, (this.cnr - cnr) / SKIRT_DB_PER_MHZ); }
    _approachReaches(off, tau) { return solve((t) => off - Math.abs(this._approach(t, tau)), 0, 20 * tau); }
    _calibrate(fade, leaving) {
      const near = this._offFor(this._cnrFor(0.97)), far = this._offFor(this._cnrFor(0.03));
      const span1 = leaving ? Math.log(far / near)
        : this._approachReaches(near, 1) - this._approachReaches(far, 1);
      return fade / Math.max(span1, 1e-6);
    }
    /** s from the approach's start to the first of the new station anyone could notice */
    firstAfter() {
      const off = Math.max(this._offFor(this._cnrFor(0.03)), this._offFor(cnrOfSnow(0.97)));
      return this._approachReaches(off, this.tau_in);
    }
    /** s from the approach's start to a clean picture (snow < 5 %) */
    cleanAfter() {
      return this._approachReaches(this._offFor(Math.min(this.cnr - 0.5, cnrOfSnow(CLEAN_SNOW))), this.tau_in);
    }
    _cnr(off) { return this.cnr - SKIRT_DB_PER_MHZ * Math.max(0, Math.abs(off) - PASS_MHZ); }

    at(t) {
      const [oldOff, newOff] = this.detune(t);
      const cvOld = this._cnr(oldOff), cvNew = this._cnr(newOff);
      const newOn = cvNew >= cvOld;
      const cv = newOn ? cvNew : cvOld;
      const snow = snowOf(cv), picture = 1 - snow;
      const beta = this.std.beta;
      const heard = (cs) => { const s = 10 ** (fmSnrDb(cs, beta) / 20); return s / (1 + s); };
      const aOld = heard(cvOld - this.sound_db), aNew = heard(cvNew - this.sound_db);
      const oldVol = aOld * (1 - aNew), newVol = aNew * this.loud;
      const hiss = Math.max(0, 1 - Math.max(aOld, aNew)) * this.hiss;
      let st = this._state;
      if (st === null || t < st.t) st = { t, gain: 1, roll: 0, colour: 1 };
      const dt = Math.max(0, t - st.t);
      st.t = t;
      const level = Math.sqrt(picture * picture + snow * snow);
      const target = Math.min(AGC_RANGE[1], Math.max(AGC_RANGE[0], 1 / Math.max(level, 1e-3)));
      st.gain += (target - st.gain) * (1 - Math.exp(-dt / AGC_TAU));
      const bright = st.gain * level;
      const tear = Math.max(0, Math.min(1, (this.h_thr + 6 - cv) / 6));
      if (cv > this.v_thr) {
        const r0 = st.roll - pyRound(st.roll);
        st.roll = r0 * Math.exp(-dt / V_PULL_TAU);
      } else {
        st.roll = ((st.roll + this.v_free * dt) % 1 + 1) % 1;      // Python's % (never negative)
      }
      const roll = st.roll - pyRound(st.roll);
      const want = cv > this.burst_thr ? 1 : 0;
      st.colour += (want - st.colour) * (1 - Math.exp(-dt / COLOUR_TAU));
      this._state = st;
      const off = newOn ? newOff : oldOff;
      return { old_vol: oldVol, hiss, new_vol: newVol, snow, picture, new_picture: newOn,
               cnr: cv, roll, tear, chroma: st.colour, bright,
               smear: Math.max(0, Math.min(1, off / 1)) * picture,
               bars: Math.max(0, Math.min(1, -off / 1)) * picture };
    }
  }

  const api = { TuneIn, STANDARDS, snowOf, cnrOfSnow, fmSnrDb, CLEAN_SNOW };
  if (typeof window !== 'undefined') window.PyTune = api;
  if (typeof module !== 'undefined') module.exports = api;
})();
