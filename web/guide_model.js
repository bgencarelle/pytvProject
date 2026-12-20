/*
 * guide_model.js – what the guide channels show, without drawing it: the
 * scheduling rule (locate), and for the Guide and Today channels which
 * videos fall where, how much time is shown, which row is in the box,
 * how far the roll has gone, the day's hours and runs, the page.
 *
 * Both players use it: the browser (web/player.js draws it as HTML) and,
 * ported line for line, the local player (guide_model.py, drawn by
 * local_guide.py).  utilities/test_guide_conformance.py runs both on the
 * same schedule and fails on any difference – change one, change the other.
 *
 * A channel here is the schedule's (/api/schedule): files (null = a card),
 * durations_us, start_us, total_us, shift_us, names, listing, day_listing.
 * Times are epoch seconds; days and hours are this machine's local time.
 */
'use strict';
(function (root) {
  const SLOTS = [60, 120, 300, 600, 900, 1200, 1800, 3600];   // time columns, s
  const NICE_MIN = [5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240];   // "fit" spans, min
  const PICK_S = 8;          // the box shows each row in turn, this long
  const ROW_S = 3;           // the Guide's roll: a row every 3 s
  const DAY_PAGE_S = 20;     // Today: columns turn over every 20 s
  const DAY_ENTRY_S = 2.5;   // Today's roll: an entry every 2.5 s
  const DAY_HOLD_S = 4;      // … after holding still this long on tuning in

  // ── THE scheduling rule – port of ChannelManager.locate() ─────────────
  //   rel_us = (int((now - ref) * TICK_HZ) + shift_us) % total_us
  //   idx    = max(0, bisect_right(start_us, rel_us) - 1)
  //   return idx, rel_us - start_us[idx]
  function locate(chan, now, ref) {
    // whole µs: exact in a double (the shift is at most 30 days)
    let rel = (Math.trunc((now - ref) * 1000000) + (chan.shift_us || 0)) % chan.total_us;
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

  // the videos of *chan* between wall times ws and we: [{i, s, e}]
  function bars(chan, ws, we, ref, most = 300) {
    const out = [];
    if (!chan.total_us) return out;
    let [i, off] = locate(chan, ws, ref);
    let s = ws - off / 1e6;
    for (let n = 0; s < we && n < most; n++) {
      const e = s + chan.durations_us[i] / 1e6;
      out.push({ i, s, e });
      s = e;
      i = (i + 1) % chan.files.length;
    }
    return out;
  }

  // a video's words: its guide line(s), else its name; *day*: the day's guide's
  function words(chan, i, day) {
    const x = (day && chan.day_listing && chan.day_listing[i]) || (chan.listing && chan.listing[i]) ||
      (chan.names && chan.names[i]) || '';
    return x.split('\n').filter(Boolean);
  }

  // how much time the Guide shows ("fit": about five videos of the usual
  // length across, so their words have room) – *rows*: [{chan}]
  function spanOf(rows) {
    const ds = [];
    for (const r of rows) {
      r.chan.durations_us.forEach((d, i) => { if (r.chan.files[i] !== null && ds.length < 5000) ds.push(d / 1e6); });
    }
    ds.sort((a, b) => a - b);
    const med = ds.length ? ds[ds.length >> 1] : 300;
    return (NICE_MIN.find((m) => m * 60 >= med * 5) || 240) * 60;
  }
  const span = (setMin, rows) => (setMin ? setMin * 60 : spanOf(rows));

  // the time columns: a round length, about four across, from the one we are in
  function columns(sp, t) {
    const slot = SLOTS.reduce((best, x) => Math.abs(sp / x - 4) < Math.abs(sp / best - 4) ? x : best, SLOTS[0]);
    const cols = Math.max(2, Math.round(sp / slot));
    const s = cols * slot, ws = Math.floor(t / slot) * slot;
    return { slot, cols, span: s, ws, we: ws + s };
  }

  // a small screen (a phone: a few hundred points tall) reads closer than a
  // TV: the guides' words a little bigger there, up to 30 %
  const smallBoost = (H) => Math.min(1.3, Math.max(1, 480 / H));
  // the words' scale on a W×H screen: the setting (size, %) and the boost
  const scale = (size, H) => size / 100 * smallBoost(H);

  // the Guide's heights on an H tall screen (k: scale; n rows; the box or
  // not): title, the box, the times, the grid, a row – and does it roll
  function guideLayout(H, k, n, spotlight) {
    const pad = H * 0.025, headMax = H * 0.07 * k, headH = headMax * 1.4, timeH = H * 0.06;
    let infoH = spotlight && n ? H * 0.27 : 0;
    let gridH = H - pad - headH - infoH - timeH;
    let rowH = Math.min(H * 0.2, Math.max(H * 0.1, gridH / Math.max(1, n)));
    const roll = n * rowH > gridH + 1;               // too many: the grid rolls
    if (!roll) {                                     // few: what the rows leave goes to the box
      rowH = Math.min(H * 0.2, gridH / Math.max(1, n));
      const spare = gridH - n * rowH;
      if (infoH) { const more = Math.min(spare, H * 0.4 - infoH); infoH += more; gridH -= more; }
    }
    const fs = Math.min(rowH * 0.3 * k, rowH * 0.4);
    return { pad, headMax, headH, timeH, infoH, gridH, rowH, roll, fs };
  }

  // the row in the box, each in turn
  const pick = (t, n) => (n ? Math.floor(t / PICK_S) % n : -1);
  // how far the Guide's grid has rolled (px): rowH a row, n rows
  const rollY = (t, rowH, n) => (t * (rowH / ROW_S)) % (n * rowH);

  // a Guide row: the cells between ws and we.  Neighbours that share a line
  // (one person, many questions, or one question, many people) have it
  // once, across them all ("tops"); under it each its own line.
  // shared: -1 none, else which line (0/1) is shared.
  function rowCells(chan, ws, we, t, ref) {
    const bs = bars(chan, ws, we, ref).map((b) => ({ ...b, gap: chan.files[b.i] === null, w: words(chan, b.i) }));
    const real = bs.filter((b) => !b.gap && b.w.length > 1);
    let shared = -1;
    const same = [0, 1].map((n) => real.reduce((c, b, j) => c + (j && b.w[n] === real[j - 1].w[n] ? 1 : 0), 0));
    if (Math.max(...same) > 0) shared = same[1] > same[0] ? 1 : 0;
    // ◂ ▸: it began before, or goes on after, what is shown
    const mark = (s, e, text) => (s < ws ? '◂\u00a0' : '') + text + (e > we ? '\u00a0▸' : '');
    const tops = [], cells = [];
    if (shared >= 0) {
      const own = 1 - shared;
      for (let j = 0; j < real.length;) {
        let n = j + 1;
        while (n < real.length && real[n].w[shared] === real[j].w[shared]) n++;
        const l = Math.max(real[j].s, ws), e = Math.min(real[n - 1].e, we);
        if (e > l) {
          tops.push({ l, e, text: mark(real[j].s, real[n - 1].e, real[j].w[shared]),
            now: real[j].s <= t && t < real[n - 1].e });
        }
        j = n;
      }
      for (const b of bs) {
        const l = Math.max(b.s, ws), w = Math.min(b.e, we) - l;
        if (w <= 0 || b.gap) continue;
        const full = b.w.length < 2;
        cells.push({ l, w, full, now: b.s <= t && t < b.e, text: full ? mark(b.s, b.e, b.w.join('')) : b.w[own] });
      }
    } else {
      for (const b of bs) {
        const l = Math.max(b.s, ws), w = Math.min(b.e, we) - l;
        if (w <= 0 || b.gap) continue;
        const now = b.s <= t && t < b.e;
        if (b.w.length > 1) cells.push({ l, w, full: true, now, name: mark(b.s, b.e, b.w[0]), sub: b.w[1] });
        else cells.push({ l, w, full: true, now, text: mark(b.s, b.e, b.w.join('')) });
      }
    }
    return { shared, tops, cells };
  }

  // the box: one channel's video on now, and the next (a whole round at
  // most: short clips or a run of cards never hide what comes next)
  function nowNext(chan, t, ref) {
    const bs = bars(chan, t, t + 6 * 3600, ref, chan.files.length + 1).filter((b) => chan.files[b.i] !== null);
    const now = bs[0] && bs[0].s <= t ? bs[0] : null, next = bs.find((b) => b.s > t) || null;
    return { now, next };
  }

  // ── Today ─────────────────────────────────────────────────────────────
  // the day *t* is in: its midnight and the next, on this machine's clock
  function dayBounds(t) {
    const d0 = new Date(t * 1000); d0.setHours(0, 0, 0, 0);
    return { ds: d0.getTime() / 1000, de: new Date(d0.getFullYear(), d0.getMonth(), d0.getDate() + 1).getTime() / 1000 };
  }
  // its hours, each from its start to the next hour's (a DST day has 23 or 25)
  function dayHours(ds, de) {
    const hours = [];
    for (let h = ds; h < de - 1;) {
      const n = new Date(h * 1000); n.setHours(n.getHours() + 1, 0, 0, 0);
      hours.push({ s: h, e: Math.min(de, n.getTime() / 1000) });
      h = n.getTime() / 1000;
    }
    return hours;
  }
  // a channel's day as runs, not a line per video: the videos in a row that
  // share a line are one entry, that line alone; a channel with no shared
  // line keeps an entry per video, its two lines
  function dayRuns(chan, bs) {
    const ws = bs.map((b) => words(chan, b.i, true));
    const same = [0, 1].map((n) => ws.reduce((c, w, j) => c + (j && w.length > 1 && w[n] === ws[j - 1][n] ? 1 : 0), 0));
    const shared = Math.max(...same) > 0 ? (same[1] > same[0] ? 1 : 0) : -1;
    const out = [];
    for (let j = 0; j < bs.length;) {
      const w = ws[j];
      let n = j + 1;
      if (shared >= 0 && w.length > 1) while (n < bs.length && ws[n].length > 1 && ws[n][shared] === w[shared]) n++;
      if (n - j === 1) out.push({ s: bs[j].s, e: bs[j].e, top: w[0] || '', sub: w.slice(1).join(' – ') });
      else out.push({ s: bs[j].s, e: bs[n - 1].e, top: w[shared], sub: '' });
      j = n;
    }
    return out;
  }
  // per hour, per row: the runs that start in it – and the one still on
  // from before (only at midnight, or where nothing starts in the hour)
  function dayTable(rows, hours, ds, de, ref) {
    const per = hours.map(() => []);
    rows.forEach((r, ri) => {
      const runs = dayRuns(r.chan, bars(r.chan, ds, de, ref, 6000).filter((b) => r.chan.files[b.i] !== null));
      let j = 0;
      hours.forEach((hr, hi) => {
        const mine = [];
        while (j < runs.length && runs[j].e <= hr.s) j++;
        for (let q = j; q < runs.length && runs[q].s < hr.e; q++) if (runs[q].s >= hr.s) mine.push(runs[q]);
        if (j < runs.length && runs[j].s < hr.s && (hr.s === ds || !mine.length)) mine.unshift(runs[j]);
        per[hi][ri] = mine;
      });
    });
    return per;
  }
  // how many channel columns across a W×H screen (k: the words' size), and the page
  function dayPer(W, H, k, n) {
    const pad = H * 0.025, fs = H * 0.03 * k;
    return Math.max(1, Math.min(n, Math.floor((W - pad * 2) * 0.86 / Math.max(H * 0.36, fs * 13))));
  }
  const dayPage = (t, pages) => Math.floor(t / DAY_PAGE_S) % pages;
  // x as JS's x.toFixed(1) gives it, as a number (heights are kept so)
  const fixed1 = (x) => +x.toFixed(1);
  // Today's heights on an H tall screen (k: scale): the words, an entry
  // (two lines, or one with nothing under its line), each hour as tall as
  // its busiest channel (all of them, so pages keep the roll); where what is
  // on now starts (the highest entry on now: it may have started an hour or
  // two up), and does it roll
  function dayLayout(H, k, hours, t) {
    const pad = H * 0.025, fs = H * 0.03 * k, entH = fs * 2.45, entH1 = fs * 1.75, hourPad = fs * 0.3;
    const hOf = (b) => b.sub ? entH : entH1;
    let total = 0, nowTop = null;
    const hh = [];
    for (const hr of hours) {
      const h = Math.max(entH1, ...hr.per.map((x) => x.reduce((a, b) => a + hOf(b), 0))) + hourPad;
      for (const x of hr.per) {
        let y = total;
        for (const b of x) {
          if (b.s <= t && t < b.e && (nowTop === null || y < nowTop)) nowTop = y;
          y += hOf(b);
        }
      }
      hh.push(h);
      total += h;
    }
    const headH = H * 0.1 * Math.min(k, 1.4), colH = H * 0.075 * Math.min(k, 1.4);
    const bodyH = H - pad - headH - colH;
    const hs = hh.map(fixed1), tops = [];
    hs.reduce((y, h) => (tops.push(y), y + h), 0);
    return { pad, fs, entH, entH1, hourPad, hh, total, nowTop: nowTop || 0, headH, colH, bodyH,
      hs, tops, h: hs.reduce((a, b) => a + b, 0), roll: total > bodyH + 1 };
  }
  // how far Today has rolled (px): from *top* (what was on when tuned in at
  // *t0*), still for a moment, then an entry (entH px) every 2.5 s, round a day *h* tall
  const dayRollAt = (t, t0, top, entH, h) => ((top || 0) + Math.max(0, t - t0 - DAY_HOLD_S) * (entH / DAY_ENTRY_S)) % h;

  const api = { SLOTS, NICE_MIN, PICK_S, ROW_S, DAY_PAGE_S, DAY_ENTRY_S, DAY_HOLD_S,
    locate, bars, words, spanOf, span, columns, smallBoost, scale, guideLayout, pick, rollY, rowCells, nowNext,
    dayBounds, dayHours, dayRuns, dayTable, dayPer, dayPage, fixed1, dayLayout, dayRollAt };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.PyGuide = api;
})(typeof window !== 'undefined' ? window : globalThis);
