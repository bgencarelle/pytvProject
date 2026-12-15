/*
 * PyTV browser player.
 *
 * Follows the same rules as the local (pygame/GStreamer) player so the two
 * stay in sync:
 *   1. One schedule, from the Python server (/api/schedule): the same
 *      playlist.json µs timeline and the resolved REFERENCE_START_TIME.
 *   2. One clock: this page measures its offset to the server (/api/time).
 *   3. One rule: locate() below is a line-for-line port of
 *      ChannelManager.locate(); utilities/test_schedule_conformance.py
 *      checks they agree.
 *   4. Enforced per displayed frame: every frame the browser presents is
 *      compared with the frame the schedule says is due at that instant
 *      (requestVideoFrameCallback); small errors are trimmed with
 *      playbackRate, large ones re-seek.  The local player does the
 *      equivalent by locking GStreamer's clock to the wall clock.
 *
 * Keys (same as the local player): ←/→/Space channel, i info, f fullscreen,
 * 1/2 = ±1 ms, 3/4 = ±100 ms time offset; 5/6 = ±1 ms audio bias (this
 * device's output latency, remembered).
 */
'use strict';

const $ = (id) => document.getElementById(id);

const S = {
  sched: null,
  clockOff: 0,          // ms to add to Date.now() to get server time
  clockRtt: null,
  clockMeasured: null,  // ms, last measured offset to the server
  clockSource: '',
  serverChrony: null,
  timeOffset: 0,        // s – same meaning as TVEmulator.time_offset
  ch: null,
  phase: 'normal',      // normal | static
  staticEnd: 0,
  nextCh: null,
  overlayUntil: 0,
  info: false,
  started: false,
  frameDur: 1 / 30,
  errEma: null,
  errLog: [],           // [wall time, error s, settling?] per presented frame
  settleUntil: 0,       // frames right after a start/switch are "settling"
  debug: new URLSearchParams(location.search).has('debug'),
  audioLog: [],         // [wall time, currentTime error s, settling?]
  // Learned per device (persisted): delay between play() and playback
  // actually starting, and the audio output latency this device hides
  // from currentTime (calibrate with ?audio_bias_ms= or keys 5/6).
  playLead: Number(localStorage.getItem('pytv.playLead') || 0.03),
  audioBias: Number(new URLSearchParams(location.search).get('audio_bias_ms')
    ?? localStorage.getItem('pytv.audioBiasMs') ?? 0) / 1000,
  // Learned per device (persisted): how long a clip takes from "cue it"
  // to "ready to play" – a few ms from a fast disk, seconds on a phone.
  // Mid-clip starts (tuning in, changing channel) are cued that far ahead.
  loadLag: Number(localStorage.getItem('pytv.loadLag') || 0.12),
  muted: false,         // playing without sound until the first tap
  busySince: 0,         // when the screen began waiting for a video
  stalls: [],           // wall times the playing video ran out of data
};
window.PYTV = S;        // for debugging and the automated sync test

// ── time ────────────────────────────────────────────────────────────────
/*
 * Wall clock.  Devices meant to play together should run chrony (or another
 * NTP client): their system clocks then agree to well under a millisecond
 * on a LAN, which beats anything we could measure over HTTP.  So:
 *   • clock=system  – trust this device's system clock (kiosks with chrony)
 *   • clock=server  – always apply the offset measured against the server
 *   • clock=auto    – (default) measure; apply it only if it is clearly
 *                     bigger than the measurement's own uncertainty, i.e.
 *                     this device is NOT already synced (public viewers).
 * Date.now() only has 1 ms resolution, so time is read from the
 * high-resolution performance clock, re-anchored to the system clock
 * continuously so chrony's slewing is followed.
 */
const CLOCK_MODE = new URLSearchParams(location.search).get('clock') || 'auto';
let anchor = null;                  // system-clock ms − (timeOrigin + perf.now)
function reanchor() {
  // Date.now() is quantised to 1 ms; averaging many samples recovers the
  // sub-ms phase between it and the performance clock.
  const d = Date.now() - (performance.timeOrigin + performance.now()) + 0.5;
  if (anchor === null || Math.abs(d - anchor) > 50) anchor = d;   // first / step
  else anchor += 0.02 * (d - anchor);
}
const sysNowMs = () => performance.timeOrigin + performance.now() + (anchor ?? 0);
const wallNow = () => (sysNowMs() + S.clockOff) / 1000;
const perfToWall = (p) => (performance.timeOrigin + p + (anchor ?? 0) + S.clockOff) / 1000;

async function syncClock() {
  // NTP-style: the server stamps its time while handling the request; take
  // the midpoint of request-sent → first-response-byte from Resource Timing
  // (excludes fetch()/JSON overhead) and keep the tightest of several tries.
  let best = null;
  for (let i = 0; i < 10; i++) {
    const url = `/api/time?n=${Date.now()}_${i}`;
    const j = await (await fetch(url, { cache: 'no-store' })).json();
    const e = performance.getEntriesByName(new URL(url, location.href).href).pop();
    if (!(e && e.responseStart > 0 && e.requestStart > 0)) continue;
    const mid = performance.timeOrigin + (e.requestStart + e.responseStart) / 2 + (anchor ?? 0);
    const rtt = e.responseStart - e.requestStart;
    if (!best || rtt < best.rtt) best = { rtt, off: j.t * 1000 - mid };
  }
  performance.clearResourceTimings();
  fetch('/api/time?sync', { cache: 'no-store' }).then((r) => r.json())
    .then((j) => { S.serverChrony = j.chrony; }).catch(() => {});
  if (!best) return;
  S.clockRtt = best.rtt;
  S.clockMeasured = best.off;
  // uncertainty of one exchange: ±rtt/2 (+ server stamp resolution)
  const synced = Math.abs(best.off) <= best.rtt / 2 + 0.5;
  if (CLOCK_MODE === 'system' || (CLOCK_MODE === 'auto' && synced)) {
    S.clockOff = 0;
    S.clockSource = CLOCK_MODE === 'system' ? 'system (forced)' : 'system (already synced)';
  } else {
    S.clockOff = best.off;
    S.clockSource = 'server-measured';
  }
}

// ── THE scheduling rule – port of ChannelManager.locate() ───────────────
//   rel_us = int((now - ref) * TICK_HZ) % total_us
//   idx    = max(0, bisect_right(start_us, rel_us) - 1)
//   return idx, rel_us - start_us[idx]
function locate(chan, now, ref) {
  let rel = Math.trunc((now - ref) * 1000000) % chan.total_us;
  if (rel < 0) rel += chan.total_us;          // Python's % is never negative
  const st = chan.start_us;
  let lo = 0, hi = st.length;                 // bisect_right
  while (lo < hi) {
    const m = (lo + hi) >> 1;
    if (rel < st[m]) hi = m; else lo = m + 1;
  }
  const idx = Math.max(0, lo - 1);
  return [idx, rel - st[idx]];
}
window.pytvLocate = locate;

const effRef = () => S.sched.ref + S.timeOffset;
const chanOf = (ch) => S.sched.channels[String(ch)];
// channel up/down cycles through the numbered channels only; a hidden one
// (opened by its link, /player?ch=<name>) is never in the cycle
const chanList = () => Object.keys(S.sched.channels)
  .filter((k) => !S.sched.channels[k].hidden).map(Number).sort((a, b) => a - b);
const chanLabel = (ch) => chanOf(ch)?.label || String(ch).padStart(2, '0');
const chanName = (ch) => chanOf(ch)?.name || null;     // its own name, if it has one

function nextReal(chan, idx, step) {
  const n = chan.files.length;
  for (let k = 1; k <= n; k++) {
    const j = ((idx + step * k) % n + n) % n;
    if (chan.files[j] !== null) return j;
  }
  return idx;
}

// ── video elements ──────────────────────────────────────────────────────
const vids = [$('vA'), $('vB')];
let active = vids[0];
let standby = vids[1];
const keyOf = (ch, idx) => `${ch}:${idx}`;

function load(v, ch, idx) {
  // a lighter copy when one is chosen (the server sends the original if
  // this clip has none); takes effect from the next clip
  const url = chanOf(ch).files[idx] + (S.q && S.q !== 'source' ? '?q=' + S.q : '');
  v.dataset.key = keyOf(ch, idx);
  if (v.dataset.url !== url) {
    v.dataset.url = url;
    v.src = url;
    v._warm = false;          // new file = new media pipeline = cold start
  }
}

function stop(v) {
  v._armId = (v._armId || 0) + 1;            // cancels pending cue/fire
  clearTimeout(v._timer);
  v._state = 'idle';
  v.pause();
  v.classList.remove('on');
}

/*
 * Cue & fire – how both players start sound on time.
 * Pause, seek to `pos` (seconds into entry `idx` of channel `ch`), wait
 * until the browser has the data, then call play() exactly when the
 * schedule reaches `pos`, minus the learned start-up delay (playLead) and
 * the device's hidden output latency (audioBias).  Seeking while playing
 * lands unpredictably (±50 ms); this lands within a few ms.
 */
const CUE_AHEAD = 0.35;   // s: when (re)starting mid-clip, cue at least this far ahead
const LOG = (...a) => { if (S.debug) console.log(...a); };
// how far ahead to cue a mid-clip start: the learned load time and a margin
const cueAhead = () => Math.min(15, Math.max(CUE_AHEAD, S.loadLag * 1.25 + 0.2));
// one more load time measured (cue → ready): rises fast, falls slowly
function learnLag(sec) {
  const k = sec > S.loadLag ? 0.5 : 0.2;
  S.loadLag = Math.min(12, Math.max(0.05, (1 - k) * S.loadLag + k * sec));
  localStorage.setItem('pytv.loadLag', S.loadLag.toFixed(3));
  LOG(`load took ${(sec * 1000).toFixed(0)} ms → cue ${cueAhead().toFixed(2)} s ahead`);
  if (sec > 4) slowLine(`a load took ${sec.toFixed(1)} s`);
}

function arm(v, ch, idx, pos, retry = 0) {
  const id = (v._armId = (v._armId || 0) + 1);
  const t0 = wallNow();
  clearTimeout(v._timer);
  v._state = 'cueing';
  v.pause();
  v.playbackRate = 1;
  load(v, ch, idx);

  const fire = () => {
    if (v._armId !== id) return;
    if (v.readyState < 3) { v.addEventListener('canplay', fire, { once: true }); return; }
    const chan = chanOf(ch);
    const now = wallNow();
    learnLag(now - t0);
    const [i, o] = locate(chan, now, effRef());
    // wall time when the channel timeline reaches (entry idx, pos)
    const T = chan.total_us;
    let d = (chan.start_us[idx] + Math.round(pos * 1e6) - chan.start_us[i] - o) % T;
    if (d < 0) d += T;
    if (d > T / 2) d -= T;
    const lead = v._lead ?? S.playLead;
    const fireAt = now + d / 1e6 - lead - S.audioBias;
    const wait = fireAt - wallNow();
    if (wait < 0.004) {                        // missed it: cue further ahead
      if (retry < 3 && i === idx) {
        LOG(`arm ${v.id}: late by ${(-wait * 1000).toFixed(0)} ms, re-cue`);
        return arm(v, ch, idx, o / 1e6 + cueAhead() * (1 + retry / 2), retry + 1);
      }
      return startPlay(v, id);
    }
    v._state = 'armed';
    LOG(`arm ${v.id} ${keyOf(ch, idx)} @${pos.toFixed(3)} fires in ${(wait * 1000).toFixed(0)} ms`);
    v._timer = setTimeout(() => {
      if (v._armId !== id) return;
      while (wallNow() < fireAt) { /* spin the last few ms for precision */ }
      startPlay(v, id);
    }, Math.max(0, (wait - 0.012) * 1000));
  };

  const cue = () => {
    if (v._armId !== id) return;
    if (!v._warm) {
      // An element's first play() is much slower (audio renderer set-up),
      // so warm it up once, muted and hidden, before the real cue.
      v._warm = true;
      v.muted = true;
      const p = v.play();
      const done = () => {
        v.pause();
        v.muted = S.muted;
        if (v._armId === id) setTimeout(cue, 0);
      };
      if (p) p.then(() => setTimeout(done, 120), done); else done();
      return;
    }
    if (Math.abs(v.currentTime - pos) < 0.0005 && !v.seeking) return fire();
    v.addEventListener('seeked', fire, { once: true });
    v.currentTime = pos;
  };
  if (v.readyState === 0) v.addEventListener('loadedmetadata', cue, { once: true });
  else cue();
}

function startPlay(v, id) {
  if (v._armId !== id || !S.started) return;
  v._state = 'playing';
  v._startWall = wallNow();
  v._calib = [];
  S.errEma = null;
  S.settleUntil = wallNow() + 1.0;
  v.muted = S.muted;
  const p = v.play();
  // not even a muted start is allowed here (e.g. an iPhone in low power
  // mode): the start screen, one tap
  if (p) p.catch((e) => { if (e && e.name === 'NotAllowedError') needTap(); });
}

function swap() {
  [active, standby] = [standby, active];
  stop(standby);
  S.errEma = null;
}

// ── enforcement (every animation frame) ─────────────────────────────────
function enforce(t) {
  const chan = chanOf(S.ch);
  if (!chan || !S.started) return;
  if (chan.guide) {                           // the guide: no video (drawGuide)
    if (active._state !== 'idle') stop(active);
    if (standby._state !== 'idle') stop(standby);
    hidePause();
    return;
  }
  const [idx, offUs] = locate(chan, t, effRef());

  if (chan.files[idx] === null) {             // pause card
    showPause(chan, idx);
    if (active._state === 'playing') stop(active);
    armNext(chan, idx);
    return;
  }
  hidePause();

  const key = keyOf(S.ch, idx);
  if (active.dataset.key !== key || active._state === 'idle') {
    if (standby.dataset.key === key && standby._state !== 'idle') swap();
    else if (!(active.dataset.key === key && active._state !== 'idle')) {
      // too little of this clip left to load in time: wait for the next
      // (armNext cues it now); the "tuning" sign shows meanwhile
      const ahead = cueAhead();
      if ((chan.durations_us[idx] - offUs) / 1e6 > ahead + 0.5) arm(active, S.ch, idx, offUs / 1e6 + ahead);
    }
  }
  if (active._state === 'playing') {
    if (active.readyState >= 2) active.classList.add('on');
    if (active.ended || (active.paused && !active.seeking)) {
      arm(active, S.ch, idx, offUs / 1e6 + cueAhead());  // stalled → re-cue
    } else {
      audioCheck(active, t);
    }
  }
  if ((chan.durations_us[idx] - offUs) / 1e6 < Math.max(6, cueAhead() + 2)) armNext(chan, idx);
}

/** Cue the next real clip so it starts exactly at its scheduled time. */
function armNext(chan, idx) {
  const j = nextReal(chan, idx, +1);
  const key = keyOf(S.ch, j);
  if (j === idx || active.dataset.key === key) {
    // same file again (single-clip channel): reuse the active element
    if (active._state === 'idle' || active._state === 'playing' && chan.files[idx] === null) {
      arm(active, S.ch, j, 0);
    }
    return;
  }
  if (standby.dataset.key === key && standby._state !== 'idle') return;
  arm(standby, S.ch, j, 0);
}

// ── sync measurement & correction ───────────────────────────────────────
const HAS_RVFC = 'requestVideoFrameCallback' in HTMLVideoElement.prototype;

function watch(v) {
  if (!HAS_RVFC) return;
  const cb = (_now, meta) => {
    if (v === active && !v.paused) {
      frameCheck(v, meta.mediaTime, perfToWall(meta.expectedDisplayTime));
    }
    v.requestVideoFrameCallback(cb);
  };
  v.requestVideoFrameCallback(cb);
}

/** Video: log how far the presented frame is from the scheduled one. */
function frameCheck(v, mediaTime, tShow) {
  if (S.phase !== 'normal' || !v.dataset.key) return;
  const [ch, idx] = v.dataset.key.split(':').map(Number);
  if (ch !== S.ch) return;
  const [i2, offUs] = locate(chanOf(ch), tShow, effRef());
  if (i2 !== idx) return;
  if (v._lastMT !== undefined) {
    const d = mediaTime - v._lastMT;
    if (d > 0.004 && d < 0.2) S.frameDur = 0.9 * S.frameDur + 0.1 * d;
  }
  v._lastMT = mediaTime;
  S.errLog.push([tShow, mediaTime - offUs / 1e6, tShow < S.settleUntil]);
  if (S.errLog.length > 20000) S.errLog.splice(0, 5000);
}

/*
 * Audio: steer on currentTime (Chromium derives it from the audio clock).
 *  • first 0.3–0.9 s after a start: measure, then correct the start lead
 *  • |err| > 40 ms                 → cue & fire again
 *  • otherwise                     → trim playbackRate by ≤ ±0.5 %, pitch
 *    not preserved (a tiny resample is inaudible; time-stretch warbles).
 *    Device clock drift is ~0.01 %, so this has plenty of authority.
 */
const MAX_TRIM = 0.005;
function audioCheck(v, t) {
  if (v.seeking || v.readyState < 3) return;
  const [ch, idx] = v.dataset.key.split(':').map(Number);
  const chan = chanOf(ch);
  const [i2, offUs] = locate(chan, t, effRef());
  if (ch !== S.ch || i2 !== idx) return;
  const err = v.currentTime - offUs / 1e6 - S.audioBias;   // + = ahead
  const since = t - v._startWall;
  S.audioLog.push([t, err, t < S.settleUntil]);
  if (S.audioLog.length > 40000) S.audioLog.splice(0, 10000);

  if (v._calib) {
    if (since > 0.3) v._calib.push(err);
    if (since > 0.9) {
      const xs = v._calib.sort((a, b) => a - b);
      const med = xs[xs.length >> 1] || 0;
      v._calib = null;
      if (Math.abs(med) < 0.15) {                // learn start-up delay
        const lead = v._lead ?? S.playLead;
        v._lead = Math.min(0.5, Math.max(0, lead - 0.6 * med));
        S.playLead = Math.min(0.5, Math.max(0, S.playLead - 0.3 * med));
        localStorage.setItem('pytv.playLead', S.playLead.toFixed(4));
      }
      LOG(`start error ${(med * 1000).toFixed(1)} ms → ${v.id} lead ${((v._lead ?? S.playLead) * 1000).toFixed(1)} ms`);
    }
    if (since < 0.9) return;
  }
  if (Math.abs(err) > 0.040) {
    LOG(`off by ${(err * 1000).toFixed(1)} ms → re-cue`);
    arm(v, ch, idx, offUs / 1e6 + cueAhead());
    return;
  }
  S.errEma = S.errEma === null ? err : 0.92 * S.errEma + 0.08 * err;
  const e = S.errEma;
  // just after a start, close any leftover start error quickly (≤2 %,
  // ~1/3 semitone for <1 s) rather than letting it echo for seconds
  const lim = since < 3 && Math.abs(e) > 0.006 ? 0.02 : MAX_TRIM;
  const gain = since < 3 ? 1.5 : 0.5;
  let rate = v.playbackRate;
  if (Math.abs(e) > 0.0015) rate = 1 - Math.max(-lim, Math.min(lim, e * gain));
  else if (Math.abs(e) < 0.0005) rate = 1;
  if (Math.abs(v.playbackRate - rate) > 1e-5) v.playbackRate = rate;
}

// ── the screen's shape (setup page → Look & fonts) ──────────────────────
function applyScreen(sc) {
  const el = $('screen');
  const m = sc && /^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$/.exec(sc.aspect || '');
  el.classList.toggle('shaped', !!m);
  el.style.setProperty('--ar', m ? String(Number(m[1]) / Number(m[2])) : '1');
  el.style.setProperty('--fit', sc && sc.fit === 'cover' ? 'cover' : 'contain');
}

// ── change-over between channels (web/static.js: drawn, no file to load) ──
const cv = $('static');
const fxStatic = window.PyStatic.create(cv);
// the look of tuning to *ch*: its own, else the site's (setup page)
const OLD_LOOK = { type: 'static', block: 1, blur: 3, scanlines: 0.05, jitter: 0, tear: 0, tear_shift: 0,
                   flicker: [0.99, 1.1], gain: 1.4, persist: 0, vignette: 0, tint: '#ffffff',
                   hiss: 0.35, tone: 2000, audio_fade: 0.1, fade_in: 0.5 };
const lookFor = (ch) => chanOf(ch)?.transition || S.sched.transition ||
  { ...OLD_LOOK, sec: S.sched.static_burst_sec, tone: S.sched.static_cutoff_hz,
    audio_fade: S.sched.static_audio_crossfade || 0.1 };
const drawStatic = () => fxStatic.frame(performance.now());

let actx = null, hiss = null;
function initAudio() {
  if (actx) return actx;
  actx = new (window.AudioContext || window.webkitAudioContext)();
  hiss = window.PyStatic.hiss(actx);
  return actx;
}

function beginStatic(dest) {
  const t = wallNow();
  S.phase = 'static';
  S.nextCh = dest;
  S.look = lookFor(dest);
  S.staticEnd = t + S.look.sec;
  S.overlayUntil = t + S.sched.overlay_duration;
  stop(active);
  stop(standby);
  hidePause();
  cv.classList.add('on');                 // shown first: it is sized to the screen
  fxStatic.start(S.look);
  if (hiss) hiss.on(S.look);
  // cue the destination to start exactly when the burst ends – or, where
  // loading takes longer than the burst (a phone), as soon as it can be
  // ready; the static runs on until then
  const chan = chanOf(dest);
  if (chan) {
    const [idx, offUs] = locate(chan, Math.max(S.staticEnd, t + cueAhead()), effRef());
    if (chan.files[idx] !== null) arm(standby, dest, idx, offUs / 1e6);
  }
}

function finishStatic() {
  S.ch = S.nextCh;
  S.phase = 'normal';
  S.titleAt = wallNow();             // its title, if it has one
  showChInUrl();
  if (hiss) hiss.off(S.look);
  fxStatic.end(() => { if (S.phase === 'normal') cv.classList.remove('on'); });
}

// the address bar follows the channel (?ch=3, or ?ch=<name> for a hidden
// one), so a reload, bookmark or shared link opens what is on screen;
// replaced, not added, so Back doesn't step through channels
function showChInUrl() {
  const c = chanOf(S.ch);
  if (!c) return;
  const p = new URLSearchParams(location.search);
  p.set('ch', c.hidden ? c.label : String(S.ch));
  const q = String(p).replace(/=(?=&|$)/g, '');     // ?autostart stays as written
  history.replaceState(history.state, '', location.pathname + '?' + q + location.hash);
}

// ── pause card, badge, info ─────────────────────────────────────────────
function showPause(chan, idx) {
  const el = $('pause');
  const k = keyOf(S.ch, idx);
  if (el.dataset.key !== k) {
    el.dataset.key = k;
    const prev = chan.names[nextReal(chan, idx, -1)];
    const next = chan.names[nextReal(chan, idx, +1)];
    // per channel: a card image, and/or the "coming up next" titles
    el.style.backgroundImage = chan.card ? `url("${chan.card}")` : '';
    el.classList.toggle('img', !!chan.card);
    el.replaceChildren();
    if (chan.up_next !== false) {
      const t = document.createElement('span');
      t.textContent = `Just played:\n${prev}\n\nComing up next:\n${next}`;
      el.append(t);
    }
  }
  el.classList.add('on');
}
function hidePause() {
  $('pause').classList.remove('on');
  $('pause').dataset.key = '';
}

const fmtHMS = (s) => {
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
};

function errStats(windowSec = 10, settled = true) {
  const t = wallNow();
  const xs = S.errLog.filter((e) => e[0] > t - windowSec && !(settled && e[2]))
    .map((e) => e[1] * 1000);
  if (!xs.length) return null;
  const a = xs.map(Math.abs).sort((p, q) => p - q);
  const m = [...xs].sort((p, q) => p - q);
  return { n: xs.length, median: m[m.length >> 1], p95abs: a[Math.floor(a.length * 0.95)] };
}
window.pytvStats = errStats;

// the rate of the clip being shown, as the server sends it (size / length;
// asked once per clip and version, only while the info overlay is on)
const clipRates = new Map();
function clipRate(chan, idx) {
  const url = chan.files[idx];
  if (!url || !chan.durations_us[idx]) return null;
  const key = url + (S.q !== 'source' ? '?q=' + S.q : '');
  if (!clipRates.has(key)) {
    clipRates.set(key, null);
    fetch(key, { method: 'HEAD' }).then((r) => {
      const n = Number(r.headers.get('Content-Length'));
      if (r.ok && n) clipRates.set(key, n * 8 / (chan.durations_us[idx] / 1e6) / 1e6);
    }).catch(() => {});
  }
  return clipRates.get(key);
}

// an outline of *pct* % of the letters' height: shadows all round (the same
// thickness as the local player's Pillow stroke)
function outline(pct, color) {
  if (!(pct > 0)) return 'none';
  const w = pct / 100, out = [];
  for (let i = 0; i < 16; i++) {
    const a = i * Math.PI / 8;
    out.push(`${(Math.cos(a) * w).toFixed(3)}em ${(Math.sin(a) * w).toFixed(3)}em 0 ${color}`);
  }
  return out.join(',');
}

// the channel's title: for a few seconds after tuning in, where the setup
// page placed it (on the grid or the thirds), fading in and out; under it a
// line from the video's file name (its person and phrase), shown with the
// title and, with "under_each", for the first seconds of every video
function drawTitle(t) {
  const el = $('title');
  const chan = chanOf(S.ch), ti = chan && chan.title;
  const fade = S.sched.title_fade || 0.4;
  const alpha = (age) => (age >= 0 && age <= ti.sec ? Math.max(0, Math.min(1, age / fade, (ti.sec - age) / fade)) : 0);
  let aT = 0, aU = 0, under = '';
  if (S.phase === 'normal' && ti) {
    const age = t - (S.titleAt || -1e9);
    if (ti.on) aT = alpha(age);
    if (chan.under) {
      const [idx, offUs] = locate(chan, t, effRef());
      under = chan.under[idx] || '';
      if (under) aU = Math.max(alpha(age), ti.under_each ? alpha(offUs / 1e6) : 0);
    }
  }
  if (!aT && !aU) {
    el.classList.remove('on');
    return;
  }
  const [fx, fy, ax, ay] = (S.sched.title_pos || {})[ti.pos] || [0.5, 0.5, 0.5, 0.5];
  const fam = capFont(ti.font);
  const css = `font-size:calc(var(--h)*${ti.size});color:${ti.color};` +
    `text-shadow:${outline(ti.outline, ti.outline_color)};` +
    `text-align:${ax === 0 ? 'left' : ax === 1 ? 'right' : 'center'};` +
    'background:transparent;padding:0;' +
    (fam ? `font-family:"${fam}","DejaVu Sans",Arial,sans-serif;` : '');
  if (el.dataset.css !== css) { el.style.cssText = css; el.dataset.css = css; }
  if (el.children.length !== 2) el.replaceChildren(document.createElement('div'), document.createElement('div'));
  const [tEl, uEl] = el.children;
  const box = `background:${ti.box ? hexA(ti.box_color, ti.box_alpha) : 'transparent'};padding:0.1em 0.3em;` +
    `display:block;width:fit-content;margin:0 ${ax === 1 ? '0' : 'auto'} 0 ${ax === 0 ? '0' : 'auto'};`;
  const text = ti.text.split('{n}').join(chanLabel(S.ch)).split('{name}').join(chanName(S.ch) || chanLabel(S.ch));
  tEl.style.cssText = box + (aT ? '' : 'display:none;');
  uEl.style.cssText = box + `font-size:${(ti.under_size / ti.size).toFixed(4)}em;` + (aU ? '' : 'display:none;');
  if (tEl.textContent !== text) tEl.textContent = text;
  if (uEl.textContent !== under) uEl.textContent = under;
  tEl.style.opacity = String(aT);
  uEl.style.opacity = String(aU);
  el.classList.add('on');
  // place it: its anchor point on the spot, kept inside the screen
  const scr = $('screen'), W = scr.clientWidth, H = scr.clientHeight;
  const w = el.offsetWidth, h = el.offsetHeight;
  el.style.left = Math.max(0, Math.min(W - w, fx * W - ax * w)) + 'px';
  el.style.top = Math.max(0, Math.min(H - h, fy * H - ay * h)) + 'px';
}

function drawOverlays(t) {
  const ch = S.phase === 'static' ? S.nextCh : S.ch;
  const badge = $('badge');
  const b = chanOf(ch)?.badge;
  styleBadge(badge, b, chanLabel(ch), chanName(ch));
  badge.classList.toggle('on', (!b || b.show !== false) && (S.info || t < S.overlayUntil || !!(b && b.always)));
  drawTitle(t);

  const info = $('info');
  info.classList.toggle('on', S.info);
  if (!S.info) return;
  const chan = chanOf(ch);
  const [idx, offUs] = chan ? locate(chan, t, effRef()) : [0, 0];
  const rate = chan ? clipRate(chan, idx) : null;
  const lines = [`Channel ${chanLabel(ch)}${chanName(ch) ? ' · ' + chanName(ch) : ''}  Δ${(S.timeOffset * 1000).toFixed(0)} ms  ` +
                 `quality ${qualityText()}` +
                 (rate ? `  clip ${rate.toFixed(1)} Mbit/s` : '') +              // this video
                 (S.mbps ? `  line ${S.mbps.toFixed(1)} Mbit/s` : '') +          // the viewer's connection
                 `  load ${S.loadLag.toFixed(2)} s`];                             // cue → ready, learned
  if (chan) {
    const name = chan.guide ? 'GUIDE' : chan.files[idx] === null ? 'PAUSE' : chan.names[idx];
    lines.push(`Total len  ${fmtHMS(chan.total_us / 1e6)}`,
      `Current    ${name}  ${fmtHMS(offUs / 1e6)} / ${fmtHMS(chan.durations_us[idx] / 1e6)}`,
      `Next       ${chan.names[nextReal(chan, idx, +1)]}`);
  }
  const st = errStats();
  lines.push('', `clock ${S.clockSource}: applied ${S.clockOff.toFixed(2)} ms, ` +
      `measured ${S.clockMeasured?.toFixed(2)} ± ${(S.clockRtt / 2)?.toFixed(2)} ms`,
    `server chrony: ${!S.serverChrony ? '?' : !S.serverChrony.available ? 'n/a'
      : `${S.serverChrony.synced ? 'synced' : 'NOT synced'}, offset ${S.serverChrony.offset_ms} ms,` +
        ` max error ${S.serverChrony.max_error_ms} ms`}`,
    st ? `frame error  median ${st.median.toFixed(1)} ms, p95 |${st.p95abs.toFixed(1)}| ms` : 'frame error  –',
    `audio error  ${S.errEma === null ? '–' : (S.errEma * 1000).toFixed(1) + ' ms'}` +
      `  rate ${active.playbackRate.toFixed(4)}`,
    `play lead ${(S.playLead * 1000).toFixed(1)} ms  audio bias ${(S.audioBias * 1000).toFixed(0)} ms (5/6)` +
      `  frame ${(S.frameDur * 1000).toFixed(1)} ms${HAS_RVFC ? '' : '  (no rVFC)'}`);
  info.textContent = lines.join('\n');
}

// ── actions (keyboard, remote via /api/events) ──────────────────────────
function act(a) {
  switch (a.type) {
    case 'switch_channel': {
      if (S.phase !== 'normal') return;
      const l = chanList();
      let dest = a.to;
      const i = l.indexOf(S.ch);
      if (dest === 'next') dest = l[(i + 1) % l.length];
      else if (dest === 'prev') dest = l[(i - 1 + l.length) % l.length];
      if (chanOf(dest)) beginStatic(Number(dest));
      break;
    }
    case 'show_badge': S.overlayUntil = wallNow() + S.sched.overlay_duration; break;
    case 'settings': newSettings(a); break;
    case 'tune_name': {                // a hidden channel: its own page
      const p = new URLSearchParams(location.search);
      p.set('ch', String(a.name)); p.set('autostart', '');
      location.search = String(p).replace(/=(?=&|$)/g, '');
      break;
    }
    case 'toggle_overlay': S.info = !S.info; break;
    case 'adjust_offset': S.timeOffset += a.delta || 0; S.errEma = null; break;
    case 'adjust_audio_bias':
      S.audioBias += a.delta || 0;
      localStorage.setItem('pytv.audioBiasMs', String(Math.round(S.audioBias * 1000)));
      S.errEma = null;
      break;
    case 'toggle_captions':
      S.cc = !S.cc;
      localStorage.setItem('pytv.captions', S.cc ? '1' : '0');   // this viewer's choice
      toast(`Captions ${S.cc ? 'on' : 'off'}`);
      break;
    case 'toggle_fullscreen':
      if (document.fullscreenElement) document.exitFullscreen();
      else document.documentElement.requestFullscreen().catch(() => {});
      break;
  }
}
window.pytvAct = act;

// Keyboards, TV remotes (a TV's browser, HDMI-CEC, an IR receiver on a Pi
// – they arrive as these keys) and media buttons all change channel.
const NEXT = { type: 'switch_channel', to: 'next' }, PREV = { type: 'switch_channel', to: 'prev' };
const BADGE = { type: 'show_badge' }, CC = { type: 'toggle_captions' };
const KEYS = {
  ArrowRight: NEXT, ' ': NEXT, ArrowLeft: PREV,
  ArrowUp: NEXT, ArrowDown: PREV, PageUp: NEXT, PageDown: PREV,         // CH+ / CH−
  ChannelUp: NEXT, ChannelDown: PREV, MediaTrackNext: NEXT, MediaTrackPrevious: PREV,
  Enter: BADGE, Info: BADGE, ClosedCaptionToggle: CC, Subtitle: CC,
  i: { type: 'toggle_overlay' },
  f: { type: 'toggle_fullscreen' },
  c: CC,
};
// sync tuning: only with ?debug – on a remote, digits pick a channel
const TUNE = {
  1: { type: 'adjust_offset', delta: +0.001 },
  2: { type: 'adjust_offset', delta: -0.001 },
  3: { type: 'adjust_offset', delta: +0.100 },
  4: { type: 'adjust_offset', delta: -0.100 },
  5: { type: 'adjust_audio_bias', delta: +0.001 },
  6: { type: 'adjust_audio_bias', delta: -0.001 },
};
// some TV browsers send CH+/CH− only as key codes (Samsung, LG: 427/428)
const KEYCODES = { 427: NEXT, 428: PREV, 33: NEXT, 34: PREV, 457: BADGE, 460: CC };
let digits = '', digitTimer = 0;
function typeDigit(d) {                 // "1", "2" → channel 12, like a TV
  digits = (digits + d).slice(-3);
  toast(`CH ${digits}_`);
  clearTimeout(digitTimer);
  const go = () => {
    const n = Number(digits); digits = '';
    if (chanOf(n) && !chanOf(n).hidden) act({ type: 'switch_channel', to: n });
    else toast(`No channel ${n}`);
  };
  digitTimer = setTimeout(go, digits.length >= 3 ? 0 : 1300);
}
// q: try the picture versions – only for a browser signed in to the setup
// page while it runs (the server says so: S.sched.tester); viewers get none
function cycleQuality() {
  const names = (S.sched.qualities || []).map((q) => q.name);
  if (!names.length) { toast('No lighter copies yet (utilities/web_copies.py)'); return; }
  const order = ['auto', ...names];
  const cur = S.qAuto ? 'auto' : S.q;
  const next = order[(order.indexOf(cur) + 1) % order.length];
  S.qAuto = next === 'auto';
  S.q = S.qAuto ? autoQuality() : next;
  vids.forEach((v) => { stop(v); v.dataset.key = ''; });   // reload this clip now
  const chan = chanOf(S.ch);
  let [idx] = chan ? locate(chan, wallNow(), effRef()) : [0];
  const card = chan && chan.files[idx] === null;          // a pause card: the next clip
  if (card) idx = nextReal(chan, idx, +1);
  const url = chan && chan.files[idx];
  toast(`Picture: ${qualityText()}`, 4000);
  if (url) {                         // what the server actually sends for this clip
    fetch(url + (S.q !== 'source' ? '?q=' + S.q : ''), { method: 'HEAD' })
      .then((r) => {
        const v = r.headers.get('X-PyTV-Version');
        if (v) toast(`Picture: ${qualityText()} – ${card ? 'next' : 'this'} clip: ${v}`, 4000);
      })
      .catch(() => {});
  }
}
document.addEventListener('keydown', (e) => {
  if (!S.started) return;
  if (S.sched.tester && (e.key === 'q' || e.key === 'Q')) { cycleQuality(); e.preventDefault(); return; }
  const a = (S.debug && TUNE[e.key]) || KEYS[e.key] || (e.key === 'Unidentified' || !e.key ? KEYCODES[e.keyCode] : null);
  if (a) { act(a); e.preventDefault(); return; }
  if (/^[0-9]$/.test(e.key) && !S.debug) { typeDigit(e.key); e.preventDefault(); }
});

// touch and mouse: tap or click the right side for the next channel, the
// left side for the one before, the middle to see which it is; on a touch
// screen a swipe changes channel too (left or up: next).  The tap that
// turns the sound on only does that.
let touch0 = null;
const SIDE = 0.3;                                    // each side: 30 % of the width
const sideOf = (x) => x < innerWidth * SIDE ? -1 : x > innerWidth * (1 - SIDE) ? 1 : 0;
function sideTap(x) {
  const side = sideOf(x);
  if (!side) { act(BADGE); return; }
  act(side > 0 ? NEXT : PREV);
  const el = $(side > 0 ? 'edgeR' : 'edgeL');       // a flash of the arrow
  el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
}
addEventListener('pointerdown', (e) => {
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  touch0 = { x: e.clientX, y: e.clientY, t: performance.now(), mouse: e.pointerType === 'mouse',
             wasMuted: S.muted, wasStarted: S.started };
});
addEventListener('pointerup', (e) => {
  if (!touch0 || !S.started) { touch0 = null; return; }
  const dx = e.clientX - touch0.x, dy = e.clientY - touch0.y, dt = performance.now() - touch0.t;
  const { mouse, wasMuted, wasStarted } = touch0;
  touch0 = null;
  const far = Math.max(40, Math.min(innerWidth, innerHeight) * 0.08);
  if (!mouse && dt < 900 && Math.abs(dx) > far && Math.abs(dx) > Math.abs(dy) * 1.5) act(dx < 0 ? NEXT : PREV);
  else if (!mouse && dt < 900 && Math.abs(dy) > far && Math.abs(dy) > Math.abs(dx) * 1.5) act(dy < 0 ? NEXT : PREV);
  else if (dt < (mouse ? 1500 : 400) && Math.abs(dx) < 15 && Math.abs(dy) < 15) {
    if (!wasStarted) { /* this tap started the player */ }
    else if (wasMuted && !S.muted) act(BADGE);         // this tap turned the sound on
    else sideTap(e.clientX);
  }
});
addEventListener('pointercancel', () => { touch0 = null; });
// a mouse shows its pointer, and the arrow of the side it is over, while it moves
let mouseIdle = 0;
addEventListener('pointermove', (e) => {
  if (e.pointerType !== 'mouse' || !S.started) return;
  const side = sideOf(e.clientX);
  document.body.classList.add('mouse');
  document.body.classList.toggle('overL', side < 0);
  document.body.classList.toggle('overR', side > 0);
  clearTimeout(mouseIdle);
  mouseIdle = setTimeout(() => document.body.classList.remove('mouse', 'overL', 'overR'), 2500);
});
document.documentElement.addEventListener('pointerleave', () => document.body.classList.remove('overL', 'overR'));

// headphone, Bluetooth-remote and lock-screen buttons: next / previous
function mediaButtons() {
  const ms = navigator.mediaSession;
  if (!ms) return;
  try {
    ms.setActionHandler('nexttrack', () => act(NEXT));
    ms.setActionHandler('previoustrack', () => act(PREV));
  } catch (_) { /* not offered here */ }
}

// ── captions (.srt, parsed by the server – the same cues as the local player)
const SUBS = new Map();            // cue URL → cues | null while loading
const FONTS = new Map();           // font URL → CSS family name
// the channel badge, as configure.py's page designs it (same in app.py)
const BADGE_POS = {
  tl: 'top:calc(var(--h)*1.5);left:calc(var(--h)*1.5)', tc: 'top:calc(var(--h)*1.5);left:50%;transform:translateX(-50%)',
  tr: 'top:calc(var(--h)*1.5);right:calc(var(--h)*1.5)', c: 'top:50%;left:50%;transform:translate(-50%,-50%)',
  bl: 'bottom:calc(var(--h)*1.5);left:calc(var(--h)*1.5)', bc: 'bottom:calc(var(--h)*1.5);left:50%;transform:translateX(-50%)',
  br: 'bottom:calc(var(--h)*1.5);right:calc(var(--h)*1.5)',
};
function hexA(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`;
}
function styleBadge(el, b, label, name) {
  b = b || { text: 'CH {n}', size: 6.6, color: '#00ff00', box: true, box_color: '#000000', box_alpha: 0.7, pos: 'tr', font: null };
  const fam = capFont(b.font);
  const css = `position:absolute;top:auto;right:auto;bottom:auto;left:auto;transform:none;${BADGE_POS[b.pos] || BADGE_POS.tr};font-size:calc(var(--h)*${b.size});color:${b.color};` +
    `background:${b.box ? hexA(b.box_color, b.box_alpha) : 'transparent'};` +
    (fam ? `font-family:"${fam}","DejaVu Sans Mono",monospace;` : '') +
    (b.box ? '' : 'text-shadow:0 0 .12em #000,0 0 .12em #000;');
  if (el.dataset.css !== css) { el.style.cssText = css; el.dataset.css = css; }
  const text = b.text.split('{n}').join(label).split('{name}').join(name || label);
  if (el.textContent !== text) el.textContent = text;
}
function capFont(url) {
  if (!url) return null;
  if (!FONTS.has(url)) {
    const fam = 'pytv-caption-' + FONTS.size;
    FONTS.set(url, fam);
    new FontFace(fam, `url("${url}")`).load().then((f) => document.fonts.add(f)).catch(() => {});
  }
  return FONTS.get(url);
}
function loadSubs(url) {
  if (!url || SUBS.has(url)) return;
  SUBS.set(url, null);
  fetch(url).then((r) => r.json()).then((j) => SUBS.set(url, j.cues || []))
    .catch(() => SUBS.delete(url));
}
function cueAt(cues, t) {
  let lo = 0, hi = cues.length;                  // first start > t
  while (lo < hi) { const m = (lo + hi) >> 1; if (cues[m][0] <= t) lo = m + 1; else hi = m; }
  for (let i = lo - 1; i >= 0 && t - cues[i][0] < 60; i--) if (t < cues[i][1]) return cues[i][2];
  return '';
}
function toast(msg, ms = 1500) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('on');
  clearTimeout(toast.t);
  toast.t = setTimeout(() => el.classList.remove('on'), ms);
}
function drawCaptions() {
  const el = $('caption');
  let text = '';
  if (S.cc && S.phase === 'normal' && active._state === 'playing' && active.dataset.key) {
    const [ch, idx] = active.dataset.key.split(':').map(Number);
    const chan = chanOf(ch);
    if (ch === S.ch && chan && chan.subs && chan.subs[idx]) {
      loadSubs(chan.subs[idx]);
      loadSubs(chan.subs[nextReal(chan, idx, +1)]);   // the next clip's, early
      const cues = SUBS.get(chan.subs[idx]);
      if (cues) text = cueAt(cues, active.currentTime);
      const fam = capFont(chan.caption_font);
      const ff = fam ? `"${fam}", "DejaVu Sans", Arial, sans-serif` : '';
      if (el.style.fontFamily !== ff) el.style.fontFamily = ff;
      const fs = `calc(var(--h) * ${chan.caption_size || 4.5})`;
      if (el.style.fontSize !== fs) el.style.fontSize = fs;
      const cs = S.sched.caption_style;               // colour and outline, all channels
      const look = cs ? cs.color + '|' + cs.outline + '|' + cs.outline_color : '';
      if (cs && el.dataset.look !== look) {
        el.style.color = cs.color;
        el.style.textShadow = outline(cs.outline, cs.outline_color);
        el.dataset.look = look;
      }
    }
  }
  if (el.textContent !== text) el.textContent = text;
  el.classList.toggle('on', !!text);
}

// ── the guide channel: bars for what is on now and coming up ─────────────
// A row per public channel, and one per hidden channel this viewer has
// opened (remembered in the browser); rows share the height, and when
// there are too many for it they turn over page by page – the same page
// on every screen, as on a TV.  Each bar is one video, as long as it
// plays, with its words from the file name (setup page → guide).
const gEl = $('guide');
let gLast = 0;
function seenHidden() {
  try { return JSON.parse(localStorage.getItem('pytv.seenHidden') || '[]').filter((x) => typeof x === 'string'); }
  catch (_) { return []; }
}
function rememberHidden(label) {
  const xs = seenHidden().filter((x) => x.toLowerCase() !== label.toLowerCase());
  localStorage.setItem('pytv.seenHidden', JSON.stringify([label, ...xs].slice(0, 20)));
}
async function loadGuideHidden() {
  const seen = seenHidden();
  if (!seen.length || !Object.values(S.sched.channels).some((c) => c.guide)) { S.guideHidden = []; return; }
  try {
    const r = await (await fetch('/api/guide?seen=' + encodeURIComponent(seen.join(',')), { cache: 'no-store' })).json();
    S.guideHidden = r.hidden || [];
  } catch (_) { /* keep what we had */ }
}
function guideRows() {
  const rows = chanList().filter((k) => !chanOf(k).guide)
    .map((k) => ({ chan: chanOf(k), num: chanLabel(k), name: chanName(k) || '' }));
  for (const h of S.guideHidden || []) rows.push({ chan: h, num: '', name: h.name || h.label, hidden: true });
  return rows;
}
const esc = (x) => String(x).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const hhmm = (t) => { const d = new Date(t * 1000); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
// the videos of *chan* between wall times ws and we: [{i, s, e}]
function guideBars(chan, ws, we) {
  const out = [];
  if (!chan.total_us) return out;
  let [i, off] = locate(chan, ws, effRef());
  let s = ws - off / 1e6;
  for (let n = 0; s < we && n < 300; n++) {
    const e = s + chan.durations_us[i] / 1e6;
    out.push({ i, s, e });
    s = e;
    i = (i + 1) % chan.files.length;
  }
  return out;
}
// how much time the guide shows: as set, or ("fit") about five videos of
// the usual length across, so their words have room
const NICE_MIN = [5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240];
function guideSpan(rows) {
  const set = chanOf(S.ch).span_min;
  if (set) return set * 60;
  const ds = [];
  for (const r of rows) {
    r.chan.durations_us.forEach((d, i) => { if (r.chan.files[i] !== null && ds.length < 5000) ds.push(d / 1e6); });
  }
  ds.sort((a, b) => a - b);
  const med = ds.length ? ds[ds.length >> 1] : 300;
  return (NICE_MIN.find((m) => m * 60 >= med * 5) || 240) * 60;
}
// text widths, for fitting words to their bar (canvas, in the guide's font)
const gMeasure = document.createElement('canvas').getContext('2d');
function textW(text, fam, px) {
  gMeasure.font = `${px}px ${fam}`;
  return gMeasure.measureText(text).width;
}
// the biggest size (≤ max) at which *text* fits w×h px, in one line or two
function fitText(text, fam, w, h, max, oneLine) {
  if (!text || w < max * 0.9) return null;
  const w100 = textW(text, fam, 100) || 1;
  const one = Math.min(max, h / 1.25, w / w100 * 100);
  if (one >= max * 0.75 || oneLine) return { fs: Math.max(one, max * 0.5), two: false };
  const two = Math.min(max, h / 2.5, w * 1.8 / w100 * 100);
  return two > one ? { fs: Math.max(two, max * 0.4), two: true } : { fs: Math.max(one, max * 0.4), two: false };
}
const cell = (text, fit, cls, style) => !fit ? `<b class="${cls}" style="${style}"></b>` :
  `<b class="${cls}${fit.two ? ' two' : ''}" style="${style};font-size:${fit.fs.toFixed(1)}px"><span>${esc(text)}</span></b>`;
const GUIDE_LOOK = { title: 'Guide', size: 100, spotlight: true, font: null, bg: '#0b1630', fg: '#e8eefc',
  accent: '#ffd34d', bar: '#1d3a78', now_bar: '#2f5fc4', bar_text: '#e8eefc' };
function drawGuide(t, show) {
  gEl.classList.toggle('on', show);
  if (!show || t - gLast < 0.5) return;
  gLast = t;
  const L = { ...GUIDE_LOOK, ...(chanOf(S.ch).look || {}) };
  const ff = capFont(L.font);
  const fam = (ff ? `"${ff}", ` : '') + '"DejaVu Sans", Arial, sans-serif';
  const vars = `--g-bg:${L.bg};--g-fg:${L.fg};--g-accent:${L.accent};--g-bar:${L.bar};--g-now:${L.now_bar};--g-bt:${L.bar_text};font-family:${fam.replace(/"/g, "'")}`;
  if (gEl.dataset.vars !== vars) { gEl.style.cssText = vars; gEl.dataset.vars = vars; }
  const k = L.size / 100;
  const rows = guideRows();
  const span = guideSpan(rows);
  const ws = t - span * 0.08, we = ws + span;       // "now" a little in from the left
  const H = $('screen').clientHeight || innerHeight, W = $('screen').clientWidth || innerWidth;
  const pad = H * 0.02 * 2;
  // the words at the top, as big as fit (leaving the badge its corner)
  const bp = (chanOf(S.ch).badge || {}).pos || 'tr';
  const room = bp[0] === 't' ? W * (bp === 'tc' ? 0.56 : 0.78) : W;
  const headMax = H * 0.075 * k;
  const titleFs = Math.min(headMax, (room - pad) / (textW(L.title, fam, 100) || 1) * 100 * 0.97);
  const headH = headMax * 1.45, rulerH = H * 0.06;
  const headPad = bp === 'tl' ? `padding-left:${W - room}px` : bp === 'tc' ? 'justify-content:center' : '';
  const avail = H - pad / 2 - headH - rulerH;
  // rows share the height; few rows leave the room below to a "now on" panel
  const spotMin = H * 0.26;
  let rowH, per = rows.length, pages = 1, spot = false;
  if (L.spotlight && rows.length && rows.length * H * 0.13 <= avail - spotMin) {
    rowH = Math.min(H * 0.2, (avail - spotMin) / rows.length);
    spot = true;
  } else {
    rowH = Math.min(H * 0.25, avail / Math.max(1, rows.length));
    if (rowH < H * 0.075) {
      rowH = H * 0.075;
      per = Math.max(1, Math.floor(avail / rowH));
      pages = Math.ceil(rows.length / per);
    }
  }
  const page = Math.floor(t / 8) % pages;
  const shown = rows.slice(page * per, page * per + per);
  const two = rowH >= H * 0.095;                     // room for name and phrase apart
  const fs = Math.min(rowH * (two ? 0.27 : 0.4) * k, rowH * 0.42);
  const step = [60, 120, 300, 600, 900, 1800, 3600].find((x) => x * 7 >= span) || 3600;   // ≤ 7 marks
  // the channel column: as wide as its longest number or name needs
  const colPx = Math.min(W * 0.28, Math.max(W * 0.08,
    Math.max(...shown.map((r) => Math.max(textW(r.num, fam, fs), textW(r.name, fam, fs))), textW(hhmm(t) + ' 9/9', fam, rulerH * 0.62)) + fs * 1.4));
  const colW = colPx / W;
  const trackPx = W - colPx - pad;
  const px = (x) => (x - ws) / span * trackPx;
  const pos = (l, w) => `left:${(l - ws) / span * 100}%;width:${w / span * 100}%`;
  let ruler = '';
  for (let x = Math.ceil(ws / step) * step; x < we; x += step) ruler += `<span style="left:${((x - ws) / span * 100).toFixed(3)}%">${hhmm(x)}</span>`;
  const words = (chan, i) => ((chan.listing && chan.listing[i]) || (chan.names && chan.names[i]) || '').split('\n').filter(Boolean);
  let body = '';
  for (const r of shown) {
    const bars = guideBars(r.chan, ws, we).map((b) => ({ ...b, gap: r.chan.files[b.i] === null, w: words(r.chan, b.i) }));
    // neighbours often share a line (one person asked many questions, or one
    // question put to many people): that line is said once, across them all,
    // and each bar has the room for its own
    // (the pauses between them don't count)
    const real = bars.filter((b) => !b.gap && b.w.length > 1);
    let shared = -1;
    if (two) {
      const same = [0, 1].map((n) => real.reduce((c, b, j) => c + (j && b.w[n] === real[j - 1].w[n] ? 1 : 0), 0));
      if (Math.max(...same) > 0) shared = same[1] > same[0] ? 1 : 0;
    }
    const barH = rowH * 0.84;
    const cs = [];                                     // {text, fit, cls, style}
    let cells = '';
    if (shared >= 0) {
      const own = 1 - shared, topH = barH * 0.42, lowH = barH * 0.58;
      for (let j = 0; j < real.length;) {                // the shared line, run by run
        let n = j + 1;
        while (n < real.length && real[n].w[shared] === real[j].w[shared]) n++;
        const l = Math.max(real[j].s, ws), e = Math.min(real[n - 1].e, we);
        if (e > l) {
          const text = real[j].w[shared];
          const now = real[j].s <= t && t < real[n - 1].e;
          cs.push({ text, fit: fitText(text, fam, px(e) - px(l) - fs * 0.8, topH, fs, true), cls: 'gtop' + (now ? ' now' : ''), style: pos(l, e - l) });
        }
        j = n;
      }
      for (const b of bars) {
        const l = Math.max(b.s, ws), w = Math.min(b.e, we) - l;
        if (w <= 0) continue;
        if (b.gap) { cells += `<i class="gap" style="${pos(l, w)}"></i>`; continue; }
        const full = b.w.length < 2, text = full ? b.w.join('') : b.w[own];   // one line only: the whole bar
        cs.push({ text, fit: fitText(text, fam, w / span * trackPx - fs * 0.8, full ? barH : lowH, fs * 0.8),
          cls: (full ? 'gfull' : 'glow') + (b.s <= t && t < b.e ? ' now' : ''), style: pos(l, w) });
      }
    } else {
      for (const b of bars) {
        const l = Math.max(b.s, ws), w = Math.min(b.e, we) - l;
        if (w <= 0) continue;
        if (b.gap) { cells += `<i class="gap" style="${pos(l, w)}"></i>`; continue; }
        const wPx = w / span * trackPx - fs * 0.8, now = b.s <= t && t < b.e ? ' now' : '';
        if (two && b.w.length > 1) {                   // a line each, each fitted
          const f = [fitText(b.w[0], fam, wPx, barH / 2, fs, true), fitText(b.w[1], fam, wPx, barH / 2, fs, true)];
          const g = f[0] && f[1] ? Math.min(f[0].fs, f[1].fs) : 0;
          cells += !g ? `<b class="gfull${now}" style="${pos(l, w)}"></b>` :
            `<b class="gfull${now}" style="${pos(l, w)};font-size:${g.toFixed(1)}px"><span>${esc(b.w[0])}</span><span>${esc(b.w[1])}</span></b>`;
        } else {
          const text = b.w.join(' – ');
          cs.push({ text, fit: fitText(text, fam, wPx, barH, fs), cls: 'gfull' + now, style: pos(l, w) });
        }
      }
    }
    // one size along a row's tier, where it fits: no bar bigger than the middling one
    for (const tier of ['gtop', 'glow', 'gfull']) {
      const mine = cs.filter((c) => c.fit && c.cls.startsWith(tier)), sz = mine.map((c) => c.fit.fs).sort((x, y) => x - y);
      for (const c of mine) c.fit = { ...c.fit, fs: Math.min(c.fit.fs, sz[sz.length >> 1]) };
    }
    cells += cs.map((c) => cell(c.text, c.fit, c.cls, c.style)).join('');
    body += `<div class="grow${r.hidden ? ' hid' : ''}" style="height:${rowH.toFixed(1)}px;font-size:${fs.toFixed(1)}px">` +
      `<div class="gch" style="flex-basis:${colW * 100}%"><span class="gnum">${esc(r.num)}</span><span class="gname">${esc(r.name)}</span></div>` +
      `<div class="gtrack${shared >= 0 ? ' tiers' : ''}">${cells}<i class="gnow" style="left:${((t - ws) / span * 100).toFixed(3)}%"></i></div></div>`;
  }
  // the "now on" panel: a channel at a time, its name and question in full
  let panel = '';
  if (spot) {
    const r = rows[Math.floor(t / 8) % rows.length];
    const bs = guideBars(r.chan, t, t + 6 * 3600).filter((b) => r.chan.files[b.i] !== null);
    const say = (b) => b ? words(r.chan, b.i) : [];
    const spotH = avail - rows.length * rowH;
    const big = Math.min(spotH * 0.125, H * 0.06 * k), mid = big * 0.78;
    const room = (W - pad - big * 3.4) * 0.94;
    const fitLine = (x, max) => Math.min(max, room / (textW(x, fam, 100) || 1) * 100);
    const entry = (tag, b, note) => {
      const w = say(b);
      if (!w.length) return '';
      return `<div class="gsline"><span class="gstag">${tag}</span><div>` +
        `<div style="font-size:${fitLine(w[0], big).toFixed(1)}px">${esc(w[0])}</div>` +
        (w[1] ? `<div class="gs2" style="font-size:${fitLine(w[1], mid).toFixed(1)}px">${esc(w[1])}</div>` : '') +
        `<div class="gsnote" style="font-size:${(mid * 0.6).toFixed(1)}px">${note}</div></div></div>`;
    };
    const now = bs[0], next = bs.find((b) => b.s > t);
    panel = `<div class="gspot" style="font-size:${big.toFixed(1)}px"><div class="gshead"><span class="gnum">${esc(r.num)}</span> ${esc(r.name)}</div>` +
      entry('Now', now && now.s <= t ? now : null, now ? `${Math.max(1, Math.ceil((now.e - t) / 60))} min left` : '') +
      entry('Next', next, next ? hhmm(next.s) : '') + '</div>';
  }
  gEl.innerHTML =
    `<div class="ghead" style="height:${headH.toFixed(1)}px;${headPad}"><span class="gtitle" style="font-size:${titleFs.toFixed(1)}px">${esc(L.title)}</span></div>` +
    `<div class="grow gruler" style="height:${rulerH.toFixed(1)}px;font-size:${(rulerH * 0.42).toFixed(1)}px"><div class="gch" style="flex-basis:${colW * 100}%">` +
    `<span class="gclock" style="font-size:${(rulerH * 0.62).toFixed(1)}px">${hhmm(t)}` +
    (pages > 1 ? ` <span class="gpage">${page + 1}/${pages}</span>` : '') + `</span></div><div class="gtrack">${ruler}</div></div>` +
    `<div class="gbody">${body}</div>${panel}`;
}

// ── waiting for a video: a "tuning" sign, so a slow line doesn't look dead ──
function showBusy(t) {
  let busy;
  if (!S.started) busy = false;                        // the start screen is up
  else if (S.phase === 'static') busy = t > S.staticEnd + 0.3;   // longer than the burst
  else busy = !chanOf(S.ch)?.guide && !$('pause').classList.contains('on') &&
    (!active.classList.contains('on') || active.readyState < 3 && !active.ended);
  if (!busy) S.busySince = 0;
  else if (!S.busySince) S.busySince = t;
  $('wait').classList.toggle('on', !!S.busySince && t - S.busySince > 0.6);
}

// the playing video ran out of data: twice in half a minute is too many
function stalled(v) {
  if (v !== active || v._state !== 'playing' || v.seeking || wallNow() - v._startWall < 1) return;
  const t = wallNow();
  S.stalls = S.stalls.filter((x) => t - x < 30).concat(t);
  LOG(`${v.id} stalled (${S.stalls.length} in 30 s)`);
  if (S.stalls.length >= 2) slowLine('stalls');
}
// the line can't keep up: a lighter copy from the next load on (auto only),
// for the rest of this visit
function slowLine(why) {
  const list = (S.sched.qualities || []).map((q) => q.name);
  const i = list.indexOf(S.q);
  if (!S.qAuto || i < 0 || i >= list.length - 1 || wallNow() - (S.qDownAt || 0) < 15) return;
  S.q = list[i + 1];
  S.qDownAt = wallNow();
  S.stalls = [];
  sessionStorage.setItem('pytv.qcap', S.q);
  LOG(`${why} → ${S.q}`);
}

// ── main loop & start-up ────────────────────────────────────────────────
function tick() {
  const t = wallNow();
  if (S.phase === 'static') {
    drawStatic();
    // Like the local player, keep the static up until the destination is
    // actually playing on schedule (or it's a pause card / takes too long).
    const ready = standby._state === 'playing' || standby._state === 'idle';
    if (t >= S.staticEnd && (ready || t > S.staticEnd + 20)) finishStatic();
  }
  if (S.phase === 'normal') enforce(t);
  drawGuide(t, S.phase === 'normal' && !!chanOf(S.ch)?.guide);
  showBusy(t);
  drawCaptions();
  drawOverlays(t);
  requestAnimationFrame(tick);
}

// ── picture quality: lighter copies (utilities/web_copies.py) ───────────
// Chosen automatically – viewers have no say.  ?q=source|1080|720|480 in
// the link fixes it (for testing, or a kiosk); otherwise "auto": the best
// version this line carries with room to spare (around a clip change two
// clips load at once) and this screen can show.
async function measureSpeed() {
  const kept = Number(sessionStorage.getItem('pytv.mbps'));
  if (kept) return kept;
  const t0 = performance.now();
  let bytes = 0;
  try {
    const r = await fetch('/api/speed', { cache: 'no-store' });
    const rd = r.body.getReader();
    for (;;) {
      const { done, value } = await rd.read();
      if (done) break;
      bytes += value.length;
      if (performance.now() - t0 > 2000) { rd.cancel(); break; }   // slow line: enough to know
    }
  } catch (_) { return 0; }
  const mbps = bytes * 8 / 1e6 / Math.max(0.05, (performance.now() - t0) / 1000);
  sessionStorage.setItem('pytv.mbps', mbps.toFixed(2));
  return mbps;
}
// the best version this connection carries AND this screen can show: the
// originals for a big screen on a fast line, smaller copies otherwise
// a phone or tablet: mobile networks come and go, so the smallest copy
// that fills its screen, from the start (no speed test)
const MOBILE = (navigator.userAgentData && navigator.userAgentData.mobile) ||
  /Mobi|Android|iPhone|iPad|iPod/i.test(navigator.userAgent) ||
  (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);   // iPad
function autoQuality() {
  let list = S.sched.qualities || [];            // best first (originals, 1080, 720, 480)
  if (!list.length) return 'source';
  // "save data" on the phone: the lightest; a copy that stalled this visit: no better
  if (navigator.connection && navigator.connection.saveData) return list[list.length - 1].name;
  // a phone or tablet: the smallest version at least as tall as the
  // picture is shown – held sideways, 16:9, in the screen's own points
  // (not its device pixels: on a phone those would ask for 1080p) – so a
  // phone gets 480p and a tablet 720p; none that tall: the biggest there is.
  // The list is already capped by the site's best picture.
  if (MOBILE) {
    const long = Math.max(screen.width, screen.height), short = Math.min(screen.width, screen.height);
    const shown = Math.min(short, long * 9 / 16);
    const tall = list.filter((q) => (q.height || Infinity) >= shown);
    return (tall[tall.length - 1] || list[0]).name;
  }
  const cap = list.findIndex((q) => q.name === sessionStorage.getItem('pytv.qcap'));
  if (cap > 0) list = list.slice(cap);
  const screenPx = Math.min(screen.width, screen.height) * (devicePixelRatio || 1);
  const fit = list.filter((q) => q.kbps * 1.6 / 1000 <= S.mbps);
  if (!fit.length) return list[list.length - 1].name;            // slow line: lightest
  const sharp = fit.filter((q) => !q.height || q.height <= screenPx * 1.1);
  return (sharp[0] || fit[fit.length - 1]).name;
}
const qualityText = () => (S.q === 'source' ? 'original' : S.q + 'p') + (S.qAuto ? ' (auto)' : S.sched.tester ? ' (chosen)' : ' (link)');
// the setup page's "best picture": the originals, or no better than a copy
const maxIsSource = () => (S.sched.max_quality || 'source') === 'source';
async function pickQuality(qs) {
  const list = (S.sched.qualities || []).map((q) => q.name);
  const forced = qs.get('q');
  if (forced && (forced === 'source' && maxIsSource() || list.includes(forced))) { S.q = forced; S.qAuto = false; return; }
  S.qAuto = true;
  S.mbps = list.length && !MOBILE ? await measureSpeed() : 0;   // a phone: 480p, no test
  // a phone on a slow network says so: no better than its own estimate
  const c = navigator.connection;
  if (c && /(^|-)[23]g$/.test(c.effectiveType || '') && c.downlink > 0) S.mbps = Math.min(S.mbps, c.downlink);
  S.q = autoQuality();
}

// The setup page saved (or the server restarted): carry on with what is
// on offer now.  New channels, badges, looks: taken over in place, without
// a break unless this channel's own videos changed.  New player code: the
// page is loaded again.
let refreshing = false;
async function newSettings(v) {
  const had = S.sched && S.sched.version;
  if (!had || refreshing) return;
  if (v.code && had.code && v.code !== had.code) {
    location.reload();
    return;
  }
  if (!v.v || v.v === had.v) return;
  refreshing = true;
  try {
    const s = await (await fetch(S.schedUrl, { cache: 'no-store' })).json();
    const before = JSON.stringify(chanOf(S.ch) || null);
    S.sched = s;
    applyScreen(s.screen);
    S.cards = Object.values(s.channels)
      .filter((c) => c.card).map((c) => Object.assign(new Image(), { src: c.card }));
    const qBefore = S.q;
    const list = (s.qualities || []).map((q) => q.name);
    if (S.qAuto || (S.q !== 'source' && !list.includes(S.q)) || (S.q === 'source' && !maxIsSource())) {
      S.qAuto = true; S.q = autoQuality();           // the copies on offer may differ
    }
    if (!chanOf(S.ch)) S.ch = chanList()[0];         // its channel is gone
    if (JSON.stringify(chanOf(S.ch) || null) !== before || S.q !== qBefore) {
      vids.forEach((x) => { stop(x); x.dataset.key = ''; });   // load the new clip now
    }
    clipRates.clear();
    await loadGuideHidden();
  } catch (_) {
    /* keep playing what we have */
  } finally {
    refreshing = false;
  }
}

async function start() {
  S.started = true;
  S.titleAt = wallNow();
  $('start').classList.remove('on');
  initAudio();
  if (actx.state !== 'running') await actx.resume().catch(() => {});
  mediaButtons();
}

// Browsers let a page play by itself only without sound, so it starts
// muted with a "tap for sound" sign; the first tap, click or key turns the
// sound on (and does what it always does).  A kiosk started with
// --autoplay-policy=no-user-gesture-required has sound from the start.
const GESTURES = ['pointerup', 'touchend', 'click', 'keydown'];
function soundOn() {
  GESTURES.forEach((g) => removeEventListener(g, soundOn, true));
  initAudio();
  if (actx.state !== 'running') actx.resume().catch(() => {});
  S.muted = false;
  vids.forEach((v) => { v.muted = false; });
  $('sound').classList.remove('on');
  if (!S.started) start();
}
function startMuted() {
  S.muted = true;
  vids.forEach((v) => { v.muted = true; });
  $('sound').textContent = matchMedia('(hover: none)').matches ? 'tap for sound' : 'click or press a key for sound';
  $('sound').classList.add('on');
  GESTURES.forEach((g) => addEventListener(g, soundOn, true));
  start();
}
// the browser refused to play at all: back to the start screen
function needTap() {
  if (!S.started) return;
  S.started = false;
  vids.forEach((v) => stop(v));
  $('sound').classList.remove('on');
  $('start').classList.add('on');
  GESTURES.forEach((g) => addEventListener(g, soundOn, true));
}

async function main() {
  for (let i = 0; i < 200; i++) reanchor();
  setInterval(reanchor, 250);
  const qs = new URLSearchParams(location.search);
  const qch = (qs.get('ch') || '').trim();
  const named = qch && !/^\d+$/.test(qch);          // ?ch=<name>: a hidden channel
  S.schedUrl = '/api/schedule' + (named ? '?hidden=' + encodeURIComponent(qch) : '');
  S.sched = await (await fetch(S.schedUrl, { cache: 'no-store' })).json();
  await syncClock();
  setInterval(() => syncClock().catch(() => {}), 60000);
  await pickQuality(qs);
  applyScreen(S.sched.screen);

  const hiddenKey = Object.keys(S.sched.channels).find((k) => S.sched.channels[k].hidden);
  // captions shown?  ?cc=1/0 in the link, else this viewer's last choice
  // ("c"), else the site default (configure.py)
  const ccq = qs.get('cc'), ccs = localStorage.getItem('pytv.captions');
  S.cc = ccq !== null ? ccq !== '0' : ccs !== null ? ccs === '1' : S.sched.captions_default !== false;
  S.cards = Object.values(S.sched.channels)        // preload card images
    .filter((c) => c.card).map((c) => Object.assign(new Image(), { src: c.card }));
  const want = named ? Number(hiddenKey) : Number(qch || S.sched.start_channel);
  if (named && hiddenKey) rememberHidden(S.sched.channels[hiddenKey].label);   // for the guide
  await loadGuideHidden();
  S.ch = chanOf(want) ? want : chanList()[0];
  S.overlayUntil = wallNow() + S.sched.overlay_duration;
  vids.forEach((v) => {
    v.preservesPitch = false;          // tiny rate trims: resample, don't stretch
    v._state = 'idle';
    v.addEventListener('waiting', () => stalled(v));
    watch(v);
  });

  try {
    // ?remote=<name>: this screen also takes commands sent to that name
    // (/action?cmd=…&to=<name>&key=… – the setup page's remote key)
    const dev = (qs.get('remote') || '').trim().slice(0, 40);
    const es = new EventSource('/api/events' + (dev ? '?device=' + encodeURIComponent(dev) : ''));
    es.onmessage = (m) => { try { act(JSON.parse(m.data)); } catch (_) {} };
  } catch (_) { /* no remote */ }

  // Plays straight away: with sound where the browser allows it (a kiosk
  // with --autoplay-policy=no-user-gesture-required), else muted until
  // the first tap.
  initAudio();
  if (actx.state === 'running') start();
  else startMuted();
  requestAnimationFrame(tick);
}

main().catch((e) => {
  document.body.style.cursor = 'auto';
  document.body.textContent = `PyTV player failed to start: ${e}`;
});
