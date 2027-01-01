/*
 * PyTV browser player.
 *
 * Follows the same rules as the local (pygame/GStreamer) player so the two
 * stay in sync:
 *   1. One schedule, from the Python server (/api/schedule): the same
 *      channels.json µs timeline and the resolved REFERENCE_START_TIME.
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
 * Keys (same as the local player): ←/→/Space channel, i info, f fullscreen.
 */
'use strict';

const $ = (id) => document.getElementById(id);
// the last *n* things pushed, oldest first from items(): a fixed size, no
// array growing and shifting every frame on a kiosk that runs for days
function ring(n) {
  const a = new Array(n);
  let i = 0, len = 0;
  return {
    push(x) { a[i] = x; i = (i + 1) % n; if (len < n) len++; },
    items: () => (len < n ? a.slice(0, len) : a.slice(i).concat(a.slice(0, i))),
    get length() { return len; },
  };
}

const S = {
  sched: null,
  clockOff: 0,          // ms to add to Date.now() to get server time
  clockRtt: null,
  clockMeasured: null,  // ms, last measured offset to the server
  clockSource: '',
  serverChrony: null,
  ch: null,
  phase: 'normal',      // normal | static
  staticEnd: 0,
  nextCh: null,
  overlayUntil: 0,
  info: new URLSearchParams(location.search).has('info'),   // the info panel (i); ?info: open from the start (a phone: no key)
  started: false,
  frameDur: 1 / 30,
  errEma: null,
  rateBase: 1,         // the rate that cancels this device's clock drift (learned)
  errLog: ring(3000),   // [wall time, error s, settling?] per presented frame (errStats: the last 10 s)
  settleUntil: 0,       // frames right after a start/switch are "settling"
  debug: new URLSearchParams(location.search).has('debug'),
  audioLog: ring(6000), // [wall time, currentTime error s, settling?] (only with ?debug)
  // Learned per device (persisted): delay between play() and playback
  // actually starting.
  playLead: Number(stGet('pytv.playLead') || 0.03),
  // Learned per device (persisted): how long a clip takes from "cue it"
  // to "ready to play" – a few ms from a fast disk, seconds on a phone.
  // Mid-clip starts (tuning in, changing channel) are cued that far ahead.
  // A median of the last three loads: one slow load (a hiccup, one big
  // copy) doesn't slow the next cue, and two in a row still do.
  loadLag: Math.min(1.5, Number(stGet('pytv.loadLag') || 0.12)),
  lagSamps: (() => {
    try {
      const a = JSON.parse(stGet('pytv.lagSamps') || '[]');
      if (Array.isArray(a)) return a.filter((x) => Number.isFinite(x) && x > 0)
        .slice(-3).map((x) => Math.min(12, Math.max(0.05, x)));
    } catch (_) {}
    return [];
  })(),
  noPreSeek: stGet('pytv.noPreSeek') === '1',   // this browser: no seek before the first play
  loads: 0,             // loads finished this visit (the first is often slow)
  startsMeasured: 0,    // starts whose error was measured this visit (audioCheck)
  muted: false,         // playing without sound until the first tap
  // the viewer's (or a remote's) volume and mute – kept for the next visit
  volume: Math.max(0, Math.min(1, Number(stGet('pytv.volume') ?? 1) || 0)),
  userMute: stGet('pytv.mute') === '1',
  busySince: 0,         // when the screen began waiting for a video
  stalls: [],           // wall times the playing video ran out of data
};
// remembered loads held to the same cap as loadLag: one stale slow visit
// (up to 12 s) would else set every first cue far ahead – and the first
// start waits it out
S.lagSamps = S.lagSamps.map((x) => Math.min(1.5, x));
if (S.lagSamps.length) {
  const a = S.lagSamps.slice().sort((x, y) => x - y);
  S.loadLag = Math.min(S.loadLag, a[(a.length - 1) >> 1]);
}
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
// browser storage that may be refused (private mode, storage turned off, a
// full quota on an old Safari): read as empty, writes dropped – never an
// exception that stops the player
function stGet(k, session) {
  try { return (session ? sessionStorage : localStorage).getItem(k); } catch (_) { return null; }
}
function stSet(k, v, session) {
  try { (session ? sessionStorage : localStorage).setItem(k, v); } catch (_) {}
}
// fetch with a time limit: a hung request fails instead of waiting for the
// server's own time-out
function fetchT(url, ms, opts = {}) {
  const ac = new AbortController();
  const t = setTimeout(() => ac.abort(), ms);
  return fetch(url, { ...opts, signal: ac.signal }).finally(() => clearTimeout(t));
}
const wallNow = () => (sysNowMs() + S.clockOff) / 1000;
const perfToWall = (p) => (performance.timeOrigin + p + (anchor ?? 0) + S.clockOff) / 1000;

async function syncClock(budgetMs = Infinity) {
  // NTP-style: the server stamps its time while handling the request; take
  // the midpoint of request-sent → first-response-byte from Resource Timing
  // (excludes fetch()/JSON overhead) and keep the tightest of several tries.
  // Tuning in, a slow line (a phone) may spend only *budgetMs* on it – at
  // least three tries – so the picture isn't held up; the check every
  // minute makes all ten.
  let best = null;
  // the browser keeps few timing entries (250); clips, fonts and speed
  // tests fill them, and a full buffer would leave these tries unseen
  performance.clearResourceTimings();
  const t0 = performance.now();
  for (let i = 0; i < 10 && (i < 3 || performance.now() - t0 < budgetMs); i++) {
    const url = `/api/time?n=${Date.now()}_${i}`;
    let j;
    try {
      const r = await fetchT(url, 3000, { cache: 'no-store' });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      j = await r.json();
    } catch (e) { LOG(`clock: ${url} failed (${e})`); break; }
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

// ── THE scheduling rule – port of ChannelManager.locate(), shared with the
// guides and the local player in web/guide_model.js
const locate = PyGuide.locate;
window.pytvLocate = locate;

const effRef = () => S.sched.ref;
const chanOf = (ch) => S.sched.channels[String(ch)];
// channel up/down cycles through the numbered channels only; a hidden one
// (opened by its link, /player?ch=<name>) is never in the cycle
// up/down: every channel at a number – the public ones, and the hidden ones
// this viewer has opened (the schedule only has those: ?hidden=); a hidden
// one without a number (key -1, -2 …) only by its link
const chanList = () => Object.keys(S.sched.channels)
  .map(Number).filter((k) => k >= 0).sort((a, b) => a - b);
const chanLabel = (ch) => Number(ch) < 0 ? chanOf(ch)?.label || '' : String(ch).padStart(2, '0');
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

function load(v, ch, idx, pos = 0) {
  const base = chanOf(ch).files[idx];
  v.dataset.key = keyOf(ch, idx);
  v._ch = ch; v._idx = idx;
  // piece by piece (?mse=1, web/feed.js): the size can change mid-clip
  if (feedable(base)) {
    const url = 'feed:' + base;
    if (v.dataset.url !== url) {
      LOG(`${v.id} source: pieces ${base} (${S.q}p)`);
      dropFeed(v);
      v.dataset.url = url;
      v._feed = window.PyFeed.create(v, base, feedOpts(v, base));
      v._warm = false;
    }
    return;
  }
  // a lighter copy when one is chosen (the server sends the original if
  // this clip has none); takes effect from the next clip
  const url = clipUrl(base);
  if (v.dataset.url !== url) {
    LOG(`${v.id} source: ${url.startsWith('/hls/') ? 'HLS' : 'whole'} ${base} → ${url}`);
    dropFeed(v);
    v.dataset.url = url;
    if (v.srcObject) v.srcObject = null;   // a feed's (iOS): else it would still play
    const hls = url.startsWith('/hls/');
    v._startAt = hls && S.hlsStart && pos > 1 ? +pos.toFixed(3) : null;   // (arm: begin)
    v.src = url + (v._startAt !== null ? `&t=${v._startAt}` : '') +
      (S.debug ? `${url.includes('?') ? '&' : '?'}d=${LOG_ID}` : '');     // the server logs its requests (?debug)
    v._warm = false;          // new file = new media pipeline = cold start
  }
}

// ── HLS: Apple's browsers (Safari, and every iPhone browser – they are all
// Safari inside) ───────────────────────────────────────────────────────────
// Their own player reads a fragmented MP4 (the copies) from end to end
// before it plays: 40–50 MB before the first picture.  The same copy as an
// HLS playlist (web_player /hls, hls.py: byte ranges into it) plays from
// the first piece, on schedule (utilities/testpages/hlstest.html: within a frame).  The
// originals ('source', or a clip without copies) have no playlist: whole,
// as before (a failed playlist: that clip whole from then on).
// ?hls=0 off, ?hls=1 on in any browser that plays HLS (tests).
const UA = navigator.userAgent;
const APPLE = /AppleWebKit/.test(UA) && !/Chrome\/|Chromium|Edg\/|OPR\/|Android/.test(UA);
const HLS_ARG = new URLSearchParams(location.search).get('hls');
const HLS = HLS_ARG !== '0' && (APPLE || HLS_ARG === '1')
  && !!document.createElement('video').canPlayType('application/vnd.apple.mpegurl');
// Safari: play() takes about 0.2 s to get going after a seek, every start
// (iPhone logs: 170–240 ms late at a 30 ms lead) – begun with that, not
// 30 ms (a start well off, a re-cue, the rest trimmed for seconds)
if (APPLE && stGet('pytv.playLead') === null) S.playLead = 0.2;
// …and an iPhone's HLS element, paused and untapped, never answers a seek
// before its first play (every iPhone log): the warm-up goes first from
// the start – not found out by a PRESEEK_S wait each first visit
if (APPLE && HLS) S.noPreSeek = true;
else if (!APPLE) S.noPreSeek = false;      // (a slow line was once taken for an iPhone here, and remembered)
S.noHls = new Set();                   // clips whose playlist failed: whole
// …and its first seek into a clip often never ends (iPhone logs: 20 of 110;
// 5–10 s until a reload gets there).  So the playlist says where to begin
// (&t=, EXT-X-START): the element plays from there, no seek at all.  A
// browser that begins at 0 anyway (Chrome), or twice doesn't get going:
// off for the visit, sought as before.  ?start=0 off
S.hlsStart = HLS && new URLSearchParams(location.search).get('start') !== '0';
S.startFails = 0;
function clipUrl(base) {
  const q = S.q && S.q !== 'source' ? S.q : '';
  if (HLS && /^\d+$/.test(q) && base.startsWith('/media/') && !S.noHls.has(base)) {
    return '/hls/' + base.slice(7) + '?q=' + q;
  }
  return base + (q ? '?q=' + q : '');
}

// ── piece by piece (web/feed.js): every browser but Apple's (HLS, above) ──
// The copies are fragmented MP4: the player fetches a few seconds at a
// time and the size changes between pieces, up or down, mid-clip (no
// stall waiting for the next clip).  The line's speed comes from those
// fetches, not from speed tests.  The originals, and anything the feed
// can't play, load whole as before.
// Playing a copy whole, Firefox ignores the piece table and reads every
// piece before the place it is sent to (a seek 23 min into a long clip:
// over 40 s at 1.5 Mbit/s; pieces: 0.5 s), and Chrome asks six times, one
// after another, before it has the place (a change on 4 Mbit/s, 150 ms away:
// 3.4 s; pieces: 2.0).  ?mse=0 off, ?mse=1 on (Apple's too).
const MSE_ARG = new URLSearchParams(location.search).get('mse');
const FEED = (MSE_ARG === '1' || (MSE_ARG !== '0' && !APPLE)) && !!window.PyFeed?.supported;
S.noFeed = new Set();                  // clips the feed handed back: whole files
S.feedMbps = 0;                        // the line, from the feed's fetches
S.feedAt = 0;
const feedRungs = () => (S.sched.qualities || []).map((q) => q.name).filter((n) => /^\d+$/.test(n));
const feedable = (base) => FEED && !S.feedOff && /^\d+$/.test(S.q || '') && !S.noFeed.has(base);
function dropFeed(v) {
  if (v._feed) { v._feed.destroy(); v._feed = null; }
}
function feedOpts(v, base) {
  return {
    want: () => S.q,
    rungs: feedRungs,
    idle: () => v._state === 'idle',
    // on screen, or the next clip loading: either one's slow fetches count
    onScreen: () => v._state !== 'idle',
    // too much for this computer: the smaller size now, not after what is loaded
    soon: () => wallNow() - (S.lagAt || 0) < 30,
    // falls at once, rises slowly: a line that got worse is believed
    // straight away, one quick fetch is not
    rate: (mbps) => {
      const k = !S.feedMbps ? 1 : mbps < S.feedMbps ? 0.8 : 0.3;
      S.feedMbps = (1 - k) * S.feedMbps + k * mbps;
      S.feedAt = wallNow();
    },
    mbps: () => S.feedMbps,
    low: (r, mbps) => slowLine('pieces arriving too slowly', false, 4, r, mbps || 0.001),
    secs: () => clipSecs(v._ch, v._idx),
    progress: () => { v._prog = performance.now(); },
    // lasting: this clip whole from now on; 'visit': every clip until the
    // next tap or command (a Media Source that won't open – an iPhone may
    // open it only after a tap)
    fail: (why, lasting) => {
      if (lasting === 'visit') S.feedOff = why;
      else if (lasting) S.noFeed.add(base);
      v._feed = null;
      v.dataset.url = '';                // loaded again: whole, or a fresh feed
      if (v._state !== 'idle') stop(v);  // enforce / armNext cue it again
    },
    log: LOG,
  };
}

function stop(v) {
  v._armId = (v._armId || 0) + 1;            // cancels pending cue/fire
  clearTimeout(v._timer);
  clearTimeout(v._stuckT);
  clearTimeout(v._seekT);
  v._state = 'idle';
  v.pause();
  if (v._feed) v._feed.rest(true);
  v.classList.remove('on');
}

/*
 * Cue & fire – how both players start sound on time.
 * Pause, seek to `pos` (seconds into entry `idx` of channel `ch`), wait
 * until the browser has the data, then call play() exactly when the
 * schedule reaches `pos`, minus the learned start-up delay (playLead).
 * Seeking while playing
 * lands unpredictably (±50 ms); this lands within a few ms.
 */
const STATIC_MAX = 8;     // s: the static waits this long past its burst, then the tuning sign
const PRESEEK_S = 1.5;   // s: a seek before the first play with no answer by then (an iPhone)
const STUCK = 10;         // s: a load with no answer by then is dropped and made again
const SEEK_STUCK = 1.5;    // s: a seek with no answer by then: the source loaded afresh, the same size (an iPhone;
                          // an answer comes in 0.14 s, 90 % within 0.31; ~1 in 16 never comes, a reload answers in ~0.7)
const SLOW_LOAD = 3;      // s: the picture's load taking longer: a lighter copy (auto)
const SLOW_FIRST = 8;     // s: the same for the visit's first load (often slow: see learnLag)
const SILENT_FIRST = 1.5; // s: the same for the visit's first load (an iPhone leaves it unanswered nearly every visit)
const SILENT = 2.5;       // s: a load with no answer at all by then is asked again, once (an iPhone
                          // leaves about 1 request in 10 unanswered for 5-20 s; the next answers in < 1 s;
                          // an answer comes in 0.4-0.9 s, at most 1.4 s seen)
const CUE_AHEAD = 0.35;   // s: when (re)starting mid-clip, cue at least this far ahead
const LOG = (...a) => {
  if (!S.debug) return;
  console.log(...a);
  shipLog(a.join(' '));
};
// ?debug: the log also goes to the server (web_player /api/log →
// client-debug.log), so a player on another device can be read; sent every
// few seconds, the schedule's time first on each line
const LOG_ID = Math.random().toString(36).slice(2, 8);
const logBuf = [];
function shipLog(line) {
  const t = wallNow();
  const d = new Date(t * 1000);
  logBuf.push(`${d.toTimeString().slice(0, 8)}.${String(d.getMilliseconds()).padStart(3, '0')} ${line}`);
  if (logBuf.length > 400) logBuf.splice(0, logBuf.length - 400);   // offline: the latest
}
function sendLog() {
  while (logBuf.length) {
    let n = 0, len = 0;                  // up to ~3 KB a request (fits a URL)
    while (n < logBuf.length && len + logBuf[n].length < 3000) len += logBuf[n++].length + 1;
    const part = logBuf.splice(0, Math.max(1, n));
    fetch(`/api/log?s=${LOG_ID}&l=${encodeURIComponent(part.join('\n').slice(0, 6000))}`,
          { cache: 'no-store', keepalive: true }).catch(() => {});
  }
}
if (new URLSearchParams(location.search).has('debug')) {
  setInterval(sendLog, 3000);
  addEventListener('pagehide', sendLog);
  document.addEventListener('visibilitychange', () => shipLog(`page ${document.visibilityState}`));
  shipLog(`start ${navigator.userAgent} screen ${screen.width}x${screen.height}@${devicePixelRatio} ` +
          `page ${document.visibilityState} cores ${navigator.hardwareConcurrency || '?'} memory ${navigator.deviceMemory || '?'} GB ${location.search}`);
}
// ?debug: how this browser plays the clips, and why (once, at start-up):
// each clip's own way is logged as it loads ("source:"), with any fallback
function logPath(qs) {
  if (!S.debug) return;
  const hls = document.createElement('video').canPlayType('application/vnd.apple.mpegurl');
  // pieces and HLS only for a copy's size (?q=source: the original, whole)
  const numericQ = /^\d+$/.test(S.q || '');
  const path = numericQ && FEED ? 'pieces' : numericQ && HLS ? 'HLS' : 'whole';
  LOG(`path: ${path} | canPlayType(HLS) '${hls}' | apple ${APPLE} ` +
      `pieces ${FEED} | MediaSource ${!!window.MediaSource} ManagedMediaSource ${!!window.ManagedMediaSource} ` +
      `PyFeed ${!!window.PyFeed?.supported} | HLS ${HLS} FEED ${FEED} | q ${S.q}${S.qAuto ? ' auto' : ''} ` +
      `| ?hls=${qs.get('hls') ?? '-'} ?mse=${qs.get('mse') ?? '-'}`);
  LOG(`sched: ref ${S.sched.ref} (${S.sched.reference_tz || 'local'}) | chs ${chanList().join(',')}`);
}
// ?debug: a line whenever what is on screen changes – each player's clip,
// state, place and whether it shows, against the schedule's clip and place
let showSig = '';
function traceShow(t) {
  const chan = chanOf(S.ch);
  if (!chan || !chan.total_us || chan.guide || chan.page) return;
  const [i, o] = locate(chan, t, effRef());
  const one = (v) => `${v.id}${v === active ? '*' : ''} ${(v.dataset.key || '-').split(':')[1] ?? '-'} ${v._state}` +
    `${v.classList.contains('on') ? ' SHOWN' : ''}${v.seeking ? ' seeking' : ''}${v.paused ? '' : ' running'}`;
  const sig = `${one(vids[0])} | ${one(vids[1])} | sched ${S.ch}:${i}`;
  if (sig === showSig) return;
  showSig = sig;
  const at = (v) => v.currentTime.toFixed(2);
  LOG(`show: ${sig}@${(o / 1e6).toFixed(2)}  (vA @${at(vids[0])}, vB @${at(vids[1])})`);
}
// A clip's MP4 index (its "moov", at the front of the file) must arrive
// whole before any picture: about 800 bytes per second of clip, in every
// copy size – 60 KB for a minute, 1.3 MB for half an hour.  On a slow line
// a long clip's load is mostly that, and a lighter copy doesn't shorten it.
const INDEX_BPS = 800;
// its fetch time on this line (as measured, else 1 Mbit/s), with a margin
const lineBps = () => (S.mbps ? S.mbps * 1e6 : 1e6);
const indexSecs = (durS) => (durS || 0) * INDEX_BPS * 8 / lineBps() * 1.5;
const clipSecs = (ch, idx) => (chanOf(ch)?.durations_us[idx] || 0) / 1e6;
// how far ahead to cue a mid-clip start: the learned load time and a margin
// before this visit's first load: the shortest lead – a slow line misses it
// once and is re-cued with the load time just measured (fire); a lead from
// a past visit would make every fresh start wait it out
const firstAhead = () => (S.loads ? cueAhead() : CUE_AHEAD);
const cueAhead = () => Math.min(15, Math.max(CUE_AHEAD, S.loadLag * 1.25 + 0.2, S.playLead + 0.2));
// one more load time measured (cue → ready): the median of the last three;
// a single slow load is ignored, and a single fast one (from the browser's
// cache: believed at once, it made the next real load late)
function learnLag(sec, durS = 0, allowDown = true) {
  // what a whole original's index adds (*durS*: its length; 0 for copies,
  // HLS and pieces – their index is small) is not the line's usual load
  // time: left out, or one long clip would slow every start after it.
  // Only once the line's speed is measured: guessed (1 Mbit/s), it took
  // most real loads for nothing, and the cue stayed at its minimum
  if (durS && S.mbps) sec -= indexSecs(durS) / 1.5;
  sec = Math.max(0.05, sec);
  // a first visit (no loads remembered): this one counts at once – too
  // far ahead is a little more "tuning", too little is late every time
  S.lagSamps.push(sec);
  if (S.lagSamps.length > 3) S.lagSamps.shift();
  const sorted = S.lagSamps.slice().sort((a, b) => a - b);
  const lag = sorted[(sorted.length - 1) >> 1];    // of two: the faster
  S.loadLag = Math.min(12, Math.max(0.05, lag));
  stSet('pytv.loadLag', S.loadLag.toFixed(3));
  stSet('pytv.lagSamps', JSON.stringify(S.lagSamps.map((x) => +x.toFixed(3))));
  LOG(`load took ${(sec * 1000).toFixed(0)} ms → cue ${cueAhead().toFixed(2)} s ahead`);
  // the visit's first load is no measure of the line (a server or disk
  // waking, the connection being set up); neither is a hidden load nor
  // one during a channel change (don't switch quality mid-switch)
  const first = S.loads++ === 0;
  if (sec > 4 && !first && allowDown) slowLine(`a load took ${sec.toFixed(1)} s`, false);
}

// muted: until the first tap, and a hidden step-up probe until it takes
// over – an iPhone pauses the picture on screen when another element
// starts playing with sound
const wantMuted = (v) => S.muted || S.userMute || !!v._probe;
function arm(v, ch, idx, pos, retry = 0, quiet = false) {
  const id = (v._armId = (v._armId || 0) + 1);
  v._probe = quiet;
  // a start-fix re-cue (checkSync) is not fixed again; any other fresh
  // cue – a new clip, a loop, a revisit – may be (retries keep the mark)
  if (!retry) { v._refix = !!v._fixPending; v._fixPending = false; }
  let t0 = wallNow();
  clearTimeout(v._timer);
  clearTimeout(v._stuckT);
  v._state = 'cueing';
  v.pause();
  v.playbackRate = S.rateBase;
  v._glideEnd = null;                  // a glide (the trim) ends with the cue
  v._idleAt = null;
  const prevUrl = v.dataset.url || '';
  load(v, ch, idx, pos);
  if (v._feed) v._feed.rest(false);
  const armUrl = v.dataset.url || '';
  if (armUrl !== prevUrl) retry = 0;    // a new file/quality is a fresh load, not a seek
  const open = armUrl === prevUrl && v.readyState > 0;   // this file is open already: only a seek
  // a load that fails or never answers: dropped and made afresh, not
  // waited on for ever (enforce cues it again); *any*: a failure after the
  // cue too (armed, playing), not only while loading
  const stuck = (why, any = false) => {
    if (v._armId !== id || (!any && v._state !== 'cueing') || v._state === 'idle') return;
    LOG(`${v.id} ${why} → load again (ready ${v.readyState} net ${v.networkState} ${v.paused ? 'paused' : 'playing'} ` +
        `page ${document.visibilityState})`);
    stop(v);
    v.dataset.url = '';                  // the next load sets src again: a new request
  };
  // "no answer" is no data for STUCK s – a long clip's index still
  // arriving on a slow line is an answer, and is waited for
  v._prog = 0;
  const noAnswer = () => {
    if (v._armId !== id || v._state !== 'cueing') return;
    if (performance.now() - v._prog < STUCK * 1000) { v._stuckT = setTimeout(noAnswer, 1000); return; }
    stuck('no answer');
  };
  v._stuckT = setTimeout(noAnswer, Math.max(STUCK, S.loadLag * 3) * 1000);
  // asked once more if it's silent; not again if a line this slow
  // answers late twice running (each ask would start it over)
  // answers late twice running (each ask would start it over), nor
  // after two silent asks in a row (no line: STUCK's slower pace)
  if (!retry && v.readyState === 0 && (S.lateAnswers || 0) < 2 && (S.silentAsks || 0) < 2) {
    const asked = wallNow(), wait = S.loads ? Math.max(SILENT, S.loadLag * 3) : Math.max(SILENT_FIRST, S.loadLag * 2);
    v.addEventListener('loadedmetadata', () => {
      if (v._armId !== id) return;
      S.silentAsks = 0;
      S.lateAnswers = wallNow() - asked > wait ? (S.lateAnswers || 0) + 1 : 0;
    }, { once: true });
    setTimeout(() => {
      if (v._armId !== id || v._state !== 'cueing' || v._prog || v.readyState > 0) return;
      S.silentAsks = (S.silentAsks || 0) + 1;
      stuck(`no answer at all in ${wait.toFixed(1)} s`);
    }, wait * 1000);
  }
  v.onerror = () => {
    // only this cue's own file: a late error from the one before is not
    // this clip's (it would be marked no-HLS, or cued again, for nothing)
    if (v._armId !== id || (v.dataset.url || '') !== armUrl) return;
    if (armUrl.startsWith('/hls/')) {    // no playlist (an original): this clip whole from now on
      S.noHls.add(chanOf(ch).files[idx]);
      LOG(`${v.id} no HLS for this clip → whole file`);
    }
    setTimeout(() => stuck('load failed', true), 1000);
  };
  // on screen, still loading after 3 s: the line can't carry this size –
  // a lighter one now (enforce cues it), not after the load gives up
  if (S.qAuto && v === active) {
    const q = S.q;
    setTimeout(() => {
      if (v._armId !== id || v._state !== 'cueing' || v !== active || S.q !== q) return;
      slowLine('slow to load', false);
      if (S.q !== q) stop(v);
    }, ((S.loads ? SLOW_LOAD : SLOW_FIRST) + indexSecs(clipSecs(ch, idx))) * 1000);   // + its index
  }

  // ready to fire: 'canplay' itself (Firefox sends it while readyState
  // still reads 2), readyState 3+, or the current frame there and the
  // browser done loading (a paused Firefox element gets no further)
  const fire = (canplay) => {
    if (v._armId !== id) return;
    const ready = canplay === true || v.readyState >= 3 ||
      (v.readyState >= 2 && v.networkState === v.NETWORK_IDLE && !v.seeking);
    if (!ready) {                    // whichever comes first ('suspend': done loading)
      const on = (e) => {
        v.removeEventListener('canplay', on);
        v.removeEventListener('suspend', on);
        fire(e.type === 'canplay');
      };
      v.addEventListener('canplay', on);
      v.addEventListener('suspend', on);
      return;
    }
    const chan = chanOf(ch);
    const now = wallNow();
    // a retry re-cues in the element already open and warmed: that is a seek;
    // a hidden upgrade probe is no measure of a channel start either
    const whole = S.q === 'source' && !v._feed && !(v.dataset.url || '').startsWith('/hls/');
    // (nor is a file still open from before, back on its channel: 0.07 s
    // "learned" there made the next real loads late, one after another)
    if (!retry && !quiet && !open) learnLag(now - t0, whole ? clipSecs(ch, idx) : 0, v === active && S.phase === 'normal');
    const [i, o] = locate(chan, now, effRef());
    // wall time when the channel timeline reaches (entry idx, pos)
    const T = chan.total_us;
    let d = (chan.start_us[idx] + Math.round(pos * 1e6) - chan.start_us[i] - o) % T;
    if (d < 0) d += T;
    if (d > T / 2) d -= T;
    const lead = v._lead ?? S.playLead;
    const fireAt = now + d / 1e6 - lead;
    const wait = fireAt - wallNow();
    // missed it: never started behind (every screen shows the same moment
    // – static or "tuning" a little longer is better than a picture late);
    // cued again further ahead, at the moment due by then
    if (wait < 0.004) {
      if (retry < 3 && i === idx) {
        // open element: a re-cue is a seek, not a fresh load – aim just far
        // enough ahead (a retry's measured time tells a slow line), but not
        // minutes into the future (nor less than this device's usual cue)
        const ahead = Math.min(Math.max(4, cueAhead()),
          Math.max(CUE_AHEAD, (retry ? now - t0 : 0) + lead + 0.1));
        LOG(`arm ${v.id}: late by ${(-wait * 1000).toFixed(0)} ms, re-cue`);
        return arm(v, ch, idx, o / 1e6 + ahead, retry + 1, quiet);
      }
      // still late, or the schedule moved on to another clip: nothing
      // shown from the wrong moment – enforce (or the change-over) cues
      // the clip at the position due now
      LOG(`arm ${v.id}: late by ${(-wait * 1000).toFixed(0)} ms${i === idx ? ` after ${retry} re-cues` : ', clip over'} → stop`);
      stop(v);
      return;
    }
    v._state = 'armed';
    LOG(`arm ${v.id} ${keyOf(ch, idx)} @${pos.toFixed(3)} fires in ${(wait * 1000).toFixed(0)} ms`);
    v._timer = setTimeout(() => {
      if (v._armId !== id) return;
      startPlay(v, id);
    }, Math.max(0, wait * 1000));      // (a few ms late: the rate trim takes them out)
  };

  const cue = () => {
    if (v._armId !== id) return;
    // piece by piece: the pieces at *pos* fetched before the seek (Firefox
    // seeks only into data it has: feed.js goTo)
    if (v._feed && v._feed.sb && !v._feed.has(pos)) {
      v._feed.goTo(pos).then(() => { if (v._armId === id) cue(); });
      return;
    }
    // …and to the place before the warm-up, so it plays from there (else
    // the clip's start is fetched for nothing – whole files too)
    // An iPhone without a tap yet loads nothing for a paused element: that
    // seek never ends – after PRESEEK_S the warm-up play goes first (muted,
    // allowed, and it loads), the seek after it; this visit from then on
    if (!v._warm && !S.noPreSeek && Math.abs(v.currentTime - pos) > 0.25) {
      let went = false;
      const go = () => {
        if (went) return;
        went = true;
        v.removeEventListener('seeked', go);
        clearTimeout(t);
        if (v._armId === id) cue();
      };
      const noSeek = () => {
        if (went || v._armId !== id) return;
        // not an iPhone, and data is coming: only a slow line
        if (!APPLE && performance.now() - v._prog < 1500) { t = setTimeout(noSeek, 500); return; }
        LOG(`${v.id} seek before playing: no answer in ${PRESEEK_S} s → warm-up first`);
        if (APPLE) {
          S.noPreSeek = true;
          stSet('pytv.noPreSeek', '1');   // the next visit: warm-up first at once
        }
        t0 = wallNow();     // the wait for nothing is no load time
        go();
      };
      let t = setTimeout(noSeek, PRESEEK_S * 1000);
      v.addEventListener('seeked', go);
      v.currentTime = pos;
      return;
    }
    if (!v._warm) {
      // An element's first play() is much slower (audio renderer set-up),
      // so warm it up once, muted and hidden, before the real cue.
      v._warm = true;
      v.muted = true;
      const p = v.play();
      let over = false;
      const done = () => {
        // cued again meanwhile (a quick channel change): that cue has the
        // element now – it is not paused or muted from here
        if (over || v._armId !== id) return;
        over = true;
        v.pause();
        v.muted = wantMuted(v);
        setTimeout(cue, 0);
      };
      // refused (an iPhone's Low Power Mode, or no muted autoplay): no
      // play before a tap – a seek after it never answers either (the
      // element loads nothing), and the reloads loop on "tuning" for ever.
      // The start screen instead: the tap (soundOn) starts it all again
      const refused = () => {
        if (over || v._armId !== id) return;
        over = true;
        v._warm = false;
        LOG(`${v.id} warm-up play refused → tap to start`);
        needTap();
      };
      if (p) {
        p.then(() => setTimeout(done, 120),
          (e) => (e && e.name === 'NotAllowedError' ? refused() : done()));
      } else done();
      // a play() that never settles (an iPhone) holds up nothing – unless
      // it never began (paused again: refused without a word)
      setTimeout(() => (v.paused && v.readyState < 3 ? refused() : done()), 2000);
      return;
    }
    if (Math.abs(v.currentTime - pos) < 0.0005 && !v.seeking) return fire();
    v.addEventListener('seeked', fire, { once: true });
    // An iPhone's HLS: after a first seek that went unanswered (the warm-up
    // went first), the next seek can hang too – 5 to 20 s, data still
    // arriving (so no 'no answer'), until the 'slow to load' drop to a
    // smaller size, which only works because it is a fresh load.  So: no
    // answer in SEEK_STUCK s – this source loaded afresh at the same size
    // (enforce cues it), once per source; after that the usual waits
    const url = v.dataset.url || '';
    clearTimeout(v._seekT);
    const seekWait = Math.max(SEEK_STUCK, S.loadLag * 2);
    const noSeek = () => {
      if (v._armId !== id || v._state !== 'cueing' || !v.seeking || v._seekFresh === url) return;
      // (only an iPhone's HLS hangs with data coming; elsewhere that is a
      // slow line, and loading afresh would start it all over)
      if (!url.startsWith('/hls/') && performance.now() - v._prog < 1500) { v._seekT = setTimeout(noSeek, 500); return; }
      v._seekFresh = url;
      stuck(`seek: no answer in ${seekWait.toFixed(1)} s`);
    };
    v._seekT = setTimeout(noSeek, seekWait * 1000);
    v.currentTime = pos;
  };
  // the playlist begins at the place (S.hlsStart): played at once, muted
  // and hidden (the warm-up; an iPhone loads for a play, not always for a
  // paused element), paused there, fired when the schedule reaches it
  const begin = () => {
    const at = v._startAt;
    v._startAt = null;
    v._warm = true;
    v.muted = true;
    let over = false;
    const mine = () => !over && v._armId === id;
    const done = () => {
      if (!mine()) return;
      over = true;
      clearTimeout(v._seekT);
      v.pause();
      v.muted = wantMuted(v);
      setTimeout(() => {
        if (v._armId !== id) return;
        if (Math.abs(v.currentTime - at) < 3) {
          S.startFails = 0;
          pos = v.currentTime;           // fired from where it stands: no seek
          LOG(`${v.id} began at ${pos.toFixed(2)} (asked ${at.toFixed(2)})`);
          return fire();
        }
        S.hlsStart = false;
        LOG(`${v.id} began at ${v.currentTime.toFixed(2)}, not ${at.toFixed(2)} → seeks from now on`);
        cue();
      }, 0);
    };
    const refused = () => {
      if (!mine()) return;
      over = true;
      v._warm = false;
      LOG(`${v.id} first play refused → tap to start`);
      needTap();
    };
    const wait = Math.max(SILENT, S.loadLag * 3) * 1000, asked = performance.now();
    const check = () => {
      if (!mine()) return;
      if (v.readyState >= 3 && !v.paused) return done();    // it plays: a play() that never settled
      if (v.paused && v.readyState < 3) return refused();   // stopped without a word
      const waited = performance.now() - asked;
      // nothing at all: the silent wait above; a slow line, data coming: longer
      if (v.readyState === 0 || (waited < 2 * wait && performance.now() - v._prog < 1000)) {
        v._seekT = setTimeout(check, 500);
        return;
      }
      if (++S.startFails >= 2) S.hlsStart = false;
      stuck(`begin at ${at.toFixed(1)}: no answer in ${(waited / 1000).toFixed(1)} s`);
    };
    clearTimeout(v._seekT);
    v._seekT = setTimeout(check, wait);
    const p = v.play();
    if (p) p.then(() => setTimeout(done, 120), (e) => { if (e && e.name === 'NotAllowedError') refused(); });
  };
  if (v._startAt != null) begin();
  else if (v.readyState === 0) v.addEventListener('loadedmetadata', cue, { once: true });
  else cue();
}

function startPlay(v, id) {
  if (v._armId !== id || !S.started) return;
  v._state = 'playing';
  v._seekFresh = null;                 // it played: a later hung seek may be loaded afresh again
  v._startWall = wallNow();
  v._calib = [];
  S.errEma = null;
  S.settleUntil = wallNow() + 1.0;
  v.muted = wantMuted(v);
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
// playing, not paused, but the picture hasn't moved for FROZEN s (a range
// request hung on a flaky line, the browser waiting for ever): loaded
// afresh – a new request – and a lighter copy from then on (auto)
const FROZEN = 8;
function frozenCheck(v, t) {
  if (v._ctId !== v._armId || v.currentTime !== v._ctSeen) {
    v._ctId = v._armId; v._ctSeen = v.currentTime; v._ctAt = t;
    return;
  }
  if (t - v._ctAt < FROZEN || t - v._startWall < FROZEN) return;
  LOG(`${v.id} frozen ${(t - v._ctAt).toFixed(0)} s at ${v.currentTime.toFixed(1)} (readyState ${v.readyState}) → load again`);
  v._ctId = null;
  stop(v);
  if (v._feed) dropFeed(v);
  v.dataset.url = '';                  // the next load: a new request
  slowLine('frozen', true);
}

// ── a web page channel (movies/pytv.json pages): live, not on the schedule ──
// The page loads in an iframe hidden behind the static burst; the burst
// ends once it has loaded (or after STATIC_MAX, as for a video).  One page
// at a time: leaving the channel removes it (its connections close – a
// stream's viewer slot is freed).  Behind glass: sandboxed (its scripts
// run; it can't open windows, send forms, move this page or go full
// screen), sound allowed as if clicked, no other permissions (camera,
// microphone, location …), a pane
// over it that takes every tap, click and scroll, and focus never left in
// it (its own scripts can't take the keys) – keys and taps stay the player's.
const pageEl = $('page');
const PAGE_SETTLE = 0.4;      // s after "load": its first picture is drawn
let pageFrame = null, pageUrl = null, pageLoadedAt = 0;
function pageLoad(chan) {
  if (pageFrame && pageUrl === chan.page.url) return;
  pageDrop();
  const f = document.createElement('iframe');
  f.setAttribute('sandbox', 'allow-scripts allow-same-origin');
  // sound as if clicked: the player's own permission to play (the viewer's
  // tap on the start screen, or a kiosk's) is handed on to the page, so its
  // videos and Web Audio start with sound without a click of their own
  f.setAttribute('allow', "autoplay *; fullscreen 'none'; camera 'none'; microphone 'none'; " +
    "geolocation 'none'; clipboard-read 'none'; clipboard-write 'none'; display-capture 'none'; " +
    "payment 'none'; usb 'none'; serial 'none'; bluetooth 'none'; midi 'none'");
  f.referrerPolicy = 'no-referrer';
  f.tabIndex = -1;
  f.setAttribute('aria-hidden', 'true');
  f.inert = true;                            // not focusable, not in reach of keys
  f.title = chan.page.name || 'web page';
  f.onload = () => { if (f === pageFrame && f.src !== 'about:blank' && !pageLoadedAt) pageLoadedAt = wallNow(); };
  f.src = chan.page.url;
  pageFrame = f; pageUrl = chan.page.url; pageLoadedAt = 0;
  const glass = document.createElement('div');
  glass.className = 'glass';
  glass.addEventListener('contextmenu', (e) => e.preventDefault());
  pageEl.replaceChildren(f, glass);
  LOG(`page: ${chan.page.url}`);
}
// the keys stay the player's: focus that went into the page comes back
function pageGuard() {
  if (pageFrame && document.activeElement === pageFrame) {
    pageFrame.blur();
    window.focus();
    document.body.focus?.();
  }
}
addEventListener('blur', () => setTimeout(pageGuard, 0));
setInterval(pageGuard, 250);
// the viewer's first tap or key (sound allowed from now on): the page starts
// again, so what it plays starts with sound – as if it had been clicked
// (it stays on screen meanwhile)
function pageSoundOn() {
  if (!pageFrame) return;
  pageFrame.src = pageUrl;
  LOG('page: again, with sound');
}
const pageReady = () => !!pageFrame && pageLoadedAt > 0 && wallNow() - pageLoadedAt >= PAGE_SETTLE;
function pageDrop() {
  if (!pageFrame) return;
  pageFrame.onload = null;
  pageFrame.src = 'about:blank';             // its connections close now
  pageEl.replaceChildren();
  pageEl.classList.remove('on');
  pageFrame = pageUrl = null;
  pageLoadedAt = 0;
}

// One picture, one sound: the hidden player may play only the clip due now
// (a step-up probe, muted) or the one due in a moment (the next clip, cued
// to start on time).  Anything else – a cue left from another channel, a
// clip the schedule has moved past (a change that ended a clip later than
// it was cued for) – is stopped: else two videos play at once.
const NEXT_GRACE = 1.5;     // s: a cued next clip may start this much early
function oneAtATime(chan, t) {
  const v = standby;
  if (v._state === 'idle') return;
  let ok = false;
  if (!chan.page && !chan.guide) {
    const key = v.dataset.key || '';
    ok = key === keyOf(S.ch, locate(chan, t, effRef())[0]) ||
      (v._state !== 'playing' && key.split(':')[0] === String(S.ch)) ||   // cued, this channel: waits
      key === keyOf(S.ch, locate(chan, t + NEXT_GRACE, effRef())[0]);
  }
  if (ok) return;
  LOG(`${v.id} ${v.dataset.key || '?'} ${v._state} on channel ${S.ch}: not this channel's clip now → stopped`);
  stop(v);
}

function enforce(t) {
  const chan = chanOf(S.ch);
  if (!chan || !S.started) return;
  oneAtATime(chan, t);
  if (chan.page) {                            // a web page: no video
    if (active._state !== 'idle') stop(active);
    if (standby._state !== 'idle') stop(standby);
    hidePause();
    pageLoad(chan);                           // (a reload, a new address: load it)
    pageEl.classList.toggle('on', pageReady());
    return;
  }
  if (pageFrame) pageDrop();
  if (chan.guide) {                           // the guide: no video (drawGuide)
    if (active._state !== 'idle') stop(active);
    if (standby._state !== 'idle') stop(standby);
    hidePause();
    return;
  }
  const [idx, offUs] = locate(chan, t, effRef());

  if (chan.files[idx] === null) {             // a card between videos
    // the clip before it ran late (a stall): it plays out into the card's
    // time, if it ends in time for the next clip – the card is shorter
    const prev = keyOf(S.ch, (idx - 1 + chan.files.length) % chan.files.length);
    const rest = (active.duration - active.currentTime) / (active.playbackRate || 1);
    if (active._state === 'playing' && active.dataset.key === prev && !active.ended &&
        rest < (chan.durations_us[idx] - offUs) / 1e6 - 0.5) {
      armNext(chan, idx);
      return;
    }
    showPause(chan, idx, offUs);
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
      const ahead = firstAhead();
      if ((chan.durations_us[idx] - offUs) / 1e6 > ahead + 0.5) arm(active, S.ch, idx, offUs / 1e6 + ahead);
    }
  }
  if (active._state === 'playing') {
    if (active.readyState >= 2) active.classList.add('on');
    if (active.ended || (active.paused && !active.seeking)) {
      // the step-up probe playing this clip (the browser paused the one on
      // screen for it): it takes over, the picture isn't cued again
      if (standby._probe && standby._state === 'playing' && standby.dataset.key === key &&
          !standby.paused && standby.readyState >= 2) takeOver('the other paused');
      else arm(active, S.ch, idx, offUs / 1e6 + cueAhead());  // stalled → re-cue
    } else {
      frozenCheck(active, t);
      audioCheck(active, t);
    }
  }
  const left = (chan.durations_us[idx] - offUs) / 1e6;
  if (active._state === 'cueing') return;   // let the clip on screen load first
  // the next clip cued in time for its index too (a long one: earlier)
  const j = nextReal(chan, idx, +1);
  if (left < Math.max(6, cueAhead() + 2 + indexSecs(chan.durations_us[j] / 1e6))) armNext(chan, idx);
  else upgrade(chan, idx, offUs, left);
}

/** Another size in the clip that is playing – a step up, or a smaller one
 * for a slow computer: the hidden player cues this clip's copy of that size
 * a few seconds ahead, on schedule; once it plays it takes over (the picture
 * changes, nothing stops), with time enough left.  (A slow line waits for
 * the next clip.) */
// the step-up probe (hidden, muted, on schedule) becomes the picture:
// its sound on, its start not measured again (a muted start says nothing
// of this device's start-up delay, and a re-cue now would be the hitch
// the step-up avoids)
function takeOver(why) {
  const v = standby;
  v._probe = false;
  v.muted = wantMuted(v);
  v._calib = null;
  v._refix = true;
  v.classList.add('on');                          // no blank frame between
  swap();
  S.upNow = null;
  LOG(`picture → ${S.q} mid-clip (${why})`);
}
// s ahead the bigger copy is cued: this browser's usual load, a bit more
// for its size; UP_SETTLE: how long it then plays hidden before it is looked at
const upAhead = () => Math.max(1.5, cueAhead() * 1.3), UP_SETTLE = 0.5;
function upgrade(chan, idx, offUs, left) {
  // piece by piece: the feed changes size by itself (or at the next clip)
  if (active._feed) { S.upNow = null; return; }
  const url = clipUrl(chan.files[idx]);
  if (!S.upNow || S.upNow !== S.q || active._state !== 'playing' || active.dataset.url === url) {
    if (active.dataset.url === url) S.upNow = null;     // done (or it was this already)
    return;
  }
  const key = keyOf(S.ch, idx);
  if (standby.dataset.key === key && standby._state === 'playing') {
    // its start settled first (UP_SETTLE, hidden and muted), then it takes
    // over only on schedule – off by more: cued again, still hidden
    if (standby.readyState < 2 || wallNow() - standby._startWall < UP_SETTLE) return;
    const err = standby.currentTime - offUs / 1e6;
    if (Math.abs(err) > START_FIX) {
      // that far into it, at rate 1: the error is its start-up delay – the
      // next try allows for it (else it misses again by as much: an
      // iPhone's probe, its first real start, ~0.1–0.25 s late twice over)
      const lead = standby._lead ?? S.playLead;
      standby._lead = Math.min(LEAD_MAX, Math.max(0, lead - err));
      LOG(`${standby.id} step-up ${(err * 1000).toFixed(0)} ms off → cued again, lead ${(standby._lead * 1000).toFixed(0)} ms`);
      stop(standby);
      return;
    }
    takeOver(`${((standby.currentTime - active.currentTime) * 1000).toFixed(0)} ms`);
    return;
  }
  const ahead = upAhead();
  if (standby._state !== 'idle' || left < ahead + 4 || wallNow() - active._startWall < 2) return;
  if (++S.upTries > 2) { S.upNow = null; return; }       // it won't load: the next clip, then
  arm(standby, S.ch, idx, offUs / 1e6 + ahead, 0, true);
  S.upAt = wallNow() + ahead + UP_SETTLE;   // it plays then, hidden, and takes over (the i panel)
}

/** How far behind the clip may run, when a card follows it – the
 * card's own time, less a second (the next clip still starts on time). */
function gapAfter(chan, idx) {
  const j = (idx + 1) % chan.files.length;
  return chan.files[j] === null ? Math.min(GAP_MAX, chan.durations_us[j] / 1e6 - 1) : 0;
}
const GAP_MAX = 10;       // s: the most a clip runs into the card after it

/** Cue the next real clip so it starts exactly at its scheduled time. */
function armNext(chan, idx) {
  const j = nextReal(chan, idx, +1);
  const key = keyOf(S.ch, j);
  if (chan.files[j] === null) return;                 // no videos at all: a hold card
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
const LEAD_MAX = 1.0;    // s: the most play() is started ahead of its moment
const START_FIX = 0.1;   // s: a start this far off is cued again , not trimmed
/*
 * Keeping in step: playing
 * matters most, and it drifts into step – it re-cues (a pause and a seek, a
 * visible hitch on a slow device) only when a second or more off, and
 * otherwise trims the rate, rarely (each change can make a phone's sound or
 * picture skip) and in small fixed steps, 1 % at most while well off, 0.5 %
 * near – as a glide (below): held only as long as the error takes to use
 * up, so it lands on time instead of overshooting.
 */
const SYNC = { recue: 1.0, dead: 0.015, fast: 0.02, far: 0.03, every: 2, step: 0.001 };

/*
 * The trim, a glide: a trim (in its fixed 0.1 % steps) held for just as
 * long as the error takes to use up at that trim, then straight back to the
 * base rate – ending one isn't held back by the 2 s between changes.  A
 * trim held for the 2 s instead went past: a start's 2 % for 30 ms of error
 * landed 10–15 ms on the other side.  The steps stay coarse (a few distinct
 * rates); the glide's length is what's fine – so the error it is planned on
 * must be good: the start's median (audioCheck), or 40 checks in a row out
 * of step (a jump: the average has caught up with it).
 * The base rate cancels this device's drift (its sound clock against the
 * system clock, ~0.01–0.1 %): learned from how the error moves at the base
 * rate between glides (10 s or more of one clip), ±0.2 % at most, in
 * 0.01 % steps – so it wanders out of step less often, and less far.
 */
const BASE_MAX = 0.002;
const BASE_STEP = 0.0001;
const BASE_LEARN = 10;   // s at the base rate before its drift is read
const GLIDE_SAMPLES = 40;  // checks out of step before a glide is planned (the average settled)
function glide(v, t, e, lim, gain) {
  if (v._glideEnd != null) {
    const trim = S.rateBase - v.playbackRate;         // + = slowed: it was ahead
    if (t < v._glideEnd && e * trim > 0) return;      // error left, on the same side
    v._glideEnd = null;
    v.playbackRate = S.rateBase;
    v._rateAt = t;
    v._idleAt = t;
    v._idleErr = e;
    return;
  }
  // planned only on an error that has settled: the average lags a jump
  // (0.92 a check: after 15 checks it has 70 % of it, after 40, 96 %)
  v._out = Math.abs(e) > SYNC.dead ? (v._out || 0) + 1 : 0;
  if (!v._out || t - (v._rateAt || 0) < SYNC.every) return;
  if (v._out < GLIDE_SAMPLES && !S.errSeeded) return;
  S.errSeeded = false;
  // drift: the error crept out of the band (just past it); a jump (another
  // clip, a hitch) says nothing about the clock
  if (v._idleAt != null && t - v._idleAt >= BASE_LEARN && Math.abs(e) <= 1.5 * SYNC.dead) {
    const d = (e - v._idleErr) / (t - v._idleAt);     // how fast it drifted ahead
    const b = Math.round((S.rateBase - d - 1) / BASE_STEP) * BASE_STEP;
    S.rateBase = 1 + Math.max(-BASE_MAX, Math.min(BASE_MAX, b));
  }
  v._idleAt = null;
  let trim = Math.max(-lim, Math.min(lim, e * gain));
  trim = Math.sign(e) * Math.max(SYNC.step, Math.round(Math.abs(trim) / SYNC.step) * SYNC.step);
  v.playbackRate = S.rateBase - trim;
  v._rateAt = t;
  v._glideEnd = t + Math.abs(e / trim);
  if (S.debug) LOG(`glide ${(trim * 100).toFixed(1)} % for ${Math.abs(e / trim).toFixed(2)} s ` +
                   `(${(e * 1000).toFixed(1)} ms off), base ${S.rateBase.toFixed(4)}`);
}
function audioCheck(v, t) {
  if (v.seeking || v.readyState < 3) return;
  const [ch, idx] = v.dataset.key.split(':').map(Number);
  if (ch !== S.ch) return;
  const chan = chanOf(ch);
  if (!chan) return;                   // a channel gone with new settings
  const [i2, offUs] = locate(chan, t, effRef());
  if (i2 !== idx) return;
  const err = v.currentTime - offUs / 1e6;   // + = ahead
  const since = t - v._startWall;
  if (S.debug) S.audioLog.push([t, err, t < S.settleUntil]);

  if (v._calib) {
    if (since > 0.3) v._calib.push(err);
    if (since > 0.9) {
      const xs = v._calib.sort((a, b) => a - b);
      const med = xs[xs.length >> 1] || 0;
      v._calib = null;
      // the error from here on starts from this median (0.3–0.9 s of it),
      // not one jittery currentTime: the first trim is planned on it
      if (xs.length) { S.errEma = med; S.errSeeded = true; }
      // the page's first start late: the sound output waking (half a
      // second in Chromium) – a one-off, not this device's start-up delay:
      // re-cued below, nothing learned (or the next, warm start is that
      // early).  Early is learned: a lead remembered from before, too big
      const first = !S.startsMeasured++;
      // learn the start-up delay – a big one too (a viewer far from the
      // server: play() can take half a second to get going), else every
      // start is that late again
      // (Safari: no sound to wake – its first start is its usual one)
      const learn = Math.abs(med) < 1.0 && !(first && med < -START_FIX && !APPLE);
      if (learn) {
        const lead = v._lead ?? S.playLead;
        v._lead = Math.min(LEAD_MAX, Math.max(0, lead - 0.6 * med));
        S.playLead = Math.min(LEAD_MAX, Math.max(0, S.playLead - 0.3 * med));
        stSet('pytv.playLead', S.playLead.toFixed(4));
      }
      LOG(`start error ${(med * 1000).toFixed(1)} ms → ${v.id} lead ${((v._lead ?? S.playLead) * 1000).toFixed(1)} ms`);
      // play() took much longer (or shorter) to get going than allowed for
      // – a first start, a slow phone: not left to the rate for half a
      // minute (a different moment from the other screens, the pitch
      // off), cued again now with the lead just learned – once a start
      if (Math.abs(med) > START_FIX && !v._refix) {
        LOG(`${v.id} started ${(med * 1000).toFixed(0)} ms off → re-cue`);
        // a seek in the element already open: as a retry (no load time to
        // learn – a fresh cue would learn the seek's few ms as the line's),
        // marked as fixed by hand (a retry keeps the mark: not fixed again)
        // – unless nothing was learned (the first start's one-off): the
        // next start, with a lead learned, may be cued again once more
        v._refix = learn;
        arm(v, ch, idx, offUs / 1e6 + cueAhead(), 1);
        return;
      }
    }
    if (since < 0.9) return;
  }
  // behind with a card coming: no jump – it plays on (nothing skipped),
  // catches up by the rate and plays out into the card (enforce)
  if (Math.abs(err) > Math.max(SYNC.recue, err < 0 ? gapAfter(chan, idx) : 0)) {
    LOG(`off by ${(err * 1000).toFixed(1)} ms → re-cue`);
    arm(v, ch, idx, offUs / 1e6 + cueAhead());
    return;
  }
  if (S.errEma === null) S.errSeeded = false;
  S.errEma = S.errEma === null ? err : 0.92 * S.errEma + 0.08 * err;
  const e = S.errEma;
  // just after a start, close any leftover start error quickly (≤2 %,
  // ~1/3 semitone for <1 s) rather than letting it echo for seconds
  const lim = since < 3 && Math.abs(e) > 0.006 ? SYNC.fast : Math.abs(e) > 0.1 ? SYNC.far : MAX_TRIM;
  const gain = since < 3 ? 1.5 : 0.5;
  glide(v, t, e, lim, gain);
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
// past its burst (a slow load: a phone): half the frames – the load needs the CPU
const drawStatic = () => fxStatic.frame(performance.now(), wallNow() > S.staticEnd + 1 ? 15 : 0);

let actx = null, hiss = null;
function initAudio() {
  if (actx) return actx;
  actx = new (window.AudioContext || window.webkitAudioContext)();
  hiss = window.PyStatic.hiss(actx);
  return actx;
}

// the static's hiss at the viewer's volume (nothing while muted)
const hissLook = () => { const k = S.muted || S.userMute ? 0 : S.volume;
  return { ...S.look, hiss: (S.look.hiss || 0) * k, hum: (S.look.hum || 0) * k }; };
// volume and mute, on everything that sounds: the videos, a card's sound,
// the static's hiss.  (An iPhone ignores a page's volume – its own buttons
// set it – mute works there too.)
function applySound() {
  vids.forEach((v) => { v.muted = wantMuted(v); v.volume = S.volume * (S.loud || 1); });
  cardAudio.muted = S.muted || S.userMute;
  if (cardAudio.src && !cardAudio.paused) {
    const tpl = cardAudio._tpl;
    cardAudio.volume = Math.max(0, Math.min(1, tpl ? tpl.volume ?? 0.8 : 0.8)) * S.volume;
  }
  if (hiss && S.phase === 'static' && !S.tune) hiss.on(hissLook());   // a tune-in: its own each frame
}
function setVolume(v) {
  S.volume = Math.round(Math.max(0, Math.min(1, v)) * 100) / 100;
  S.userMute = false;                 // turning it up (or down) brings the sound back, as on a TV
  stSet('pytv.volume', String(S.volume));
  stSet('pytv.mute', '0');
  applySound();
  toast(`Volume ${Math.round(S.volume * 100)} %`);
}
function setMute(on) {
  S.userMute = on == null ? !S.userMute : !!on;
  stSet('pytv.mute', S.userMute ? '1' : '0');
  applySound();
  toast(S.userMute ? 'Sound off' : `Sound on · ${Math.round(S.volume * 100)} %`);
}

// how long a change took, as the viewer sees it: from the key to the picture
// clean on screen (a card, a page, the guide: to that) – the info panel
function changeSeen(t) {
  if (!S.changeAt) return;
  const c = chanOf(S.ch);
  if (c?.guide || (c?.page ? pageReady() : $('pause').classList.contains('on') ||
      live(active) && active.classList.contains('on'))) {
    S.changeSec = t - S.changeAt;
    S.changeAt = 0;
    LOG(`change took ${S.changeSec.toFixed(2)} s`);
  }
}
function beginStatic(dest) {
  const t = wallNow();
  S.changeAt = t;
  S.phase = 'static';
  S.nextCh = dest;
  S.look = lookFor(dest);
  S.staticEnd = t + S.look.sec;
  S.overlayUntil = t + S.sched.overlay_duration;
  if (tuneBegin(dest, t)) return;
  tuneClear();
  stop(active);
  stop(standby);
  hidePause();
  cv.classList.add('on');                 // shown first: it is sized to the screen
  fxStatic.start(S.look);
  if (hiss) hiss.on(hissLook());
  // cue the destination to start exactly when the burst ends – or, where
  // loading takes longer than the burst (a phone), as soon as it can be
  // ready; the static runs on until then
  const chan = chanOf(dest);
  if (chan && chan.page) pageLoad(chan);     // loads hidden behind the burst
  else pageDrop();
  if (chan && !chan.page) {
    const [idx, offUs] = locate(chan, Math.max(S.staticEnd, t + firstAhead()), effRef());
    if (chan.files[idx] !== null) arm(standby, dest, idx, offUs / 1e6);
  }
}

function finishStatic() {
  const tuned = !!S.tune;
  if (tuned) S.loud = S.tune.m.loud;   // this change's loudness, kept
  tuneClear();
  S.ch = S.nextCh;
  S.phase = 'normal';
  S.titleAt = wallNow();             // its title, if it has one
  showChInUrl();
  if (tuned) applySound();
  if (hiss) hiss.off(S.look);
  fxStatic.end(() => { if (S.phase === 'normal') cv.classList.remove('on'); });
}

// ── tuning in, as a broadcast receiver does (web/tuning.js, tuning_model.py) ──
// The channel left plays on into the snow – its picture rolling, its sound
// sinking into the hiss – while the next is cued in the other video, on
// schedule, for when the tuner reaches it; it comes through the snow, its
// sound a little before its picture, colour last.  Every change its own
// small variations.  The local player does the same (app.py).  ?tune=0: off.
const HURRY = 0.6;          // a late arrival's approach: this much of its fade (tuning.js hurry)
const TUNE_ON = new URLSearchParams(location.search).get('tune') !== '0';
// an iPhone: a page can't set a video's volume (its own buttons do) – the
// sounds are cut where they cross half way instead of faded
const VOL_OK = (() => {
  try { const a = document.createElement('audio'); a.volume = 0.5; return Math.abs(a.volume - 0.5) < 0.01; } catch (e) { return false; }
})();
// (*on*: heard from this much of *k* – the new channel's a little later, so it
// doesn't stand at full level in the snow)
function setVol(v, vol, k, on = 0.5) {
  vol = Math.max(0, Math.min(1, vol));
  if (VOL_OK) { v.volume = vol; v.muted = wantMuted(v); } else v.muted = wantMuted(v) || vol < on * k;
}
const live = (v) => v && v._state === 'playing' && v.readyState >= 2 && !v.paused;

function tuneBegin(dest, t) {
  const look = S.look, chan = chanOf(dest);
  if (!TUNE_ON || look.type !== 'static' || !window.PyTune || !chan || chan.page || chan.guide) return false;
  const m = new window.PyTune.TuneIn(look.standard || '', look.sec, look.audio_fade ?? 0.5);
  const first = m.firstAfter();
  // where the next one will be: a video, not a card (a card: no tune-in)
  if (chan.files[locate(chan, t + m.t_arrive + first, effRef())[0]] === null) return false;
  const T = S.tune;
  let t0 = t, old = null, oldCard = false;
  if (T) {
    // a change during a change: the station heard most is the one left,
    // from as far gone as it is
    const s = T.s, newOn = live(T.nw) && s.new_vol >= s.old_vol;
    let level;
    if (newOn) {
      if (T.old && T.old !== T.nw) stop(T.old);
      old = T.nw; level = s.new_vol / Math.max(T.m.loud, 1e-6);
    } else {
      stop(T.nw);
      old = live(T.old) ? T.old : null; oldCard = T.oldCard;
      level = old || oldCard ? s.old_vol : 0;
    }
    let x = 0;
    while (x < m.fade_out * 1.5 && m.at(x).old_vol > level) x += 0.01;
    m._state = null;
    t0 = t - x;
    tuneClear(false);
  } else {
    old = live(active) && active.classList.contains('on') ? active
      : live(standby) && !standby._probe ? standby : null;      // between two clips: the next already playing
    oldCard = !old && $('pause').classList.contains('on');
  }
  if (old === standby) [active, standby] = [standby, active];   // the one left is "active"
  if (!old) stop(active);
  // a phone or tablet: the channel left stops at the key – its last picture
  // fades into the snow – so the next one loads alone, the line and the
  // decoder all its own (and an iPhone can't fade its sound anyway)
  else if (MOBILE) { old.pause(); old.muted = true; }
  // the line is the next one's: the one left plays on from what it has
  if (old && old._feed && (old.paused || old._feed.ahead() > 1.5)) old._feed.rest(true);
  stop(standby);
  if (!oldCard) hidePause();
  pageDrop();
  const nw = standby;
  nw.volume = VOL_OK ? 0 : nw.volume;
  // cued for when the tuner first brings it in (or as soon as it can be:
  // a phone; it then arrives later, still at the schedule's place)
  const arrive = Math.max(t0 + m.t_arrive + Math.max(0, first - 0.05), t + firstAhead());
  const [idx, offUs] = locate(chan, arrive, effRef());
  if (chan.files[idx] !== null) arm(nw, dest, idx, offUs / 1e6);
  S.tune = { m, t0, old, oldCard, nw, dest, first, clean: m.cleanAfter(), oldBase: S.loud || 1,
             s: m.at(t - t0) };
  cv.classList.add('on');
  fxStatic.start(look);
  cv.style.opacity = old || oldCard ? String(S.tune.s.snow) : '1';
  if (hiss) hiss.follow(hissLook(), S.tune.s.hiss);
  return true;
}

// a frame of it: the volumes, the hiss, what is seen and how
function tuneTick(t) {
  const T = S.tune, m = T.m, nw = T.nw, x = t - T.t0;
  // its load dropped (no answer, late, the clip over): made again now –
  // enforce, which would, waits for the change to end (STATIC_MAX)
  if (nw._state === 'idle' && x < m.sec + STATIC_MAX) {
    const chan = chanOf(T.dest);
    const [idx, offUs] = chan ? locate(chan, t + firstAhead(), effRef()) : [0, 0];
    if (chan && chan.files[idx] !== null) {
      LOG(`${nw.id} dropped during the change → cued again`);
      arm(nw, T.dest, idx, offUs / 1e6);
    }
  }
  if (!live(nw) && x > m.t_arrive + T.first - 0.02 && x < m.sec + STATIC_MAX) {
    if (!T.hurried) {                       // late: once it is there, it settles faster
      T.hurried = true;
      m.hurry(Math.max(0.25, m.fade_in * HURRY));
      T.first = m.firstAfter(); T.clean = m.cleanAfter();
    }
    m.t_arrive = x + 0.02 - T.first;        // not there yet: it comes in a moment later
  }
  const s = T.s = m.at(x);
  const k = S.muted || S.userMute ? 0 : S.volume;
  if (T.old) {
    if (!T.old.paused) setVol(T.old, k * T.oldBase * s.old_vol, k);   // (a phone's: stopped at the key)
    if (x > m.fade_out && s.old_vol < 0.002 && (s.new_picture || s.picture < 0.002)) {
      T.old.style.filter = T.old.style.transform = '';
      stop(T.old);                          // gone: no more decoding
      T.old = null;
    }
  }
  if (T.oldCard && s.new_picture) { hidePause(); T.oldCard = false; }
  setVol(nw, k * s.new_vol, k, 0.75 * m.loud);
  if (hiss) hiss.follow(hissLook(), s.hiss);
  const showNew = s.new_picture && live(nw);
  nw.classList.toggle('on', showNew);
  if (T.old) T.old.classList.toggle('on', !s.new_picture);
  const pic = showNew ? nw : (!s.new_picture ? T.old : null);
  const seen = !!pic || (T.oldCard && !s.new_picture);
  cv.style.opacity = seen ? s.snow.toFixed(3) : '1';   // the snow over the picture, as much as it is
  if (pic) {
    // the receiver: colour killer, AGC's brightness, field roll (the
    // blanking between fields shows as the black it slides off), lost line hold
    pic.style.filter = `saturate(${s.chroma.toFixed(3)}) brightness(${s.bright.toFixed(3)})`;
    const dx = s.tear > 0.01 ? ` translateX(${((Math.random() - 0.5) * 6 * s.tear).toFixed(2)}%)` : '';
    pic.style.transform = Math.abs(s.roll) > 0.0005 || dx ? `translateY(${(s.roll * 100).toFixed(2)}%)${dx}` : '';
  }
}

function tuneDone(t) {
  const T = S.tune, m = T.m, s = T.s, x = t - T.t0;
  if (x > m.sec + STATIC_MAX) return true;  // never came: the usual waits from here
  return live(T.nw) && s.new_picture && x >= m.t_arrive + T.clean && s.chroma > 0.9 && Math.abs(s.roll) < 0.003;
}

// its traces gone (*stopOld*: the station left stopped too)
function tuneClear(stopOld = true) {
  const T = S.tune;
  S.tune = null;
  cv.style.opacity = '';
  vids.forEach((v) => { v.style.filter = v.style.transform = ''; });
  if (T && stopOld && T.old && T.old !== T.nw) stop(T.old);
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
  tellCh();
}

// the server's count of who is watching which channel (/status, for the
// setup page's user): told when it changes, a moment after – surfing past
// channels says nothing.  The id is this page's own, new on every load
const PAGE_ID = Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
const chLabel = () => { const c = chanOf(S.ch); return c && c.hidden ? c.label : String(S.ch); };
let tellT = 0;
function tellCh() {
  clearTimeout(tellT);
  tellT = setTimeout(() => {
    fetch(`/api/on?id=${PAGE_ID}&ch=${encodeURIComponent(chLabel())}`, { cache: 'no-store' }).catch(() => {});
  }, 1000);
}

// ── the cards between videos, badge, info ───────────────────────────────
// A card's look is its template (setup page → Cards; the server sends them
// all, and each card's words with what played before and comes next filled
// in).  It fades in from black and out to it, its words placed like the
// title's; {clock} and {countdown} change as it shows; its sound plays in
// step with the schedule.  app.py draws the same.
const CARD_FALLBACK = { name: 'Classic', sec: 3, fade_in: 0, fade_out: 0, bg: '#000000', image: true, fit: 'contain',
                        sound: null, volume: 0.8, texts: [{ text: '', size: 4.2, color: '#fbde15', outline: 6,
                        outline_color: '#000000', box: true, box_color: '#000000', box_alpha: 0.67, pos: 'c', font: null }] };
const cardAudio = new Audio();
cardAudio.preload = 'auto';
function cardTpl(chan, idx) {
  const T = S.sched.card_templates || {};
  return T[chan.cards && chan.cards[idx]] || T.Classic || CARD_FALLBACK;
}
function cardTexts(chan, idx, tpl) {
  if (chan.card_texts && chan.card_texts[idx]) return chan.card_texts[idx];
  // a server from before templates: what cards always said
  return tpl.texts.map(() => chan.up_next === false ? '' :
    `Just played:\n${chan.names[nextReal(chan, idx, -1)]}\n\nComing up next:\n${chan.names[nextReal(chan, idx, +1)]}`);
}
const hhmm2 = (d) => `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
function cardAlpha(t, len, tpl) {
  let a = 1;
  if (tpl.fade_in > 0) a = Math.min(a, t / tpl.fade_in);
  if (tpl.fade_out > 0) a = Math.min(a, (len - t) / tpl.fade_out);
  return Math.max(0, Math.min(1, a));
}
function showPause(chan, idx, offUs) {
  const el = $('pause');
  const k = keyOf(S.ch, idx), tpl = cardTpl(chan, idx);
  const t = (offUs || 0) / 1e6, len = chan.durations_us[idx] / 1e6;
  if (el.dataset.key !== k) {
    el.dataset.key = k;
    const inner = document.createElement('div');
    inner.className = 'cardin';
    inner.style.background = tpl.bg || '#000';
    if (tpl.image && chan.card) {
      const im = document.createElement('div');
      im.className = 'cimg';
      im.style.backgroundImage = `url("${chan.card}")`;
      im.style.backgroundSize = tpl.fit === 'cover' ? 'cover' : 'contain';
      inner.append(im);
    }
    const texts = cardTexts(chan, idx, tpl);
    el._blocks = tpl.texts.map((b, i) => {
      const d = document.createElement('div');
      const [, , ax] = (S.sched.title_pos || {})[b.pos] || [0.5, 0.5, 0.5, 0.5];
      const fam = capFont(b.font);
      d.className = 'ctext';
      d.style.cssText = `font-size:calc(var(--h)*${b.size});color:${b.color};text-shadow:${outline(b.outline, b.outline_color)};` +
        `text-align:${ax === 0 ? 'left' : ax === 1 ? 'right' : 'center'};` +
        `background:${b.box ? hexA(b.box_color, b.box_alpha) : 'transparent'};` +
        (fam ? `font-family:"${fam}","Century Schoolbook", C059, serif;` : '');
      d._tpl = texts[i] || '';
      d._pos = b.pos;
      inner.append(d);
      return d;
    });
    el.replaceChildren(inner);
    el._live = null;
    el._placed = null;
    cardSound(tpl, t, true);
  }
  // live words: the clock, the seconds left
  const live = hhmm2(new Date(wallNow() * 1000)) + '|' + Math.max(0, Math.ceil(len - t - 1e-6));
  if (el._live !== live) {
    el._live = live;
    const [clock, cd] = live.split('|');
    for (const d of el._blocks) {
      const text = d._tpl.split('{clock}').join(clock).split('{countdown}').join(cd);
      if (d.textContent !== text) d.textContent = text;
      d.style.display = text ? '' : 'none';
    }
  }
  el.classList.add('on');               // on before it is measured: hidden, its words have no size
  // placed as the title is: its anchor on the spot, kept inside the screen
  // (measured only when the words or the screen change: each read of a
  // size is a layout, every frame on a slow phone shows)
  const scr = $('screen'), W = scr.clientWidth, H = scr.clientHeight;
  const placed = el._live + '|' + W + '|' + H + '|' + document.fonts.size;     // (again once its font is in)
  for (const d of el._placed === placed ? [] : el._blocks) {
    if (d.style.display === 'none') continue;
    const [fx, fy, ax, ay] = (S.sched.title_pos || {})[d._pos] || [0.5, 0.5, 0.5, 0.5];
    const w = d.offsetWidth, h = d.offsetHeight;
    const l = Math.max(0, Math.min(W - w, fx * W - ax * w)) + 'px', tp = Math.max(0, Math.min(H - h, fy * H - ay * h)) + 'px';
    if (d.style.left !== l) d.style.left = l;
    if (d.style.top !== tp) d.style.top = tp;
  }
  el._placed = placed;
  const a = cardAlpha(t, len, tpl).toFixed(3);
  if (el.firstChild && el.firstChild.style.opacity !== a) el.firstChild.style.opacity = a;
  cardSound(tpl, t, false);
}
// the card's sound, at the card's place in the schedule (re-cued when off)
function cardSound(tpl, t, fresh) {
  if (!tpl.sound) { if (!cardAudio.paused) cardAudio.pause(); return; }
  const url = new URL(tpl.sound, location.href).href;
  if (cardAudio.src !== url) cardAudio.src = url;
  cardAudio._tpl = tpl;
  cardAudio.volume = Math.max(0, Math.min(1, tpl.volume ?? 0.8)) * S.volume;
  cardAudio.muted = S.muted || S.userMute;
  const dur = tpl.sound_len || cardAudio.duration;     // the server's: the same for everyone
  if (tpl.loop && dur > 0) t %= dur;                    // a hold song, round and round
  if (Number.isFinite(dur) && t >= dur) { if (!cardAudio.paused) cardAudio.pause(); return; }
  // paused (not loaded yet, or play() refused): tried again once a second,
  // not every frame
  const now = performance.now();
  if (cardAudio.paused && !fresh && now - (cardSound.at || 0) < 1000) return;
  if (fresh || cardAudio.paused || Math.abs(cardAudio.currentTime - t) > 0.25) {
    cardSound.at = now;
    try { cardAudio.currentTime = t; } catch (_) { /* not loaded yet */ }
    if (cardAudio.paused) cardAudio.play().catch(() => {});
  }
}
function hidePause() {
  $('pause').classList.remove('on');
  $('pause').dataset.key = '';
  if (!cardAudio.paused) cardAudio.pause();
}

// piece by piece (?mse=1): the size playing now and the one fetched (they
// differ for up to 30 s after a change), and the next clip's, loading
function feedText() {
  const f = active._feed, n = standby._feed;
  let t = '';
  if (!f && (active.dataset.url || '').startsWith('/hls/')) t += '  HLS';
  if (S.feedOff && !f) return t + `  pieces off: ${S.feedOff}`;
  if (f && !f.rung) return `  pieces: ${f.stage}, source ${f.ms.readyState}`;
  if (f) {
    const now = f.playing();
    t += `  picture ${now}p` + (f.rung !== now ? `, fetching ${f.rung}p` : '') + `, ${f.ahead().toFixed(0)} s ahead`;
  }
  if (n && standby._state !== 'idle') t += `\nnext clip ${n.rung}p, ${n.ahead().toFixed(0)} s loaded (${standby._state})`;
  return t;
}
// when the picture changes size, and what it waits for (the i panel):
// "↑ 720p in 6 s", "↓ 360p at the next clip, in 41 s", "↑ 720p: test 1/2 in 3 s, needs 4.1 Mbit/s"
function scaleText(t, chan, idx, offUs) {
  const list = S.sched.qualities || [];
  if (!list.length || !chan || chan.page || chan.guide) return '';
  const nm = (q) => (q === 'source' ? 'original' : q + 'p');
  const ix = (q) => list.findIndex((r) => r.name === q);
  const secs = (x) => `${Math.max(0, x).toFixed(0)} s`;
  const f = active._feed;
  const shown = shownSize();
  const left = chan.files[idx] === null ? 0 : (chan.durations_us[idx] - offUs) / 1e6;
  const iw = ix(S.q), is = ix(shown);
  if (iw >= 0 && is >= 0 && iw !== is && active._state === 'playing') {
    const up = iw < is, to = `${up ? '↑' : '↓'} ${nm(S.q)}`;
    if (f) return `${to} in ~${secs(f.ahead())} (the ${nm(shown)} already loaded plays first)`;
    if (S.upNow === S.q) {
      if (standby._probe && standby._state !== 'idle')
        return `${to} in ~${secs(Math.max(1, (S.upAt || t) - t))} (${standby._state === 'playing' ? 'playing it hidden' : 'cueing it hidden'})`;
      if (left > upAhead() + 8) return `${to} in ~${secs(upAhead() + UP_SETTLE)}`;
    }
    return `${to} at the next clip, in ${secs(left)}`;
  }
  if (!S.qAuto) return `size fixed (${S.sched.tester ? 'chosen' : 'link'})`;
  // where it stands and what a step up waits for
  const top = topIndex(list);
  const capped = capInfo(), cn = capped && capped.name, capLeft = capped ? capped.left : 0;
  const lag = lagInfo();
  if (iw <= top) {
    if (lag && ix(lag.name) === iw) return `top for now: ${nm(lag.name)} (this computer dropped pictures at ${nm(list[iw - 1]?.name || S.q)}) – tried again in ${secs(lag.left)}`;
    if (cn && capLeft > 0 && ix(cn) === iw) return `top for now: ${nm(cn)} (too much earlier) – ${nm(list[iw - 1]?.name || S.q)} tried again in ${secs(capLeft)}`;
    return `top: ${nm(S.q)} (${iw === 0 ? "the site's best" : 'what this screen shows sharp'})`;
  }
  const next = list[iw - 1], need = next.kbps * UP_ROOM / 1000;
  const c = navigator.connection;
  if (c && (c.saveData || /(^|-)[23]g$/.test(c.effectiveType || ''))) return 'stays light (data saver / 2G-3G)';
  const hold = (S.qDownAt || 0) + (S.qDownHold || 0) - t;
  if (hold > 0) return `↑ ${nm(next.name)}: not tested for ${secs(hold)} (a step down)`;
  const stall = S.stalls.length ? 30 - (t - Math.max(...S.stalls)) : 0;
  if (stall > 0) return `↑ ${nm(next.name)}: waits ${secs(stall)} without a stall`;
  const testIn = (S.testAt || t) - t;
  const tail = `needs ${need.toFixed(1)} Mbit/s` + (S.mbps ? `, last ${S.mbps.toFixed(1)}` : '');
  if (upPassed === 1 && S.mbps >= need) {
    let j = iw - 1;                     // as climbOnce: the best this line carries, sizes at once
    while (j - 1 >= top && list[j - 1].kbps * UP_ROOM / 1000 <= S.mbps) j--;
    return `↑ ${nm(list[j].name)} in ~${secs(testIn)} if the next test passes too (${tail})`;
  }
  return `↑ ${nm(next.name)}: test ${upPassed}/2 in ${secs(testIn)}, ${tail}`;
}
const fmtHMS = (s) => {
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
};

function errStats(windowSec = 10, settled = true) {
  const t = wallNow();
  const xs = S.errLog.items().filter((e) => e[0] > t - windowSec && !(settled && e[2]))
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
    (fam ? `font-family:"${fam}","Century Schoolbook", C059, serif;` : '');
  if (el.dataset.css !== css) { el.style.cssText = css; el.dataset.css = css; }
  if (el.children.length !== 2) el.replaceChildren(document.createElement('div'), document.createElement('div'));
  const [tEl, uEl] = el.children;
  const box = `background:${ti.box ? hexA(ti.box_color, ti.box_alpha) : 'transparent'};padding:0.1em 0.3em;` +
    `display:block;width:fit-content;margin:0 ${ax === 1 ? '0' : 'auto'} 0 ${ax === 0 ? '0' : 'auto'};`;
  const text = ti.text.split('{n}').join(chanLabel(S.ch)).split('{name}').join(chanName(S.ch) || chanLabel(S.ch));
  // styles and place written only when they change: each write costs a
  // style pass and the size read after it a layout – every frame, on a
  // slow phone that shows
  const tCss = box + (aT ? '' : 'display:none;');
  const uCss = box + `font-size:${(ti.under_size / ti.size).toFixed(4)}em;` + (aU ? '' : 'display:none;');
  const shape = tCss + '|' + uCss + '|' + text + '|' + under;
  if (tEl.dataset.css !== tCss) { tEl.style.cssText = tCss; tEl.dataset.css = tCss; }
  if (uEl.dataset.css !== uCss) { uEl.style.cssText = uCss; uEl.dataset.css = uCss; }
  if (tEl.textContent !== text) tEl.textContent = text;
  if (uEl.textContent !== under) uEl.textContent = under;
  if (tEl.style.opacity !== String(aT)) tEl.style.opacity = String(aT);
  if (uEl.style.opacity !== String(aU)) uEl.style.opacity = String(aU);
  el.classList.add('on');
  // place it: its anchor point on the spot, kept inside the screen
  const scr = $('screen'), W = scr.clientWidth, H = scr.clientHeight;
  if (el._shape === shape && el._W === W && el._H === H) return;
  el._shape = shape; el._W = W; el._H = H;
  const w = el.offsetWidth, h = el.offsetHeight;
  el.style.left = Math.max(0, Math.min(W - w, fx * W - ax * w)) + 'px';
  el.style.top = Math.max(0, Math.min(H - h, fy * H - ay * h)) + 'px';
}

let infoAt = 0, infoCh = null;
function drawOverlays(t) {
  const ch = S.phase === 'static' ? S.nextCh : S.ch;
  const badge = $('badge');
  const b = chanOf(ch)?.badge;
  const showBadge = (!b || b.show !== false) && (S.info || t < S.overlayUntil || !!(b && b.always));
  badge.classList.toggle('on', showBadge);
  if (showBadge) styleBadge(badge, b, chanLabel(ch), chanName(ch));
  drawTitle(t);

  const info = $('info');
  info.classList.toggle('on', S.info);
  if (!S.info) { infoAt = 0; return; }
  const nowMs = performance.now();
  if (ch === infoCh && nowMs - infoAt < 250) return;
  infoAt = nowMs; infoCh = ch;
  const chan = chanOf(ch);
  const [idx, offUs] = chan ? locate(chan, t, effRef()) : [0, 0];
  const rate = chan ? clipRate(chan, idx) : null;
  // short lines: the panel is narrow on a phone (longer ones wrap, CSS)
  const lines = [`Channel ${chanLabel(ch)}${chanName(ch) ? ' · ' + chanName(ch) : ''}`,
                 `${active._feed ? 'wanted' : 'quality'} ${qualityText()}` +
                 (rate ? `  clip ${rate.toFixed(1)} Mbit/s` : '') +              // this video
                 (S.mbps ? `  line ${S.mbps.toFixed(1)} Mbit/s` : ''),           // the viewer's connection
                 (S.changeSec ? `change ${S.changeSec.toFixed(2)} s  ` : '') +    // the last one: key → picture clean
                 `load ${S.loadLag.toFixed(2)} s` +                               // cue → ready, learned
                 feedText()];
  const sc = scaleText(t, chan, idx, offUs);
  if (sc) lines.push(sc);
  if (chan) {
    const name = chan.page ? `LIVE PAGE ${chan.page.url}${pageReady() ? '' : ' (loading)'}` : chan.guide ? 'GUIDE' : chan.files[idx] === null ? `CARD ${(chan.cards && chan.cards[idx]) || ''}` : chan.names[idx];
    const sh = (chan.shift_us || 0) / 1e6;     // runs ahead of (−: behind) the clock
    lines.push(`Total len  ${fmtHMS(chan.total_us / 1e6)} (${chan.files.length})` + (chan.tl ? `  timeline ${chan.tl}` : '') + (sh ? `  time shift ${sh > 0 ? '+' : '−'}${fmtHMS(Math.abs(sh))}` : '') +
                 (chan.follow ? `  follows ${/^\d+$/.test(chan.follow) ? 'channel ' + chan.follow : chan.follow.slice(1)}` : ''),
      `Current    ${name}  ${fmtHMS(offUs / 1e6)} / ${fmtHMS(chan.durations_us[idx] / 1e6)}`,
      `Next       ${chan.names[nextReal(chan, idx, +1)]}`);
  }
  const st = errStats();
  lines.push('', `ref ${S.sched.ref} (${S.sched.reference_tz || 'local'})`,
    `clock ${S.clockSource}: applied ${S.clockOff.toFixed(2)} ms, ` +
      `measured ${S.clockMeasured?.toFixed(2)} ± ${(S.clockRtt / 2)?.toFixed(2)} ms`,
    `server chrony: ${!S.serverChrony ? '?' : !S.serverChrony.available ? 'n/a'
      : `${S.serverChrony.synced ? 'synced' : 'NOT synced'}, offset ${S.serverChrony.offset_ms} ms,` +
        ` max error ${S.serverChrony.max_error_ms} ms`}`,
    st ? `frame error  median ${st.median.toFixed(1)} ms, p95 |${st.p95abs.toFixed(1)}| ms` : 'frame error  –',
    `audio error  ${S.errEma === null ? '–' : (S.errEma * 1000).toFixed(1) + ' ms'}` +
      `  rate ${active.playbackRate.toFixed(4)}` + `  base ${S.rateBase.toFixed(4)}`,
    `play lead ${(S.playLead * 1000).toFixed(1)} ms` +
      `  frame ${(S.frameDur * 1000).toFixed(1)} ms${HAS_RVFC ? '' : '  (no rVFC)'}`);
  info.textContent = lines.join('\n');
}

// ── actions (keyboard, remote via /api/events) ──────────────────────────
function act(a) {
  // a tap or a command: pieces tried again (an iPhone may open them only
  // now) – not for what the server sends by itself (a Save, the badge)
  if (a.type !== 'settings' && a.type !== 'show_badge' && a.type !== 'notice') S.feedOff = null;
  switch (a.type) {
    case 'switch_channel': {
      // during the static too: on from the channel it is tuning to (a slow
      // load never holds the buttons up)
      const l = chanList();
      let dest = a.to;
      const i = l.indexOf(S.phase === 'static' ? S.nextCh : S.ch);
      // from a channel not in the list (a hidden one): next → the first,
      // prev → the last
      if (dest === 'next') dest = l[i < 0 ? 0 : (i + 1) % l.length];
      else if (dest === 'prev') dest = l[i < 0 ? l.length - 1 : (i - 1 + l.length) % l.length];
      if (chanOf(dest)) beginStatic(Number(dest));
      break;
    }
    case 'show_badge': S.overlayUntil = wallNow() + S.sched.overlay_duration; break;
    case 'settings': newSettings(a); break;
    case 'notice': showNotice(a.notice); break;
    case 'tune_name': {                // a hidden channel: its own page
      const p = new URLSearchParams(location.search);
      p.set('ch', String(a.name)); p.set('autostart', '');
      location.search = String(p).replace(/=(?=&|$)/g, '');
      break;
    }
    case 'toggle_overlay': S.info = !S.info; infoAt = 0; break;
    case 'toggle_captions':
      S.cc = !S.cc;
      stSet('pytv.captions', S.cc ? '1' : '0');   // this viewer's choice
      toast(`Captions ${S.cc ? 'on' : 'off'}`);
      break;
    // volume: level 0–1, or a step (±); mute: on true/false, or none: switched
    case 'set_volume': if (Number.isFinite(a.level)) setVolume(a.level); break;
    case 'adjust_volume': if (Number.isFinite(a.delta)) setVolume(S.volume + a.delta); break;
    case 'mute': setMute(a.on); break;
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
const VOL_UP = { type: 'adjust_volume', delta: +0.1 }, VOL_DOWN = { type: 'adjust_volume', delta: -0.1 };
const KEYS = {
  ArrowRight: NEXT, ' ': NEXT, ArrowLeft: PREV,
  ArrowUp: NEXT, ArrowDown: PREV, PageUp: NEXT, PageDown: PREV,         // CH+ / CH−
  ChannelUp: NEXT, ChannelDown: PREV, MediaTrackNext: NEXT, MediaTrackPrevious: PREV,
  Enter: BADGE, Info: BADGE, ClosedCaptionToggle: CC, Subtitle: CC,
  i: { type: 'toggle_overlay' },
  f: { type: 'toggle_fullscreen' },
  c: CC,
  m: { type: 'mute' }, AudioVolumeMute: { type: 'mute' },
  '+': VOL_UP, '=': VOL_UP, '-': VOL_DOWN, _: VOL_DOWN,
};
// some TV browsers send CH+/CH− only as key codes (Samsung, LG: 427/428)
const KEYCODES = { 427: NEXT, 428: PREV, 33: NEXT, 34: PREV, 457: BADGE, 460: CC,
  447: VOL_UP, 448: VOL_DOWN, 449: { type: 'mute' } };   // volume keys, where the TV passes them on
let digits = '', digitTimer = 0;
function typeDigit(d) {                 // "1", "2" → channel 12, like a TV
  digits = (digits + d).slice(-3);
  toast(`CH ${digits}_`);
  clearTimeout(digitTimer);
  const go = () => {
    const n = Number(digits); digits = '';
    if (chanOf(n)) act({ type: 'switch_channel', to: n });     // (a hidden one: once opened)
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
  S.q = S.qAuto ? startQuality(S.sched.qualities) : next;   // auto: from the start again
  upPassed = 0;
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
  const a = KEYS[e.key] || (e.key === 'Unidentified' || !e.key ? KEYCODES[e.keyCode] : null);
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
const SUBS = new Map();            // cue URL → cues | null while loading (the last few)
const SUBS_KEEP = 8;
// a clip's cue URL (the server marks which have captions): /api/subs/<ch>/<file>
const subsUrl = (chan, i) => (chan.subs && chan.subs[i] && chan.files[i] ? '/api/subs' + chan.files[i].slice(6) : null);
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
  if (el._b === b && el._lbl === label && el._nm === name) return;
  el._b = b; el._lbl = label; el._nm = name;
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
// *faces*: its family's bold, italic and bold italic files ({bold: url, …}),
// added to the same family so that bold and italic words use them, not
// strokes and a slant the browser makes up
const FACE_STYLE = { bold: { weight: '700' }, italic: { style: 'italic' },
  bold_italic: { weight: '700', style: 'italic' } };
function capFont(url, faces) {
  if (!url) return null;
  const add = (fam, u, desc) => new FontFace(fam, `url("${u}")`, desc || {}).load().then((f) => {
    document.fonts.add(f);
    gWidths.clear();                   // widths measured before it came were the fallback's
    gKey = '';                         // and the guide drawn again in it
  }).catch(() => {});
  const key = url + (faces ? '|' + Object.keys(FACE_STYLE).map((k) => faces[k] || '').join('|') : '');
  if (!FONTS.has(key)) {
    const fam = 'pytv-caption-' + FONTS.size;
    FONTS.set(key, fam);
    add(fam, url);
    for (const k in FACE_STYLE) if (faces && faces[k]) add(fam, faces[k], FACE_STYLE[k]);
  }
  return FONTS.get(key);
}
function loadSubs(url) {
  if (!url || SUBS.has(url)) return;
  while (SUBS.size >= SUBS_KEEP) SUBS.delete(SUBS.keys().next().value);   // the oldest
  SUBS.set(url, null);
  // a failure is kept for a while (none shown), not forgotten: drawCaptions
  // asks every frame, and a forgotten one would be fetched every frame
  fetch(url).then((r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
    .then((j) => SUBS.set(url, j.cues || []))
    .catch(() => {
      const failed = [];
      SUBS.set(url, failed);
      setTimeout(() => { if (SUBS.get(url) === failed) SUBS.delete(url); }, 30000);
    });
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
// a message in the middle of every screen (the setup page; notice.py),
// until its time is up or it is taken down
function showNotice(n) {
  const el = $('notice');
  clearTimeout(showNotice.t);
  const left = n && n.until ? n.until - wallNow() : Infinity;
  el.classList.toggle('on', !!n && left > 0);
  if (!n || left <= 0) return;
  const a = Math.round(n.box_alpha * 255).toString(16).padStart(2, '0');
  const fam = capFont((chanOf(S.ch) || {}).caption_font);
  el.textContent = n.text;
  Object.assign(el.style, { color: n.color, background: n.box_color + a, fontSize: `calc(var(--h) * ${n.size})`, fontFamily: fam ? `"${fam}", "Century Schoolbook", C059, serif` : '' });
  if (left < 86400 * 20) showNotice.t = setTimeout(showNotice, left * 1000, null);
}
function drawCaptions() {
  const el = $('caption');
  let text = '';
  const key = active.dataset.key;
  if (S.cc && S.phase === 'normal' && active._state === 'playing' && key) {
    if (el._ckey !== key) {
      el._ckey = key;
      const parts = key.split(':');
      el._cch = Number(parts[0]);
      el._cidx = Number(parts[1]);
    }
    const ch = el._cch, idx = el._cidx;
    const chan = chanOf(ch);
    const url = chan && subsUrl(chan, idx);
    if (ch === S.ch && url) {
      loadSubs(url);
      loadSubs(subsUrl(chan, nextReal(chan, idx, +1)));   // the next clip's, early
      const cues = SUBS.get(url);
      if (cues) text = cueAt(cues, active.currentTime);
      const fam = capFont(chan.caption_font);
      const ff = fam ? `"${fam}", "Century Schoolbook", C059, serif` : '';
      if (el.dataset.ff !== ff) { el.style.fontFamily = ff; el.dataset.ff = ff; }
      const fs = `calc(var(--h) * ${chan.caption_size || 4.5})`;
      if (el.dataset.fs !== fs) { el.style.fontSize = fs; el.dataset.fs = fs; }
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
  try { return JSON.parse(stGet('pytv.seenHidden') || '[]').filter((x) => typeof x === 'string'); }
  catch (_) { return []; }
}
// a hidden channel opened by its link is this viewer's from then on: in
// up/down at its number, in the guides (remembered in the browser)
function rememberHidden(label) {
  const xs = seenHidden().filter((x) => x.toLowerCase() !== label.toLowerCase());
  stSet('pytv.seenHidden', JSON.stringify([label, ...xs].slice(0, 100)));
}
// a web page channel's address, for the guides: host and path ("gencarelle.fun/ascii")
function pageAddress(url) {
  try {
    const u = new URL(url);
    return (u.host + u.pathname).replace(/\/+$/, '');
  } catch (_) { return String(url || ''); }
}
// a web page channel as the guides see it: live, so one entry that goes on
// and on (a week long – one bar), its words its address
const PAGE_RUN_US = 7 * 24 * 3600 * 1e6;
const pageViews = new WeakMap();
function pageView(chan) {
  let v = pageViews.get(chan);
  if (!v) {
    const a = pageAddress(chan.page.url);
    v = { files: [1], names: [a], listing: [a], day_listing: null, durations_us: [PAGE_RUN_US],
          start_us: [0], total_us: PAGE_RUN_US, shift_us: 0 };
    pageViews.set(chan, v);
  }
  return v;
}
function guideRows() {
  const ks = Object.keys(S.sched.channels).map(Number);
  const order = [...ks.filter((k) => k >= 0).sort((a, b) => a - b), ...ks.filter((k) => k < 0).sort((a, b) => b - a)];
  return order.filter((k) => !chanOf(k).guide)
    .map((k) => ({ chan: chanOf(k).page ? pageView(chanOf(k)) : chanOf(k), num: chanLabel(k),
                   name: chanName(k) || chanOf(k).label || '', hidden: !!chanOf(k).hidden, live: !!chanOf(k).page }));
}
const esc = (x) => String(x).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const hhmm = (t) => { const d = new Date(t * 1000); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
// which videos fall where, the spans, the box's row, the roll, the day's
// hours and runs: web/guide_model.js (the local player has its port)
// how much time the guide shows: as set, or ("fit") about five videos of
// the usual length across, so their words have room (PyGuide.spanOf)
let gSpan = { sched: null, v: 0 };
function guideSpan(rows) {
  const set = chanOf(S.ch).span_min;
  if (set) return set * 60;
  if (gSpan.sched === S.sched) return gSpan.v;   // the same videos
  gSpan = { sched: S.sched, v: PyGuide.spanOf(rows.filter((r) => !r.live)) };   // pages: not videos
  return gSpan.v;
}
// text widths, for fitting words to their bar (canvas, in the guide's font)
const gMeasure = document.createElement('canvas').getContext('2d');
const gWidths = new Map();          // the same words are measured redraw after redraw
function textW(text, fam, px, bold) {
  const k = (bold ? 'b' : '') + px + '|' + fam + '|' + text;
  let w = gWidths.get(k);
  if (w === undefined) {
    if (gWidths.size > 20000) gWidths.clear();
    gMeasure.font = `${bold ? 'bold ' : ''}${px}px ${fam}`;
    w = gMeasure.measureText(text).width;
    gWidths.set(k, w);
  }
  return w;
}
// the biggest size (≤ max) at which *text* fits w×h px, on one to three lines
function fitText(text, fam, w, h, max, oneLine, bold) {
  if (!text || w < max * 0.6) return null;
  const w100 = textW(text, fam, 100, bold) || 1;
  const one = Math.min(max, h / 1.25, w / w100 * 100);
  const least = Math.min(max, Math.max(gMinFs, max * 0.3));   // smaller can't be read: cut it off instead
  if (one >= max * 0.75 || oneLine) return { fs: Math.max(one, least), two: false, lines: 1 };
  // two or three lines, if that lets the words be bigger (wrapping wastes a little of each line)
  // no word wider than the cell, or it is cut off mid-word
  const word100 = Math.max(...text.split(/\s+/).map((x) => textW(x, fam, 100, bold) || 1));
  let best = { fs: one, lines: 1 };
  for (const k of [2, 3]) {
    const fs = Math.min(max, h / (k * 1.1 + 0.2), w * k * 0.88 / w100 * 100, w / word100 * 100);
    if (fs > best.fs * 1.05) best = { fs, lines: k };
  }
  if (best.fs >= least) return { fs: best.fs, two: best.lines > 1, lines: best.lines };
  // at the least size: as many lines as there is room for, the rest cut off
  if (h < least * 1.15) return null;
  const lines = Math.max(1, Math.min(3, Math.floor((h / least - 0.2) / 1.1)));
  return { fs: least, two: lines > 1, lines };
}
const clampCss = (fit) => fit.lines > 2 ? `;-webkit-line-clamp:${fit.lines}` : '';
const cell = (text, fit, cls, style) => !fit ? `<b class="${cls}" style="${style}"></b>` :
  `<b class="${cls}${fit.two ? ' two' : ''}" style="${style};font-size:${fit.fs.toFixed(1)}px"><span style="${clampCss(fit).slice(1)}">${esc(text)}</span></b>`;
const GUIDE_LOOK = { title: 'Guide', size: 100, spotlight: true, font: null, bg: '#0b1630', fg: '#e8eefc',
  accent: '#ffd34d', bar: '#1d3a78', now_bar: '#2f5fc4', bar_text: '#e8eefc' };
// a guide channel's look, set on #guide (its colours, its font)
function guideLookVars() {
  const L = { ...GUIDE_LOOK, ...(chanOf(S.ch).look || {}) };
  const ff = capFont(L.font, L.faces);
  const fam = (ff ? `"${ff}", ` : '') + '"Century Schoolbook", C059, serif';
  const vars = `--g-bg:${L.bg};--g-fg:${L.fg};--g-accent:${L.accent};--g-bar:${L.bar};--g-now:${L.now_bar};--g-bt:${L.bar_text};font-family:${fam.replace(/"/g, "'")}`;
  if (gEl.dataset.vars !== vars) { gEl.style.cssText = vars; gEl.dataset.vars = vars; }
  return { L, fam };
}
// A programme guide, as on cable: the title, a box about one programme (each
// channel in turn), a bar of times, and a grid – a row per channel, a cell
// per video, its name over its question.  The grid starts at the current
// time column; with more channels than fit it scrolls up slowly, round and
// round.  Neighbours that share a line (one person, many questions, or one
// question, many people) have it once, across them all.
let gScroll = null, gMinFs = 8;                                  // {el, rowH, n}: the rolling grid
let gKey = '', gSched = null;                       // what the guide shows now (drawGuide)
function drawGuide(t, show) {
  if (show && chanOf(S.ch).day) return drawToday(t);
  gEl.classList.toggle('on', show);
  if (!show && gEl.dataset.mode) { gEl.dataset.mode = ''; gKey = ''; }   // tuned away: drawn afresh on return
  if (show && gScroll && gScroll.el.isConnected) {   // the roll moves every frame
    rollTo(gScroll.el, -PyGuide.rollY(t, gScroll.rowH, gScroll.n));
  }
  if (!show || t - gLast < 0.5) return;
  gLast = t;
  gEl.dataset.mode = 'soon';
  const { L, fam } = guideLookVars();
  const rows = guideRows();
  const H = $('screen').clientHeight || innerHeight, W = $('screen').clientWidth || innerWidth;
  const k = PyGuide.scale(L.size, H);
  gMinFs = Math.max(H < 480 ? 9 : 7, H * 0.02);
  // the times: columns of a round length, from the one we are in
  const { slot, span, ws, we } = PyGuide.columns(guideSpan(rows), t);
  // drawn again only when what it shows changes – the time columns, the
  // row in the box, the size, the look or the channels – and every 5 s
  // (the line for now, minutes left): not twice a second
  const pick0 = PyGuide.pick(t, rows.length);
  const key = [ws, span, pick0, W, H, gEl.dataset.vars, rows.length, S.ch, Math.floor(t / 5)].join('|');
  if (key === gKey && gSched === S.sched) return;
  gKey = key; gSched = S.sched;
  // heights: title, the box, the times, the grid
  const bp = (chanOf(S.ch).badge || {}).pos || 'tr';
  const room = bp[0] === 't' ? W * (bp === 'tc' ? 0.56 : 0.78) : W;
  // (too many rows: the grid rolls; few: what they leave goes to the box)
  const { pad, headMax, headH, timeH, infoH, gridH, rowH, roll, fs } = PyGuide.guideLayout(H, k, rows.length, L.spotlight);
  const titleFs = Math.min(headMax, (room - pad * 2) / (textW(L.title, fam, 100, true) || 1) * 100 * 0.97);
  // the channel column: as wide as its longest number or name needs
  const colPx = Math.min(W * 0.26, Math.max(W * 0.1,
    Math.max(...rows.map((r) => Math.max(textW(r.num, fam, fs * 1.2), textW(r.name, fam, fs * 0.85))), textW(hhmm(t), fam, timeH * 0.55)) + fs * 1.2));
  const trackPx = W - colPx - pad * 2;
  const px = (x) => (x - ws) / span * trackPx;
  const pos = (l, w) => `left:${((l - ws) / span * 100).toFixed(3)}%;width:${(w / span * 100).toFixed(3)}%`;
  const words = (chan, i) => PyGuide.words(chan, i, false);
  const pick = pick0;                                               // the row in the box
  // the times along the top
  let times = '';
  for (let x = ws; x < we - 1; x += slot) times += `<span style="${pos(x, slot)}">${hhmm(x)}</span>`;
  // a row's cells
  const rowHtml = (r, ri) => {
    const { shared, tops, cells: rc } = PyGuide.rowCells(r.chan, ws, we, t, effRef());
    let cs = [];
    const innerH = rowH - 4;
    if (shared >= 0) {
      const topH = innerH * 0.42, lowH = innerH * 0.58;
      for (const c of tops) {
        const fw = (px(c.e) - px(c.l) - fs * 1.1) * 0.96;
        cs.push({ text: c.text, fit: fitText(c.text, fam, fw, topH, fs, true, true), cls: 'gtop' + (c.now ? ' now' : ''), style: pos(c.l, c.e - c.l), fw });
      }
      for (const c of rc) {
        cs.push({ text: c.text, fit: fitText(c.text, fam, (c.w / span * trackPx - fs * 1.1) * 0.96, c.full ? innerH : lowH, fs),
          cls: (c.full ? 'gfull' : 'glow') + (c.now ? ' now' : '') + (c.now && ri === pick ? ' sel' : ''), style: pos(c.l, c.w) });
      }
    } else {
      for (const c of rc) {
        const wPx = (c.w / span * trackPx - fs * 1.1) * 0.96;
        const cls = 'gfull' + (c.now ? ' now' : '') + (c.now && ri === pick ? ' sel' : '');
        if (c.name !== undefined) {                    // name over question, each fitted
          // the name first: one line, or two if it must; the question in what is left
          const f0 = fitText(c.name, fam, wPx, innerH * 0.55, fs, false, true);
          const f1 = f0 && fitText(c.sub, fam, wPx, innerH - f0.fs * (f0.lines * 1.1 + 0.15), fs * 0.85);
          cs.push({ html: !f0 ? '' : `<span class="gt${f0.two ? ' two' : ''}" style="font-size:${f0.fs.toFixed(1)}px${clampCss(f0)}">${esc(c.name)}</span>` +
            (f1 ? `<span class="gs${f1.two ? ' two' : ''}" style="font-size:${f1.fs.toFixed(1)}px${clampCss(f1)}">${esc(c.sub)}</span>` : ''), cls, style: pos(c.l, c.w) });
        } else {
          cs.push({ text: c.text, fit: fitText(c.text, fam, wPx, innerH, fs), cls, style: pos(c.l, c.w) });
        }
      }
    }
    // the videos under the shared lines mostly too narrow for words (short
    // videos, an hour across): not a sliver each, cut to "Q…" – only the
    // shared lines, each the row's height, said once (the box above has
    // the one on now in full)
    if (shared >= 0) {
      const lows = cs.filter((c) => !c.cls.startsWith('gtop'));
      if (lows.filter((c) => c.html !== undefined ? c.html : c.fit).length < lows.length / 2) {
        cs = cs.filter((c) => c.cls.startsWith('gtop')).map((c) => ({ ...c, cls: c.cls.replace('gtop', 'gfull gbold') + (c.cls.includes('now') && ri === pick ? ' sel' : ''),
          fit: fitText(c.text, fam, c.fw, innerH, fs * 1.15, false, true) }));
      }
    }
    // one size along a row's tier, where it fits: no cell bigger than the middling one
    for (const tier of ['gtop', 'glow', 'gfull']) {
      const mine = cs.filter((c) => c.fit && c.cls.startsWith(tier)), sz = mine.map((c) => c.fit.fs).sort((x, y) => x - y);
      for (const c of mine) c.fit = { ...c.fit, fs: Math.min(c.fit.fs, sz[sz.length >> 1]) };
    }
    const cells = cs.map((c) => c.html !== undefined ? `<b class="${c.cls}" style="${c.style}">${c.html}</b>` : cell(c.text, c.fit, c.cls, c.style)).join('');
    return `<div class="grow${r.hidden ? ' hid' : ''}${ri === pick ? ' sel' : ''}" style="height:${rowH.toFixed(1)}px;font-size:${fs.toFixed(1)}px">` +
      `<div class="gch" style="flex-basis:${colPx.toFixed(1)}px"><span class="gnum">${esc(r.num)}</span><span class="gname">${esc(r.name)}</span></div>` +
      `<div class="gtrack${shared >= 0 ? ' tiers' : ''}">${cells}<i class="gnow" style="left:${((t - ws) / span * 100).toFixed(3)}%"></i></div></div>`;
  };
  let body = rows.map(rowHtml).join('');
  if (roll) body += body;                            // round and round
  // the box: one channel's programme now, and next
  let info = '';
  if (infoH) {
    const r = rows[pick];
    // a whole round of the channel at most: short clips or a run of gaps
    // never hide what comes next
    const { now, next } = PyGuide.nowNext(r.chan, t, effRef());
    const big = Math.min(infoH * 0.2, H * 0.06 * k), mid = big * 0.75;
    const leftW = Math.max(colPx, W * 0.22);
    const room2 = (W - pad * 2 - leftW - big) * 0.96;
    const fitLine = (x, max, bold) => Math.min(max, room2 / (textW(x, fam, 100, bold) || 1) * 100);
    const w0 = now ? words(r.chan, now.i) : [], w1 = next ? words(r.chan, next.i) : [];
    info = `<div class="ginfo" style="height:${infoH.toFixed(1)}px">` +
      `<div class="gich" style="flex-basis:${leftW.toFixed(1)}px;font-size:${big.toFixed(1)}px"><span class="gnum">${esc(r.num)}</span><span class="gname">${esc(r.name)}</span></div>` +
      `<div class="gimain">` +
      (now ? `<div class="gwhen" style="font-size:${(mid * 0.62).toFixed(1)}px">${r.live ? 'LIVE · a web page' : `NOW · ${hhmm(now.s)} – ${hhmm(now.e)} · ${Math.max(1, Math.ceil((now.e - t) / 60))} min left`}</div>` +
        (w0[0] ? `<div class="gititle" style="font-size:${fitLine(w0[0], big, true).toFixed(1)}px">${esc(w0[0])}</div>` : '') +
        (w0[1] ? `<div class="gisub" style="font-size:${fitLine(w0[1], mid).toFixed(1)}px">${esc(w0[1])}</div>` : '') : '') +
      (next && w1.length ? `<div class="ginext" style="font-size:${(mid * 0.7).toFixed(1)}px"><b>NEXT ${hhmm(next.s)}</b> ${esc(w1.join(' – '))}</div>` : '') +
      `</div></div>`;
  }
  gEl.innerHTML =
    `<div class="ghead" style="height:${headH.toFixed(1)}px"><span class="gtitle" style="font-size:${titleFs.toFixed(1)}px">${esc(L.title)}</span></div>` +
    info +
    `<div class="grow gtimes" style="height:${timeH.toFixed(1)}px;font-size:${(timeH * 0.45).toFixed(1)}px">` +
    `<div class="gch" style="flex-basis:${colPx.toFixed(1)}px"><span class="gclock" style="font-size:${(timeH * 0.55).toFixed(1)}px">${hhmm(t)}</span></div>` +
    `<div class="gtrack">${times}</div></div>` +
    `<div class="gbody" style="height:${gridH.toFixed(1)}px"><div class="groll">${body}</div></div>`;
  const rollEl = gEl.querySelector('.groll');
  gScroll = roll ? { el: rollEl, rowH, n: rows.length } : null;   // a row every 3 s
  if (gScroll) rollEl.style.transform = `translateY(${-PyGuide.rollY(t, rowH, rows.length)}px)`;
}

// ── the Today channel: the whole day's schedule ──────────────────────────
// A second guide: midnight to midnight on this screen's clock, an hour a
// row, a column per channel (the guide's rows), every run of videos that
// starts in the hour (dayRuns) with its time and words – and, at the top
// of an hour, the one still playing from before (◂).  Only a picture of the schedule: locate() as
// everywhere.  Gone hours are dimmed, what is on now is lit; a day taller
// than the screen rolls up, round and round, the same on every screen, and
// with more channels than fit the columns turn over every 20 s.
let dScroll = null, dKey = '', dSched = null;
const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
// the roll starts where this screen tuned in: at what is on now, still for
// a moment, then on through the day and round again
let dEnter = { ch: null, t: 0, top: null, ds: 0 };
const dRollAt = (t) => PyGuide.dayRollAt(t, dEnter.t, dEnter.top, dScroll.entH, dScroll.h);
// only the hours in sight (and a screenful past them) are in the page, not
// the whole day twice: the window is drawn afresh as the roll nears its end
// a roll moved by whole (CSS) pixels, written only when that changes: at
// its speed (a row in 2.5–3 s) most frames would else restyle it for a
// fraction of a pixel – the guide's main cost on a slow phone (by device
// pixels a phone's 3 a pixel would still restyle it twice as often)
function rollTo(el, y) {
  const q = Math.round(y);
  if (el._y === q) return;
  el._y = q;
  el.style.transform = `translateY(${q}px)`;
}
function dRoll(t) {
  const d = dScroll, p = dRollAt(t);
  let off = d.win ? p - d.win.start : -1;
  if (off < 0 && d.win) off += d.h;                  // the window runs over midnight's top
  if (!d.win || off + d.view > d.win.len) {
    let a = d.tops.length - 1;
    while (a > 0 && d.tops[a] > p) a--;
    let html = '', len = 0;
    for (let i = a; len < p - d.tops[a] + d.view * 3; i = (i + 1) % d.tops.length) {
      html += d.html[i]; len += d.hs[i];
    }
    d.el.innerHTML = html;
    d.win = { start: d.tops[a], len };
    off = p - d.tops[a];
  }
  rollTo(d.el, -off);
}
let dLast = 0;
function drawToday(t) {
  const { ds, de } = PyGuide.dayBounds(t);
  // tuned in, or a new day: the roll starts again from what is on now
  if (gEl.dataset.mode !== 'day' || dEnter.ch !== S.ch || dEnter.ds !== ds) dEnter = { ch: S.ch, t, top: null, ds };
  gEl.classList.add('on');
  if (dScroll && dScroll.el.isConnected) dRoll(t);
  // what is drawn (its look, sizes, the page) checked twice a second: each
  // frame it read the layout just after the roll moved (a restyle a frame)
  if (gEl.dataset.mode === 'day' && dEnter.t !== t && t - dLast < 0.5 && t >= dLast) return;
  dLast = t;
  const { L, fam } = guideLookVars();
  const rows = guideRows();
  const H = $('screen').clientHeight || innerHeight, W = $('screen').clientWidth || innerWidth;
  const k = PyGuide.scale(L.size, H);
  // which channels are across: as many as have room, page by page
  // (a column wide enough for a time and a name: two on a phone, not three cut short)
  const per = PyGuide.dayPer(W, H, k, rows.length);
  const pages = Math.max(1, Math.ceil(rows.length / per));
  const page = PyGuide.dayPage(t, pages);
  // drawn again each half minute, a new page, a new size or look; the roll moves every frame
  const key = [Math.floor(t / 30), ds, page, W, H, gEl.dataset.vars, rows.length, S.ch].join('|');
  if (key === dKey && dSched === S.sched && gEl.dataset.mode === 'day') return;
  dKey = key; dSched = S.sched; gEl.dataset.mode = 'day';
  // each hour: its start and end, the runs of each channel that start in
  // it, and the one still on from before (PyGuide.dayTable)
  const hours = PyGuide.dayHours(ds, de);
  PyGuide.dayTable(rows, hours, ds, de, effRef()).forEach((per, hi) => { hours[hi].per = per; });
  // every hour as tall as its busiest channel; an entry two lines tall,
  // one with nothing under its line one; where the roll starts (PyGuide.dayLayout)
  const DL = PyGuide.dayLayout(H, k, hours, t);
  const { pad, fs, entH, nowTop, headH, colH, bodyH } = DL;
  const hOf = (b) => b.sub ? DL.entH : DL.entH1;
  hours.forEach((hr, i) => { hr.h = DL.hh[i]; });
  const timeW = textW('00:00', fam, fs * 1.15, true) + fs * 1.4;
  const shown = rows.slice(page * per, page * per + per).map((r) => ({ r, ri: rows.indexOf(r) }));
  // a run: its start (◂: still on from the hour before), its line, what it covers
  const entry = (b, hr, live) => {           // (live: a web page – no times, it is just on)
    const now = b.s <= t && t < b.e, gone = b.e <= t;
    return `<div class="dent${now ? ' now' : ''}${gone ? ' gone' : ''}" style="height:${(hOf(b) - 2).toFixed(1)}px">` +
      `<span class="dt"><i>${live ? 'LIVE' : (b.s < hr.s ? '◂ ' : '') + hhmm(b.s)}</i> ${esc(b.top)}</span>` +
      (b.sub ? `<span class="ds">${esc(b.sub)}</span>` : '') + '</div>';
  };
  // each hour's row on its own; the page holds only those in sight
  const html = hours.map((hr) => {
    const cls = hr.e <= t ? ' past' : hr.s <= t ? ' cur' : '';
    return `<div class="drow${cls}" style="height:${hr.h.toFixed(1)}px">` +
      `<div class="dhour" style="flex-basis:${timeW.toFixed(1)}px">${hhmm(hr.s)}</div>` +
      shown.map(({ r, ri }) => `<div class="dcol">${hr.per[ri].map((b) => entry(b, hr, r.live)).join('')}</div>`).join('') + '</div>';
  });
  const roll = DL.roll;
  const body = roll ? '' : html.join('');
  const dt = new Date(t * 1000);
  const date = `${DAYS[dt.getDay()]} ${dt.getDate()} ${MONTHS[dt.getMonth()]}`;
  const bp = (chanOf(S.ch).badge || {}).pos || 'tr';
  const room = bp[0] === 't' ? W * (bp === 'tc' ? 0.56 : 0.78) : W;
  const titleFs = Math.min(headH * 0.62, (room - pad * 2) * 0.6 / (textW(L.title, fam, 100, true) || 1) * 100);
  gEl.innerHTML =
    `<div class="ghead dhead" style="height:${headH.toFixed(1)}px;width:${(room - pad * 2).toFixed(1)}px">` +
    `<span class="gtitle" style="font-size:${titleFs.toFixed(1)}px">${esc(L.title)}</span>` +
    `<span class="ddate" style="font-size:${(titleFs * 0.55).toFixed(1)}px">${esc(date)}` +
    (pages > 1 ? ` · ${page + 1}/${pages}` : '') + `</span></div>` +
    `<div class="drow dcols" style="height:${colH.toFixed(1)}px;font-size:${(colH * 0.34).toFixed(1)}px">` +
    `<div class="dhour" style="flex-basis:${timeW.toFixed(1)}px;font-size:1.25em"><span class="gclock">${hhmm(t)}</span></div>` +
    shown.map(({ r }) => `<div class="dcol${r.hidden ? ' hid' : ''}"><span class="gnum">${esc(r.num)}</span><span class="gname">${esc(r.name)}</span></div>`).join('') +
    `</div><div class="gbody" style="height:${bodyH.toFixed(1)}px"><div class="groll" style="font-size:${fs.toFixed(1)}px">${body}</div></div>`;
  const rollEl = gEl.querySelector('.groll');
  if (dEnter.top === null) dEnter.top = nowTop;
  dScroll = roll ? { el: rollEl, h: DL.h, entH,   // a video every 2.5 s
    view: bodyH, tops: DL.tops, hs: DL.hs, html, win: null } : null;
  if (dScroll) dRoll(t);
  if (!rows.length) gEl.querySelector('.gbody').innerHTML = '<div class="dnone">No channels yet.</div>';
}

// ── waiting for a video: a "tuning" sign, so a slow line doesn't look dead ──
function showBusy(t) {
  let busy;
  if (!S.started) busy = false;                        // the start screen is up
  else if (S.phase === 'static') busy = t > S.staticEnd + 0.3;   // longer than the burst
  else if (chanOf(S.ch)?.page) busy = !pageReady();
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
  // two in 30 s – or one soon after a step up (that step was too much)
  // (one is enough where the last piece came hardly faster than this size plays)
  const q = (S.sched.qualities || []).find((x) => x.name === S.q), line = v._feed ? v._feed.quick() : 0;
  const tight = q && line && line * 1000 < q.kbps * DOWN_ROOM;
  if (S.stalls.length >= 2 || tight || t - (S.qUpAt || 0) < 60) slowLine('stalls', true, 15, null, tight ? line : 0);
}
// the line can't keep up: a lighter copy from the next load on (auto only).
// After stalls (*hard*: the line ran dry while playing) the bigger size
// isn't tried again for a while (capInfo: 30 s, longer if it freezes again), also after a reload;
// after a slow load only the next speed tests decide (10 s on)
// (*gap*: s since the last step down; the feed's own evidence – a fetch
// slower than the picture it brought – may step again sooner.  *from*: the
// size actually playing, when lighter than the one wanted – a step up
// waiting for the next clip – so the step is below what plays.  *mbps*:
// what the pieces just measured; then straight to a size that line carries,
// also during a channel change: the next piece is that size, nothing is
// loaded afresh)
const DOWN_ROOM = 1.3;
function slowLine(why, hard, gap = 15, from = null, mbps = 0) {
  if (S.phase === 'static' && !mbps) return;     // don't switch quality in the middle of a channel change
  const list = (S.sched.qualities || []).map((q) => q.name);
  const i = Math.max(list.indexOf(S.q), from ? list.indexOf(from) : -1);
  if (!S.qAuto || i < 0 || i >= list.length - 1 || wallNow() - (S.qDownAt || 0) < gap) return;
  let j = i + 1;
  if (mbps > 0.01) while (j < list.length - 1 && S.sched.qualities[j].kbps * DOWN_ROOM / 1000 > mbps) j++;
  S.q = list[j];
  S.upNow = null;                       // no bigger copy cued mid-clip
  if (j > atMost(S.sched.qualities, START_H)) stSet('pytv.qslow', String(Date.now()));   // the next visit starts on SLOW_H
  S.qDownAt = wallNow();
  S.qDownHold = 10;                     // the tests go on; the size that froze waits (capInfo)
  S.stalls = [];
  const held = hard ? capSet(S.q) : 0;   // no higher than this for a while (topIndex)
  if (!held && stGet('pytv.qgood')) stSet('pytv.qgood', `${S.q}@${Date.now()}`);   // remembered no higher than now
  LOG(`${why} → ${S.q}` + (held ? ` (${list[i]} held back ${held} s)` : ''));
}

// ── main loop & start-up ────────────────────────────────────────────────
// the frame loop: an error in one frame is logged and the next frame
// runs – never the picture frozen for good (an old phone, an odd state)
function tick() {
  requestAnimationFrame(tick);
  try { frame(); } catch (e) {
    const now = performance.now();
    if (now - (tick.errAt || 0) > 5000) { tick.errAt = now; LOG(`frame error: ${e && e.stack || e}`); console.error(e); }
  }
}
function frame() {
  const t = wallNow();
  if (S.debug && S.phase === 'normal') traceShow(t);
  if (S.phase === 'static' && S.tune) {
    drawStatic();
    tuneTick(t);
    if (tuneDone(t)) finishStatic();
  } else if (S.phase === 'static') {
    drawStatic();
    // Like the local player, keep the static up until the destination is
    // actually playing on schedule (or it's a pause card / takes too long).
    const ready = chanOf(S.nextCh)?.page ? pageReady()
      : standby._state === 'playing' || standby._state === 'idle';
    if (t >= S.staticEnd && (ready || t > S.staticEnd + STATIC_MAX)) finishStatic();
  }
  if (S.phase === 'normal') { enforce(t); changeSeen(t); lagCheck(t); }
  drawGuide(t, S.phase === 'normal' && !!chanOf(S.ch)?.guide);
  showBusy(t);
  drawCaptions();
  drawOverlays(t);
}

// ── picture quality: lighter copies (utilities/web_copies.py) ───────────
// Chosen automatically – viewers have no say.  ?q=source|1080|720|480|360|180 in
// the link fixes it (for testing, or a kiosk); otherwise "auto": every
// viewer starts on 480p (so the step up shows less; 360p on a line known
// to be slow, the lightest on "save data" or 2G/3G) and steps up once the line has proven it – two speed tests in a
// row, the second right after the first passed, each with twice the bigger size's
// rate (its costliest clip's average: file size ÷ length – CRF copies,
// a few seconds buffered take their busy moments), and no stall meanwhile – up to what the screen can
// show.  When it struggles (two stalls in 30 s, one soon after a step up,
// a load over 4 s) it steps down a size (slowLine); so it does when the
// computer can't keep up and drops pictures (lagCheck).  A step up takes hold in the clip that is playing: the bigger
// copy is cued in the hidden player a few seconds ahead and takes over
// on time, without a stop (upgrade, in enforce).
const UP_ROOM = 2;                     // the line must carry 2× the bigger size's average rate (a noisy test, a change's quick load)
const SPEED_IN_HAND = 4;               // s of picture buffered at least before a speed test
const UP_FIRST = 2, UP_EVERY = 4;      // s: first test after tuning in, then between tests
const UP_SURE = 2;                     // one test is proof enough when it carries UP_SURE × UP_ROOM the size's rate
const GOOD_FOR = 30 * 60;              // s: the size a line proved, the next visit's start (this browser)
const UP_SLOW = 120;                   // s: a line that fails keeps being tested, less often
// a size that froze the picture is not tried again for a while: 30 s the
// first time, twice that each time it freezes again, back to 30 s after
// 10 min without a freeze (a short dip costs little; a line that can't
// carry it isn't bounced up and down)
const CAP_FIRST = 30, CAP_MAX = 240, CAP_FORGET = 600;
function capInfo() {                    // the size held down and the s it is still held
  const [cn, at, secs] = (stGet('pytv.qcap', true) || '').split('@');
  const left = Number(secs || CAP_FIRST) - (Date.now() - Number(at || 0)) / 1000;
  return cn && left > 0 ? { name: cn, left } : null;
}
function capSet(q) {
  const [, at, secs] = (stGet('pytv.qcap', true) || '').split('@');
  const prev = Number(secs || 0), recent = at && Date.now() - Number(at) < (prev + CAP_FORGET) * 1000;
  const len = recent ? Math.min(CAP_MAX, Math.max(CAP_FIRST, prev * 2)) : CAP_FIRST;
  stSet('pytv.qcap', `${q}@${Date.now()}@${len}`, true);
  stSet('pytv.qgood', '');              // the size remembered: no longer proved
  return len;
}
// a computer that can't keep up, however good its line: pictures dropped.
// LAG_BAD of them in two spans of LAG_SPAN s running → a size smaller, now,
// down to LAG_FLOOR; the size that was too much waits LAG_FIRST s, LAG_MORE
// times that each time it is too much again (this browser: the next visit
// starts below it).  When no size is any smoother it isn't the size: back to
// the one it had, and left alone for LAG_MAX ('off').
const LAG_BAD = 0.15, LAG_SPAN = 5, LAG_FLOOR = 360, LAG_BETTER = 0.6;
const LAG_FIRST = 600, LAG_MORE = 6, LAG_MAX = 24 * 3600;
function lagInfo() {                    // the size held down (or 'off') and the s it is still held
  const [name, at, secs] = (stGet('pytv.qlag') || '').split('@');
  const left = Number(secs || 0) - (Date.now() - Number(at || 0)) / 1000;
  return name && left > 0 ? { name, left } : null;
}
function lagSet(q, secs) {
  const [, at, was] = (stGet('pytv.qlag') || '').split('@');
  const recent = at && Date.now() - Number(at) < (Number(was) + LAG_MAX) * 1000;
  const len = secs || (recent ? Math.min(LAG_MAX, Number(was) * LAG_MORE) : LAG_FIRST);
  stSet('pytv.qlag', `${q}@${Date.now()}@${len}`);
  return len;
}
// Before a bigger size, whatever the line: does this computer manage it?
//  - what the browser says of the size (mediaCapabilities: Chrome and Edge go
//    by how such videos ran on this computer before): not smooth – not tried
//  - how the size on screen runs: more than EASY of its pictures dropped –
//    no bigger one now.  Not enough seen yet: the step waits for it
// and just after a step up it is watched closely (LAG_NEW): too much is
// found in 2–4 s, not 10.
const EASY = 0.04, EASY_MIN = 30;       // share dropped; pictures seen at least
const LAG_NEW = 20, LAG_NEW_SPAN = 2, LAG_AWFUL = 0.35;   // s after the size on screen changed, s a span; one span of this is enough
S.tooBig = Infinity;                    // the lowest height the browser says isn't smooth
async function askBrowser() {
  const mc = navigator.mediaCapabilities;
  if (!mc || !mc.decodingInfo) return;
  for (const q of S.sched.qualities || []) {
    if (!q.height || q.height <= START_H) continue;
    try {
      const r = await mc.decodingInfo({ type: FEED ? 'media-source' : 'file', video: {
        contentType: `video/mp4; codecs="avc1.6400${q.height > 720 ? '28' : '1f'}"`, width: Math.round(q.height * 16 / 9), height: q.height,
        bitrate: Math.round((q.kbps || 2000) * 1000), framerate: 25 } });
      if (r.supported && !r.smooth) { S.tooBig = Math.min(S.tooBig, q.height); LOG(`${q.name}: not smooth on this computer, says the browser`); }
    } catch (_) { /* a browser that can't say */ }
  }
}
// true, false, or null: not seen enough yet
function easyNow() {
  const v = active;
  if (!v.getVideoPlaybackQuality) return true;
  const e = S.ease;
  if (!e || e.v !== v || e.size !== shownSize()) return null;
  const q = v.getVideoPlaybackQuality(), n = q.totalVideoFrames - e.n;
  if (n < EASY_MIN) return wallNow() - e.t > 5 ? true : null;     // (a browser that doesn't count them: no reason to wait)
  return (q.droppedVideoFrames - e.d) / n <= EASY;
}
// the size on screen
const shownSize = () => (active._feed ? String(active._feed.playing())
  : (/[?&]q=(\d+)/.exec(active.dataset.url || '') || [])[1] || 'source');
// every frame: the pictures dropped, counted while one video plays steadily
function lagCheck(t) {
  const v = active, on = S.lagSeen && t - S.lagSeen < 1;     // (the page was hidden: afresh)
  S.lagSeen = t;
  if (!S.qAuto || !v.getVideoPlaybackQuality) return;
  // the running count for easyNow: from 1 s into a start or a size on, the last 10–20 s
  const now = shownSize(), e = S.ease;
  if (!on || v._state !== 'playing' || v.paused || v.seeking || t - v._startWall < 1) S.ease = null;
  else if (!e || e.v !== v || e.size !== now || t - e.t > 20) {
    const q = v.getVideoPlaybackQuality();
    const half = e && e.v === v && e.size === now && e.mid;       // (goes on from its middle)
    S.ease = half ? { ...half, v, size: now } : { v, size: now, t, n: q.totalVideoFrames, d: q.droppedVideoFrames };
  } else if (!e.mid && t - e.t > 10) {
    const q = v.getVideoPlaybackQuality();
    e.mid = { t, n: q.totalVideoFrames, d: q.droppedVideoFrames };
  }
  if (now !== S.sizeSeen) { S.sizeSeen = now; S.sizeAt = t; }
  const fresh = t - (S.qUpAt || -1e9) < LAG_NEW + 10 && t - S.sizeAt < LAG_NEW;
  if (!on || v._state !== 'playing' || v.paused || v.seeking || v.readyState < 3 || standby._state !== 'idle' ||
      t - v._startWall < (fresh ? 1 : 3) || S.stalls.some((x) => t - x < LAG_SPAN)) { S.lag0 = null; return; }
  const a = S.lag0;
  if (a && a.v === v && t - a.t < (fresh ? LAG_NEW_SPAN : LAG_SPAN)) return;
  const q = v.getVideoPlaybackQuality(), n = q.totalVideoFrames, d = q.droppedVideoFrames, size = shownSize();
  S.lag0 = { v, t, n, d, size };
  if (!a || a.v !== v || a.size !== size || n - a.n < 20) return;
  lagSpan((d - a.d) / (n - a.n), size, fresh);
}
function lagSpan(share, size, fresh = false) {         // *share* of the pictures dropped at *size*, over one span
  if (share < LAG_BAD) { S.lagBad = 0; if (size === S.q) S.lagFrom = null; return; }
  LOG(`${(share * 100).toFixed(0)} % of the pictures dropped at ${size}`);
  const off = lagInfo();
  if (size !== S.q || (off && off.name === 'off')) { S.lagBad = 0; return; }    // (a smaller one is on its way)
  S.lagBad = (S.lagBad || 0) + 1;
  if (S.lagBad < 2 && !(fresh && share >= LAG_AWFUL)) return;
  S.lagBad = 0;
  const list = S.sched.qualities || [], i = list.findIndex((q) => q.name === S.q);
  const next = i >= 0 && list[i + 1];
  S.lagFrom = S.lagFrom || { q: S.q, share };
  if (next && next.height >= LAG_FLOOR) {
    S.q = next.name;
    LOG(`too much for this computer → ${S.q} (${list[i].name} held back ${lagSet(S.q)} s)`);
  } else if (share > S.lagFrom.share * LAG_BETTER) {
    if (S.q === S.lagFrom.q) { lagSet('off', LAG_MAX); return; }
    S.q = S.lagFrom.q;
    lagSet('off', LAG_MAX);
    LOG(`no smoother when smaller → ${S.q} again`);
  } else return;                        // better, and no smaller one to try
  S.upNow = S.q; S.upTries = 0;         // in the clip playing now (upgrade; with pieces: feedOpts.soon)
  S.lagAt = S.qDownAt = wallNow();
  S.qDownHold = 10;
  if (stGet('pytv.qgood')) stSet('pytv.qgood', `${S.q}@${Date.now()}`);
}
const START_H = 480;                   // the picture's height at the start (auto), any device
const SLOW_H = 360;                    // … on a line known to be slow:
const SLOW_FOR = 24 * 3600;            // s: START_H was too much for this browser's line lately (pytv.qslow)
// the biggest copy no taller than h, else the smallest there is (an index)
function atMost(list, h) {
  const j = list.findIndex((q) => q.height && q.height <= h);
  return j < 0 ? list.length - 1 : j;
}
// the time counted is the data's own: from each answer's start on,
// so a long way to the server (a slow first byte) isn't taken for a slow line
async function measureSpeed() {        // up to 3 MB in at most 2.5 s
  // piece by piece: the fetches are the test (lately: within 30 s)
  if (FEED && S.feedAt && wallNow() - S.feedAt < 30) return S.feedMbps;
  // not while the picture has little in hand (a phone's first seconds):
  // the test would take the line it needs – again shortly
  const v = active, b = v.buffered, ct = v.currentTime;
  let inHand = 0;
  for (let i = 0; i < b.length; i++) if (b.start(i) <= ct + 0.1 && b.end(i) > ct) inHand = b.end(i) - ct;
  if (inHand < Math.min(SPEED_IN_HAND, (v.duration || Infinity) - ct - 0.5)) return null;
  const t0 = performance.now();
  let bytes = 0, t1 = 0;                // the clock runs from the first answer's start
  const loading = () => S.phase !== 'normal' || active._state === 'cueing' || standby._state === 'cueing';
  let off = false;
  const one = async () => {
    const r = await fetch('/api/speed', { cache: 'no-store' });
    t1 = t1 || performance.now();
    const rd = r.body.getReader();
    for (;;) {
      const { done, value } = await rd.read();
      if (done) return;
      bytes += value.length;
      if (loading()) off = true;
      if (off || performance.now() - t0 > 2500) { rd.cancel(); return; }
    }
  };
  // three at once (a phone: two, 2 MB): beside the picture's own load one
  // alone gets half the line, and reads half its speed
  try {
    if (loading()) return null;
    await Promise.all(Array.from({ length: MOBILE ? 2 : 3 }, one));
  } catch (_) { return 0; }
  if (off) return null;                  // a channel change needs the line
  return bytes * 8 / 1e6 / Math.max(0.05, (performance.now() - t1) / 1000);
}
// a phone or tablet: no bigger than the smallest copy that fills its screen
const MOBILE = (navigator.userAgentData && navigator.userAgentData.mobile) ||
  /Mobi|Android|iPhone|iPad|iPod/i.test(navigator.userAgent) ||
  (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);   // iPad
// the best version this screen can use (an index in the list, best first):
// a phone or tablet the smallest version at least as tall as the picture
// is shown – held sideways, 16:9, in the screen's own points (not its
// device pixels: on a phone those would ask for 1080p) – and never less
// than the start (START_H), so a phone goes to 480p, however small, and a
// tablet to 720p; a computer what its screen
// shows sharp.  No better than a copy that already proved too much this
// visit (slowLine).  The list is already capped by the site's best picture.
function topIndex(list) {
  let top;
  if (MOBILE) {
    const long = Math.max(screen.width, screen.height), short = Math.min(screen.width, screen.height);
    const shown = Math.min(short, long * 9 / 16);
    top = 0;
    list.forEach((q, j) => { if ((q.height || Infinity) >= shown) top = j; });
    top = Math.min(top, atMost(list, START_H));
  } else {
    const screenPx = Math.min(screen.width, screen.height) * (devicePixelRatio || 1);
    top = list.findIndex((q) => !q.height || q.height <= screenPx * 1.1);
    if (top < 0) top = list.length - 1;
  }
  // a size that proved too much: no higher for a while (capInfo), then tried again
  const capped = capInfo();
  const cap = capped ? list.findIndex((q) => q.name === capped.name) : -1;
  const lag = lagInfo();               // … too much for this computer (lagSpan)
  const big = S.tooBig < Infinity ? list.findIndex((q) => q.height && q.height < S.tooBig) : -1;   // … or so the browser says (askBrowser)
  return Math.max(top, cap, big, lag ? list.findIndex((q) => q.name === lag.name) : -1);
}
// where auto stands: the version in use if it is still on offer and
// allowed, else where it starts
function autoQuality() {
  const list = S.sched.qualities || [];            // best first (originals, 1080, 720, 480, 360, 180)
  if (!list.length) return 'source';
  const i = list.findIndex((q) => q.name === S.q);
  return i >= topIndex(list) ? S.q : startQuality(list);
}
// the start: 480p on any device (the biggest copy no taller), no better
// than the screen or a size that just proved too much; 360p on a line
// known to be slow; the lightest on "save data" or a 2G/3G network
function startQuality(list) {
  const c = navigator.connection;
  // (and where the browser knows the line is under 1 Mbit/s: Chrome)
  if (c && (c.saveData || /(^|-)[23]g$/.test(c.effectiveType || '') || (c.downlink && c.downlink < 1))) {
    return list[list.length - 1].name;
  }
  // (not on Chrome's guess of the line: made from the page's first small
  // files it is often far too low – and a size too much is left at once)
  const slow = Date.now() - Number(stGet('pytv.qslow') || 0) < SLOW_FOR * 1000;
  let j = atMost(list, slow ? SLOW_H : START_H);
  // the size this browser's line proved lately: from there at once
  const [gq, gat] = (stGet('pytv.qgood') || '').split('@');
  const g = list.findIndex((q) => q.name === gq);
  if (g >= 0 && Date.now() - Number(gat || 0) < GOOD_FOR * 1000) j = Math.min(j, g);
  return list[Math.max(j, topIndex(list))].name;
}
// every so often: is the line good for a bigger size?  Two tests in a row
// that carry the next size up prove the line; it then goes as high as the
// slower of the two carries – several sizes at once on a fast line (from
// 180p straight to 720p, say), not one a minute.
let upPassed = 0, upPrev = 0, upFails = 0;   // tests in a row that were, the one before, fails in a row
let upWait = UP_EVERY;                 // s to the next test: doubles while the line fails
async function climb() {
  // sooner when it couldn't test yet, or after one pass (not with pieces:
  // their speed is the last fetch's, the same one twice proves nothing)
  let next = upWait;
  try { if (await climbOnce() === 'retry' || (upPassed === 1 && !active._feed)) next = 0.5; } finally { setTimeout(climb, next * 1000); S.testAt = wallNow() + next; }
}
async function climbOnce() {
  const list = S.sched.qualities || [];
  const i = list.findIndex((q) => q.name === S.q);
  const c = navigator.connection, t = wallNow();
  // "save data" on the phone, a 2G/3G network: stays light
  const thin = c && (c.saveData || /(^|-)[23]g$/.test(c.effectiveType || ''));
  if (!S.qAuto || thin || i <= topIndex(list)) { upPassed = 0; return; }
  // not while a channel change or a load is under way (it would take the line
  // from the clip being loaded) – try again shortly, keeping the score
  if (!S.started || document.hidden || S.phase !== 'normal' ||
      active._state === 'cueing' || standby._state === 'cueing') return 'retry';
  // calm: no stall for 30 s, a while since a step down (slowLine); how
  // long loads take is no reason to wait – the test measures the line
  const calm = wallNow() - (S.qDownAt || 0) > (S.qDownHold || 0) &&
    !S.stalls.some((x) => t - x < 30);
  if (!calm) { upPassed = 0; return 'retry'; }
  const next = list[i - 1];
  // the computer first: no use testing the line for a size it can't show
  const easy = easyNow();
  if (easy === null) return 'retry';
  if (!easy) { upPassed = 0; LOG(`no bigger than ${S.q}: pictures dropped already`); return; }
  const mbps = await measureSpeed();
  if (mbps === null) return 'retry';       // a channel change took the line
  S.mbps = mbps;
  if (S.phase !== 'normal' || active._state === 'cueing' || standby._state === 'cueing') return 'retry';
  // the line can't even carry the size it is on (with room to spare): a
  // lighter one at once, the picture still loading included
  // (kbps is the costliest clip's; pieces find out by themselves when one
  // comes too slowly: there only a line that is under it)
  if (S.mbps && S.mbps * 1000 < list[i].kbps * (active._feed ? 1.05 : 1.5) && S.q === list[i].name) {
    slowLine(`line ${S.mbps.toFixed(1)} Mbit/s`, false);
    if (S.q !== list[i].name && active._state === 'cueing') stop(active);
    upPassed = 0;
    upFails++;
    upWait = upFails < 2 ? UP_EVERY : Math.min(UP_SLOW, upWait * 2);
    return;
  }
  const ok = S.mbps >= next.kbps * UP_ROOM / 1000;
  const sure = S.mbps >= next.kbps * UP_ROOM * UP_SURE / 1000;   // no second test needed
  if (ok) { upPassed += 1; upFails = 0; } else { upPassed = 0; upFails += 1; }
  // a slow line: tested less and less often (each test takes some of it);
  // one failed test is retried at the usual interval before backing off
  upWait = upPassed || upFails < 2 ? UP_EVERY : Math.min(UP_SLOW, upWait * 2);
  LOG(`line ${S.mbps.toFixed(1)} Mbit/s for ${next.name} (${sure ? 'sure: one is enough' : `${upPassed}/2`})`);
  // two tests: the slower; one sure test: its speed with the same margin again
  const proven = upPassed >= 2 ? Math.min(S.mbps, upPrev) : S.mbps / UP_SURE;
  upPrev = S.mbps;
  if ((upPassed < 2 && !sure) || !S.qAuto || S.q !== list[i].name) return;
  upPassed = 0; upFails = 0;
  let j = i - 1;                        // the best the slower test carries, up to the screen's
  while (j - 1 >= topIndex(list) && list[j - 1].kbps * UP_ROOM / 1000 <= proven) j--;
  S.q = list[j].name;
  S.upNow = S.q; S.upTries = 0;         // and in the clip playing now (upgrade)
  S.qUpAt = wallNow();                  // a stall soon after: back down (stalled)
  stSet('pytv.qgood', `${S.q}@${Date.now()}`);   // the next visit starts there
  if (j <= atMost(list, START_H)) stSet('pytv.qslow', '');   // not a slow line (any more)
  LOG(`line proven → ${S.q}`);
}
// the size wanted (auto: what the line carries) – with pieces, the picture
// follows within the 30 s already loaded (feedText)
const qualityText = () => (S.q === 'source' ? 'original' : S.q + 'p') + (S.qAuto ? ' (auto)' : S.sched.tester ? ' (chosen)' : ' (link)');
// the setup page's "best picture": the originals, or no better than a copy
const maxIsSource = () => (S.sched.max_quality || 'source') === 'source';
function pickQuality(qs) {
  const list = (S.sched.qualities || []).map((q) => q.name);
  const forced = qs.get('q');
  askBrowser();
  setTimeout(climb, UP_FIRST * 1000);
  S.testAt = wallNow() + UP_FIRST;
  if (forced && (forced === 'source' && maxIsSource() || list.includes(forced))) { S.q = forced; S.qAuto = false; return; }
  S.qAuto = true;
  S.q = autoQuality();
}

// The setup page saved (or the server restarted): carry on with what is
// on offer now.  New channels, badges, looks: taken over in place, without
// a break unless this channel's own videos changed.  New player code: the
// page is loaded again.
let refreshing = false, pendingSettings = null;
async function newSettings(v) {
  const had = S.sched && S.sched.version;
  if (!had) return;
  if (refreshing) { pendingSettings = v; return; }   // after this one (a quick second Save)
  if (v.code && had.code && v.code !== had.code) {
    location.reload();
    return;
  }
  if (!v.v || v.v === had.v) return;
  refreshing = true;
  try {
    const r = await fetchT(S.schedUrl, 10000, { cache: 'no-store' });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const s = await r.json();
    const before = JSON.stringify(chanOf(S.ch) || null);
    S.sched = s;
    applyScreen(s.screen);
    applyStart(s.start_screen);
    S.cards = Object.values(s.channels)
      .filter((c) => c.card).map((c) => Object.assign(new Image(), { src: c.card }));
    const qBefore = S.q;
    const list = (s.qualities || []).map((q) => q.name);
    if (S.qAuto || (S.q !== 'source' && !list.includes(S.q)) || (S.q === 'source' && !maxIsSource())) {
      S.qAuto = true; S.q = autoQuality();           // the copies on offer may differ
    }
    if (!chanOf(S.ch)) { S.ch = chanList()[0]; tellCh(); }   // its channel is gone
    if (JSON.stringify(chanOf(S.ch) || null) !== before || S.q !== qBefore) {
      vids.forEach((x) => {                          // load the new clip now
        stop(x);
        x.dataset.key = '';
        if (x._feed) { dropFeed(x); x.dataset.url = ''; }   // its sizes may differ now
      });
    }
    clipRates.clear();
  } catch (_) {
    /* keep playing what we have */
  } finally {
    refreshing = false;
    const p = pendingSettings;
    pendingSettings = null;
    if (p) newSettings(p);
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
  S.feedOff = null;                    // the first tap: pieces tried again (see act)
  initAudio();
  if (actx.state !== 'running') actx.resume().catch(() => {});
  S.muted = false;
  vids.forEach((v) => { v.muted = wantMuted(v); });
  $('sound').classList.remove('on');
  pageSoundOn();
  if (!S.started) start();
}
// the start screen's look (the setup page: Look & fonts → Start screen)
function applyStart(s) {
  if (!s) return;
  const st = $('start'), ff = capFont(s.font);
  const bg = s.bg2 ? `linear-gradient(${s.bg}, ${s.bg2})` : s.bg;
  st.style.cssText = `--s-bg:${bg};--s-fg:${s.fg};--s-hint:${s.hint_color};--s-k:${(s.size || 100) / 100};` +
    (ff ? `--s-font:'${ff}', monospace;` : '');
  const box = st.firstElementChild;
  box.replaceChildren(document.createTextNode(s.title || ''));
  if (s.hint) box.append(Object.assign(document.createElement('small'), { textContent: s.hint }));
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

async function loadSchedule() {
  // the page asked for it already, beside the scripts (player.html)
  const early = window.EARLY;
  window.EARLY = null;
  if (early && S.schedUrl === '/api/schedule') {
    const s = await Promise.race([early, new Promise((ok) => setTimeout(ok, 10000, null))]);
    if (s) return s;
  }
  for (let n = 0; ; n++) {
    try {
      const r = await fetchT(S.schedUrl, 10000, { cache: 'no-store' });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return await r.json();
    } catch (e) {
      const wait = Math.min(15, 2 ** n);
      LOG(`schedule: ${e} – again in ${wait} s`);
      await new Promise((ok) => setTimeout(ok, wait * 1000));
    }
  }
}

async function main() {
  for (let i = 0; i < 200; i++) reanchor();
  setInterval(reanchor, 250);
  const qs = new URLSearchParams(location.search);
  const qch = (qs.get('ch') || '').trim();
  const named = qch && !/^\d+$/.test(qch);          // ?ch=<name>: a hidden channel
  // the hidden channels this viewer has opened, and the one this link opens
  const asked = [...new Set([...(named ? [qch] : []), ...seenHidden()])];
  S.schedUrl = '/api/schedule' + (asked.length ? '?hidden=' + encodeURIComponent(asked.join(',')) : '');
  // the schedule and the clock together: neither needs the other (the
  // clock: /api/time only; its tightest try is kept, so one slowed by the
  // schedule arriving meanwhile doesn't count)
  // neither failing is the end: the schedule is asked for again (1, 2, 4 …
  // 15 s apart), and without a clock measurement this device's own clock
  // is used until one succeeds (again in 5 s, then every minute)
  [S.sched] = await Promise.all([
    loadSchedule(),
    syncClock(0).catch((e) => LOG(`clock: ${e}`)),      // three tries: a visitor is waiting
  ]);
  setTimeout(() => syncClock().catch(() => {}), 5000);   // all ten, once it plays
  setInterval(() => syncClock().catch(() => {}), 60000);
  pickQuality(qs);
  logPath(qs);
  applyScreen(S.sched.screen);
  applyStart(S.sched.start_screen);

  const hiddenKey = named ? Object.keys(S.sched.channels).find((k) => S.sched.channels[k].hidden &&
    String(S.sched.channels[k].label).toLowerCase() === qch.toLowerCase()) : undefined;
  // captions shown?  ?cc=1/0 in the link, else this viewer's last choice
  // ("c"), else the site default (configure.py)
  const ccq = qs.get('cc'), ccs = stGet('pytv.captions');
  S.cc = ccq !== null ? ccq !== '0' : ccs !== null ? ccs === '1' : S.sched.captions_default !== false;
  S.cards = Object.values(S.sched.channels)        // preload card images
    .filter((c) => c.card).map((c) => Object.assign(new Image(), { src: c.card }));
  const want = named ? Number(hiddenKey) : Number(qch || S.sched.start_channel);
  if (named && hiddenKey) rememberHidden(S.sched.channels[hiddenKey].label);   // opened: this viewer's now
  // a link to a channel there isn't: the guide, if there is one
  const guide = qch ? chanList().find((k) => chanOf(k).guide && !chanOf(k).day) : undefined;
  S.ch = chanOf(want) ? want : guide ?? chanList()[0];
  S.overlayUntil = wallNow() + S.sched.overlay_duration;
  vids.forEach((v) => {
    v.preservesPitch = false;          // tiny rate trims: resample, don't stretch
    v.volume = S.volume;               // the viewer's last volume
    v._state = 'idle';
    v.addEventListener('waiting', () => stalled(v));
    v.addEventListener('progress', () => { v._prog = performance.now(); });   // data arriving (arm: not stuck)
    if (S.debug) {                     // jumps and ends, for the log
      v.addEventListener('seeking', () => LOG(`${v.id}${v === active ? '*' : ''} seeking → ${v.currentTime.toFixed(2)}`));
      v.addEventListener('ended', () => LOG(`${v.id}${v === active ? '*' : ''} ended @${v.currentTime.toFixed(2)}`));
    }
    watch(v);
  });

  try {
    // ?remote=<name>: this screen also takes commands sent to that name
    // (/action?cmd=…&to=<name>&key=… – the setup page's remote key)
    const dev = (qs.get('remote') || '').trim().slice(0, 40);
    const es = new EventSource(`/api/events?id=${PAGE_ID}&ch=${encodeURIComponent(chLabel())}` + (dev ? '&device=' + encodeURIComponent(dev) : ''));
    let opens = 0;
    es.onopen = () => { if (opens++) tellCh(); };      // connected again: its link still names the first channel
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
