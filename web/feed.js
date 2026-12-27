/*
 * PyTV: a clip's lighter copies played piece by piece (Media Source), so
 * the picture can change size in the middle of a clip without a stop.
 *
 * The copies (utilities/web_copies.py) are fragmented MP4: a small header
 * (ftyp, moov) and a table of their one-second pieces (sidx), the pieces'
 * keyframes on the same seconds in every size.  This fetches the header,
 * then a few seconds of pieces at a time (byte ranges of the same files the
 * player otherwise loads whole), from whichever size the player wants now,
 * up or down, from the next piece on.  (Between 480p and 360p the sound
 * changes too – 360p and 180p carry their own – which may click once.)
 * The video element behaves as with a whole file (seeking, readyState,
 * 'ended'), so the player's cue & fire and sync work as they are.
 * Anything it can't play (not fragmented, a codec the browser lacks) is
 * handed back, and the player loads that clip whole.
 */
'use strict';
(function () {
  const MS = window.MediaSource;        // (Apple's browsers play HLS instead: player.js)
  const AHEAD = 30;         // s of picture kept ready ahead
  const BEHIND = 20;        // s kept behind (going back a little); older is let go
  const CHUNK = 4;          // s per request at least (the first after a seek: one piece, then doubling)
  const REFILL = 15;        // s ahead when a full buffer is topped up again – in one go, not
                            // 4 s every 4 s: a small fetch after an idle moment never reaches
                            // the line's speed (TCP starts slow again), so a small size made
                            // the line look as slow as its own bitrate and it never stepped up
  const CHUNK_BYTES = 1 << 20;   // bytes per request aimed at (up to the room left)
  const RATE_MIN = 1 << 18;      // a fetch this big at least counts for the line's speed
  const FETCH_S = 2;             // …and no more than the line (as measured) brings in this long
  const ANSWER_S = 12;      // s with no answer or no data: a fetch let go and tried again
  const UP_KEEP = 3;        // s of the smaller size kept on a step up (the rest fetched again)
  const HEAD_GUESS = 65536; // the header and piece table, a clip of unknown length: 44 KB for half an hour
  const START_LEFT = 0.6;   // s of picture in hand at least at a start
  const START_MS = 700, START_ROOM = 1.3;   // the first piece: judged after this long; too big when it takes this × its own length
  const MOOV_MAX = 262144;  // a bigger header: an ordinary MP4 (an original), not pieces

  let quick = 0;             // Mbit/s: the last fetch, a small one too (how much to ask for while little is in hand)
  let firstByte = Infinity;  // s: the quickest answer seen (the way there and back)
  const fourcc = (u8, p) => String.fromCharCode(u8[p], u8[p + 1], u8[p + 2], u8[p + 3]);
  const hex2 = (n) => n.toString(16).padStart(2, '0');
  const find = (u8, a, b, tag) => {
    for (let i = a; i + 4 <= b; i++) if (u8[i] === tag.charCodeAt(0) && fourcc(u8, i) === tag) return i;
    return -1;
  };

  // the audio codec of an 'esds' box (its type at *i*), e.g. mp4a.40.2
  function esdsCodec(u8, dv, i) {
    const end = i - 4 + dv.getUint32(i - 4);
    let p = i + 8;                                   // type, version and flags
    const desc = () => {
      const tag = u8[p++];
      for (let k = 0; k < 4 && p < end; k++) if (!(u8[p++] & 0x80)) break;
      return tag;
    };
    if (desc() !== 3) return null;
    p += 2;
    const fl = u8[p++];
    if (fl & 0x80) p += 2;
    if (fl & 0x40) p += u8[p] + 1;
    if (fl & 0x20) p += 2;
    if (desc() !== 4) return null;
    const oti = u8[p];
    p += 13;
    if (oti !== 0x40) return 'mp4a.' + oti.toString(16).toUpperCase();   // mp3: mp4a.6B / 69
    if (p >= end || desc() !== 5) return 'mp4a.40.2';
    let aot = u8[p] >> 3;
    if (aot === 31) aot = 32 + (((u8[p] & 7) << 3) | (u8[p + 1] >> 5));
    return 'mp4a.40.' + aot;
  }

  /** The header of a copy: {init, t0[], off[], size[], dur, mime, sound},
   * {need: bytes} to read more first, or {bad: why}. */
  function parseHead(buf) {
    const u8 = new Uint8Array(buf), dv = new DataView(buf), len = u8.length;
    let p = 0, moov = null, sidx = null;
    for (;;) {
      if (p + 8 > len) return { need: p + 16 };
      let size = dv.getUint32(p), hdr = 8;
      const type = fourcc(u8, p + 4);
      if (size === 1) {
        if (p + 16 > len) return { need: p + 16 };
        size = dv.getUint32(p + 8) * 2 ** 32 + dv.getUint32(p + 12);
        hdr = 16;
      }
      if (type === 'moof' || type === 'mdat' || size < 8) break;
      if (type === 'moov' && size > MOOV_MAX) return { bad: 'not in pieces (a whole MP4)' };
      if (p + size > len) return { need: p + size };
      if (type === 'moov') moov = { p, size };
      else if (type === 'sidx' && !sidx) sidx = { p, size, hdr };
      p += size;
    }
    if (!moov || !sidx) return { bad: 'not in pieces' };
    const mEnd = moov.p + moov.size;
    if (find(u8, moov.p, mEnd, 'mvex') < 0) return { bad: 'not in pieces' };
    // the codecs, for the browser
    const avc = find(u8, moov.p, mEnd, 'avcC');
    if (avc < 0) return { bad: 'not H.264' };
    const codecs = [`avc1.${hex2(u8[avc + 5])}${hex2(u8[avc + 6])}${hex2(u8[avc + 7])}`];
    const es = find(u8, moov.p, mEnd, 'esds'), op = find(u8, moov.p, mEnd, 'dOps');
    if (es >= 0 || op >= 0) codecs.push(es >= 0 ? esdsCodec(u8, dv, es) || 'mp4a.40.2' : 'opus');
    // the pieces: where each is, and when it starts
    let o = sidx.p + sidx.hdr;
    const ver = u8[o];
    const ts = dv.getUint32(o + 8);
    o += 12;
    let ept, first;
    if (ver === 0) { ept = dv.getUint32(o); first = dv.getUint32(o + 4); o += 8; }
    else {
      ept = dv.getUint32(o) * 2 ** 32 + dv.getUint32(o + 4);
      first = dv.getUint32(o + 8) * 2 ** 32 + dv.getUint32(o + 12);
      o += 16;
    }
    const n = dv.getUint16(o + 2);
    o += 4;
    const t0 = [], off = [], sz = [];
    let at2 = sidx.p + sidx.size + first, t = ept / ts;
    for (let k = 0; k < n; k++, o += 12) {
      const ref = dv.getUint32(o);
      if (ref & 0x80000000) return { bad: 'nested piece table' };
      t0.push(t); off.push(at2); sz.push(ref & 0x7fffffff);
      at2 += ref & 0x7fffffff;
      t += dv.getUint32(o + 4) / ts;
    }
    if (!n) return { bad: 'no pieces' };
    return { init: buf.slice(0, mEnd), t0, off, size: sz, dur: t,
             mime: `video/mp4; codecs="${codecs.join(', ')}"` };
  }

  class Feed {
    /** o: want() the size wanted now, rungs() the sizes (best first),
     * idle() (element stopped: fetch nothing), onScreen(), rate(mbit/s)
     * (each fetch's speed), low(r) (running short: the line slower than
     * size r), progress(), fail(why, lasting), log(...) */
    constructor(v, base, o) {
      Object.assign(this, { v, base, o, heads: new Map(), rung: null, mime: null, sb: null,
                            nextT: 0, gen: 0, busy: false, dead: false, ac: null, pieces: 1,
                            started: false, errors: 0, waitUntil: 0, waiters: [], spans: [] });
      this.ms = new MS();
      this.url = URL.createObjectURL(this.ms);
      this.on = {
        seeking: () => this.seeked(),
        timeupdate: () => this.pump(),
        error: () => { if (v.error && !this.dead) this.fail(`the browser could not play it (${v.error.code})`, true); },
      };
      for (const [k, f] of Object.entries(this.on)) v.addEventListener(k, f);
      this.timer = setInterval(() => this.pump(), 500);
      this.stage = 'opening';                          // how far it got (the info panel)
      this.ms.addEventListener('sourceopen', () => this.open().catch((e) => {
        this.stage = `failed: ${e}`;
        this.fail(String(e), false);
      }), { once: true });
      v.src = this.url;
      // a Media Source that never opens: whole files
      // instead, until the next tap ('visit': player.js)
      this.openT = setTimeout(() => {
        if (this.stage === 'opening') this.fail('never opened (3 s)', 'visit');
      }, 3000);
    }

    src(r) { return `${this.base}?q=${r}`; }

    /** a size's header, fetched once (a promise; .val once there) */
    head(r) {
      let h = this.heads.get(r);
      if (!h) {
        h = { val: null };
        h.p = (async () => {
          const secs = this.o.secs ? this.o.secs() : 0;      // (12 bytes a piece and track, a piece a second)
          let want = secs ? Math.min(HEAD_GUESS, 4096 + Math.ceil(secs * 26)) : HEAD_GUESS;
          for (let k = 0; k < 3; k++) {
            const res = await fetch(this.src(r), { headers: { Range: `bytes=0-${want - 1}` } });
            if (!res.ok) throw new Error(`header: HTTP ${res.status}`);
            const got = parseHead(await res.arrayBuffer());
            if (got.need) { want = got.need; continue; }
            got.etag = res.headers.get('ETag');
            got.rung = r;
            h.val = got;
            setTimeout(() => this.pump(), 0);            // a size waited for is here
            return got;
          }
          return { bad: 'header too big' };
        })();
        h.p.catch(() => this.heads.delete(r));          // asked again next time
        this.heads.set(r, h);
      }
      return h.p;
    }
    ready(r) { const h = this.heads.get(r); if (!h) this.head(r).catch(() => {}); return h ? h.val : null; }

    append(buf) {
      return new Promise((ok, bad) => {
        const sb = this.sb;
        const off = () => { sb.removeEventListener('updateend', done); sb.removeEventListener('error', fail); };
        const done = () => { off(); ok(); };
        const fail = () => { off(); bad(new Error('append failed')); };
        sb.addEventListener('updateend', done);
        sb.addEventListener('error', fail);
        try { sb.appendBuffer(buf); } catch (e) { off(); bad(e); }
      });
    }
    remove(a, b) {
      return new Promise((ok) => {
        const sb = this.sb;
        if (b <= a || sb.updating) return ok();
        sb.addEventListener('updateend', ok, { once: true });
        try { sb.remove(a, b); } catch (_) { ok(); }
      });
    }

    async open() {
      clearTimeout(this.openT);
      const r = this.o.want();
      this.stage = `header ${r}p`;
      const h = await this.head(r);
      if (this.dead) return;
      this.stage = h.bad ? `header ${r}p: ${h.bad}` : `start ${r}p`;
      if (h.bad) return this.fail(h.bad, true);
      if (!MS.isTypeSupported(h.mime)) return this.fail(`this browser lacks ${h.mime}`, true);
      this.sb = this.ms.addSourceBuffer(h.mime);
      this.mime = h.mime;
      this.rung = r;
      await this.append(h.init);
      if (this.dead) return;
      try { this.ms.duration = h.dur; } catch (_) { /* fine: the pieces set it */ }
      this.stage = 'pieces';
      this.o.progress();
      // the player seeks to where it starts (cue) just after this: fetched
      // from there, not first from the start
      setTimeout(() => { this.started = true; this.pump(); }, 60);
    }

    /** where the buffered data that *t* is in ends (null: not buffered).
     * A little slack before a range: a clip's first piece may start a
     * frame late (Safari: 0.02–0.08 s, its own take on the copies' timing) */
    bufEnd(t, slack = 0.1) {
      const b = this.buffered();
      for (let i = 0; b && i < b.length; i++) if (b.start(i) <= t + slack && b.end(i) > t) return b.end(i);
      return null;
    }
    /** the source buffer's ranges – null without one, and when the media
     * source is gone (a picture the browser couldn't decode, the element
     * given another source): then reading them throws, the feed is of no
     * more use and goes (fail: the player loads the clip again) */
    buffered() {
      if (!this.sb || this.dead) return null;
      try {
        return this.sb.buffered;
      } catch (e) {
        setTimeout(() => this.fail(`the media source closed (${e && e.name})`, !!this.v.error), 0);
        return null;
      }
    }
    /** the data at *t* is in: by the browser's word, or a piece fetched for
     * it is (and the browser holds data just after – not let go since) */
    has(t) {
      if (this.bufEnd(t) !== null) return true;
      return this.spans.some((x) => x.a <= t + 0.001 && t < x.b) && this.bufEnd(t + 0.5, 0.5) !== null;
    }
    ahead() { const t = this.v.currentTime, e = this.bufEnd(t, 0.25); return e === null ? 0 : e - t; }
    /** Mbit/s of the last fetch */
    quick() { return quick; }
    /** the size of the picture at the play point (the pieces there) */
    playing() {
      const t = this.v.currentTime, x = this.spans.find((y) => y.a <= t + 0.001 && t < y.b);
      return x ? x.r : this.rung;
    }
    static at(h, t) {                                  // the piece *t* is in
      let lo = 0, hi = h.t0.length - 1;
      while (lo < hi) { const m = (lo + hi + 1) >> 1; if (h.t0[m] <= t + 0.001) lo = m; else hi = m - 1; }
      return lo;
    }

    /** The pieces at *t* first; resolves once they are in.  Firefox seeks
     * a Media Source only into data it has: with none it ignores the seek,
     * with some elsewhere it hangs "seeking" – so the player seeks after
     * this (cue).  The other browsers don't mind. */
    goTo(t) {
      const h = this.ready(this.rung);
      if (this.dead || !h || this.has(t)) return Promise.resolve();
      const k = Feed.at(h, t);
      if (!this.coming(h, k)) {
        this.gen++;
        if (this.ac) this.ac.abort();
        this.nextT = h.t0[k];
        this.pieces = this.first(h, k, t);
      }
      this.started = true;
      return new Promise((ok) => { this.waiters.push({ t, ok }); this.pump(); });
    }
    /** s to fetch first for a start at *t*, in piece *k*: that piece – and the
     * next when little of it is left (it would run out at once) */
    first(h, k, t) { return k + 1 < h.t0.length && h.t0[k + 1] - t < START_LEFT ? h.t0[k + 1] - h.t0[k] + 0.5 : 1; }

    /** piece *k* is in the fetch under way, and that is nearly in or little
     * more than the piece: waited for, not asked for again */
    coming(h, k) {
      const f = this.flight;
      return !!f && this.busy && f.gen === this.gen && f.r === this.rung && k >= f.k && k <= f.j &&
        f.bytes - f.got <= 2 * h.size[k];
    }
    arrived() {
      this.waiters = this.waiters.filter((w) => (this.has(w.t) ? (w.ok(), false) : true));
    }

    /** fetch nothing more, and let go of what is under way (*on* false: go on) –
     * a clip left or stopped doesn't take the line the next one needs */
    rest(on) {
      if (this.dead || !!this.resting === on) return;
      this.resting = on;
      if (on) { if (this.ac) this.ac.abort(); } else this.pump();
    }

    seeked() {
      if (this.dead || !this.sb) return;
      const h = this.ready(this.rung);
      if (!h) return;
      const t = this.v.currentTime, end = this.bufEnd(t);
      const here = end !== null && end - t > 0.02;     // on from the end of what is there
      const k = here ? Feed.at(h, end - 0.25) + 1 : Feed.at(h, t);
      if (!(k < h.t0.length && this.coming(h, k))) {
        this.gen++;                                    // a fetch under way is for the old place
        if (this.ac) this.ac.abort();
        this.nextT = k < h.t0.length ? h.t0[k] : h.dur;
        if (!here) this.pieces = this.first(h, k, t);  // a quick start: one piece first
        else if (end - t < 0.5) this.pieces = 1;
      }
      this.started = true;
      this.pump();
    }

    /** the size for the next pieces */
    pick() {
      const list = this.o.rungs(), cur = this.rung, want = this.o.want();
      if (!list.includes(want) || want === cur) return cur;   // the originals (no pieces): as it is
      // the size wanted, from the next piece: once its header is in (pump
      // waits for it), and only with the same tracks (a copy without sound
      // can't follow one with it)
      const h = this.ready(want), mine = this.ready(cur);
      if (!h) return want;
      if (h.bad || (mine && h.mime.split(',').length !== mine.mime.split(',').length)) return cur;
      return want;
    }

    async pump() {
      if (this.dead || !this.sb || !this.started || this.busy || this.resting || this.o.idle()) return;
      if (performance.now() < this.waitUntil) return;
      const t = this.v.currentTime;
      const cur = this.ready(this.rung);
      if (!cur) return;
      // all of it is there – unless what is still to play is wanted smaller
      // now (a slow computer): fetched again in that size
      const again = this.o.soon?.() && this.pick() !== this.rung && cur.dur - t > UP_KEEP + 3;
      if (this.nextT >= cur.dur - 0.01 && !again) {
        if (this.ms.readyState === 'open' && !this.sb.updating && this.bufEnd(t) !== null) {
          try { this.ms.endOfStream(); } catch (_) { /* busy: next time */ }
        }
        return;
      }
      const end = this.bufEnd(t);
      const ahead = end === null ? 0 : end - t;
      if (ahead > AHEAD) this.full = true;
      if (this.full && ahead > REFILL && this.pick() === this.rung) return;   // a size change: at once
      this.full = false;
      this.busy = true;
      const gen = this.gen;
      let more = false;                                // got some: straight on to the next
      try {
        const r = this.pick();
        const h = r === this.rung ? cur : this.ready(r);
        if (!h || h.bad) return;
        if (r !== this.rung) {                         // another size: its header first
          // a step up: what is loaded past the next few seconds is the
          // smaller size – let it go and fetch it again bigger (the line
          // has just proved it can), or the better picture waits 30 s
          const list = this.o.rungs();
          // (or a step down for a slow computer: the same, at once)
          if (list.indexOf(r) < list.indexOf(this.rung) || this.o.soon?.()) {
            const cut = h.t0[Feed.at(h, this.v.currentTime + UP_KEEP) + 1];
            if (cut !== undefined && this.nextT > cut + 1) {
              await this.remove(cut, Math.max(this.ms.duration || 0, this.nextT) + 1);
              if (gen !== this.gen) return;
              this.spans = this.spans.filter((x) => x.a < cut).map((x) => (x.b > cut ? { ...x, b: cut } : x));
              this.nextT = cut;
            }
          }
          if (h.mime !== this.mime && this.sb.changeType) this.sb.changeType(h.mime);
          await this.append(h.init);
          // what the buffer has now – set before anything else: a feed that
          // went on believing the old size would add its pieces after the
          // new size's header
          const was = this.rung;
          this.rung = r;
          this.mime = h.mime;
          if (this.dead || gen !== this.gen) return;   // gone, or sent elsewhere: no fetch for nothing
          this.o.log(`feed: ${was}p → ${r}p at ${this.nextT.toFixed(0)} s`);
        }
        // how much: one piece first after a seek, then doubling (a quick
        // start); after that about CHUNK_BYTES, at least CHUNK s, and no
        // further than the buffer's room (AHEAD + CHUNK)
        const k = Feed.at(h, this.nextT);
        let j = k, bytes = h.size[k];
        const room = Math.max(CHUNK, t + AHEAD + CHUNK - h.t0[k]);
        // (next to nothing in hand: one piece, or the picture waits for them all)
        const most = Math.min(ahead < START_LEFT ? this.first(h, k, Math.max(t, h.t0[k])) : this.pieces, room);
        const mbps = this.o.mbps ? this.o.mbps() : 0;
        // never under RATE_MIN: smaller fetches don't count for the speed,
        // so a low estimate could never rise again
        const aim = mbps ? Math.max(RATE_MIN, Math.min(CHUNK_BYTES, mbps * 1e6 / 8 * FETCH_S)) : CHUNK_BYTES;
        const next = () => h.t0[j + 1] - h.t0[k];
        // little in hand: no more than arrives well before that runs out
        // (all of a fetch counts only once it is in)
        const inTime = (b) => !quick || ahead > 2 * CHUNK || b * 8 / 1e6 / quick + Math.min(firstByte, 1) < ahead * 0.7;
        while (j + 1 < h.t0.length && next() < most && (bytes < aim || next() < CHUNK) &&
               (ahead < 0.05 || inTime(bytes + h.size[j + 1]))) bytes += h.size[++j];
        this.pieces = Math.min(AHEAD, this.pieces * 2);
        this.ac = new AbortController();
        this.flight = { gen, r, k, j, bytes, got: 0, secs: (j + 1 < h.t0.length ? h.t0[j + 1] : h.dur) - h.t0[k] };
        const t0 = performance.now();
        // no answer in ANSWER_S: given up and tried again (an error, not a
        // seek's abort) – a hung request never holds the feed
        this.late = false;
        const hold = setTimeout(() => { this.late = true; this.ac.abort(); }, ANSWER_S * 1000);
        let res;
        try {
          res = await fetch(this.src(r), {
            headers: { Range: `bytes=${h.off[k]}-${h.off[j] + h.size[j] - 1}`, 'If-Range': h.etag || '' },
            cache: 'no-store', signal: this.ac.signal });
        } finally { clearTimeout(hold); }
        if (res.status === 200) {                      // the copy changed on the server
          this.ac.abort();
          return this.fail('the copy changed', false);
        }
        if (res.status !== 206) throw new Error(`HTTP ${res.status}`);
        const t1 = performance.now();
        // read as it comes: a fetch that won't be done before the picture
        // runs out (the line just got worse) is let go, and a smaller size
        // asked for at once – not found out only at its end
        const data = await this.body(res, bytes, r, t0);
        const t2 = performance.now();
        if (gen !== this.gen || this.dead) return;     // sought elsewhere meanwhile
        if (!data) { this.pieces = 1; more = true; return; }   // given up: smaller, now
        // the line's speed: the whole fetch less the quickest answer seen
        // (the way there and back) – not the body alone: a reply held
        // back and then handed over at once (a proxy, Chrome's throttling)
        // would look endlessly fast
        firstByte = Math.min(firstByte, (t1 - t0) / 1000);
        const busy = Math.max((t2 - t1) / 1000, (t2 - t0) / 1000 - firstByte);
        if (data.byteLength >= 16384) quick = data.byteLength * 8 / 1e6 / Math.max(busy, 0.005);
        if (data.byteLength >= RATE_MIN && busy > 0.005) this.o.rate(data.byteLength * 8 / 1e6 / busy);
        // the fetch took longer than the picture it brought: this size is
        // more than the line carries
        const got = (j + 1 < h.t0.length ? h.t0[j + 1] : h.dur) - h.t0[k];
        const behind = (t2 - t0) / 1000 > got * 0.8;
        const left = this.ahead();                     // before this fetch is added
        try {
          await this.append(data);
        } catch (e) {
          if (!e || e.name !== 'QuotaExceededError') throw e;
          await this.remove(0, this.v.currentTime - 5);   // full: let more of the past go
          await this.append(data);
        }
        if (gen !== this.gen) return;
        this.nextT = j + 1 < h.t0.length ? h.t0[j + 1] : h.dur;
        this.spans = this.spans.filter((x) => x.b > this.v.currentTime - BEHIND - 5 && (x.b <= h.t0[k] || x.a >= this.nextT));
        this.spans.push({ a: h.t0[k], b: this.nextT, r });
        this.errors = 0;
        more = true;
        this.arrived();
        this.o.progress();
        const now = this.v.currentTime;
        const b = this.buffered();
        if (b && b.length && b.start(0) < now - BEHIND - 5) await this.remove(0, now - BEHIND);
        // in use (on screen or cued), short of data, and the line slower
        // than this size
        if (this.o.onScreen() && left < REFILL && behind) this.o.low(r, quick);
      } catch (e) {
        if (e && e.name === 'AbortError' && !this.late) return;
        if (this.late) { this.late = false; e = new Error(`no answer in ${ANSWER_S} s`); }
        // the media source gone (a picture the browser couldn't decode, the
        // element given another source): no use trying again – the clip
        // whole from now on if the browser said it can't play it
        if (this.ms.readyState === 'closed' || !this.v.src && !this.v.srcObject) {
          return this.fail(`the media source closed (${e && e.name})`, !!this.v.error);
        }
        if (++this.errors >= 5) return this.fail(`pieces: ${e}`, true);   // this clip whole from now on
        this.waitUntil = performance.now() + 1000 * this.errors;   // a moment, then again
        this.o.log(`feed: ${e} – again in ${this.errors} s`);
      } finally {
        this.busy = false;
        // more to get, or this fetch was for a place left meanwhile: on
        if ((more || gen !== this.gen) && !this.dead) setTimeout(() => this.pump(), 0);
      }
    }

    /** a reply's body, or null when given up as too slow (see pump) */
    async body(res, total, r, t0) {
      const rd = res.body && res.body.getReader ? res.body.getReader() : null;
      if (!rd) return res.arrayBuffer();
      const parts = [];
      let got = 0, gaveUp = false, stuck = false, lastAt = performance.now(), firstAt = 0;
      const watch = setInterval(() => {
        // nothing arriving for ANSWER_S: let go and tried again – also at
        // the smallest size, where "too slow" below waits it out
        if (performance.now() - lastAt > ANSWER_S * 1000) {
          stuck = true;
          clearInterval(watch);
          rd.cancel().catch(() => {});
          return;
        }
        const s = (performance.now() - t0) / 1000, left = this.ahead();
        // the start (nothing to play yet): this size's piece comes slower
        // than it plays – a size the line carries now, not after it
        const f = this.flight, since = performance.now() - firstAt;
        if (f && firstAt && left < 0.1 && this.v.readyState < 3 && since > START_MS && got >= 8192) {
          const mbps = got * 8 / 1e3 / since;
          if ((total - got) * 8 / 1e6 / mbps > 0.5 && total * 8 / 1e6 / mbps > f.secs * START_ROOM) {
            this.o.rate(mbps);
            this.o.low(r, mbps);
            if (this.o.want() === r) return;
            gaveUp = true;
            this.o.log(`feed: ${r}p too slow to start (${mbps.toFixed(1)} Mbit/s) – smaller`);
            rd.cancel().catch(() => {});
            return;
          }
        }
        // only for the picture playing (not the start, not the next clip
        // loading behind it), past the first seconds, and only when it
        // would really run out before this fetch is in
        if (s < 3 || this.v.paused || this.v.readyState < 3 || this.o.idle() || left > REFILL) return;
        const eta = (total - got) * s / Math.max(got, 1);   // at the speed so far
        if (eta < left + 1) return;
        if (got >= 32768) this.o.rate(got * 8 / 1e6 / s);   // what the line does now
        this.o.low(r, got >= 32768 ? got * 8 / 1e6 / s : 0);
        if (this.o.want() === r) return;                 // no smaller size: wait it out
        gaveUp = true;
        this.o.log(`feed: ${r}p too slow (${(got / 1024).toFixed(0)} of ${(total / 1024).toFixed(0)} KB in ${s.toFixed(1)} s) – smaller`);
        rd.cancel().catch(() => {});
      }, 250);
      try {
        for (;;) {
          const { done, value } = await rd.read();
          if (done) break;
          parts.push(value);
          got += value.byteLength;
          firstAt = firstAt || performance.now();
          if (this.flight) this.flight.got = got;
          lastAt = performance.now();
        }
      } catch (e) {
        if (!gaveUp && !stuck) throw e;
      } finally {
        clearInterval(watch);
      }
      if (stuck) throw new Error(`no data for ${ANSWER_S} s (${got} of ${total} bytes)`);
      if (gaveUp || got < total) {
        if (gaveUp) return null;
        throw new Error(`cut short (${got} of ${total} bytes)`);
      }
      const out = new Uint8Array(got);
      let at = 0;
      for (const p of parts) { out.set(p, at); at += p.byteLength; }
      return out.buffer;
    }

    destroy() {
      if (this.dead) return;
      this.dead = true;
      if (this.ac) this.ac.abort();
      clearInterval(this.timer);
      clearTimeout(this.openT);
      for (const [k, f] of Object.entries(this.on)) this.v.removeEventListener(k, f);
      try { if (this.ms.readyState === 'open') this.ms.endOfStream(); } catch (_) { /* gone anyway */ }
      URL.revokeObjectURL(this.url);
      if (this.v.srcObject === this.ms) this.v.srcObject = null;   // the next src takes effect
      this.waiters.forEach((w) => w.ok());              // let a cue waiting on it go on (and find it gone)
      this.waiters = [];
    }
    fail(why, lasting) {
      if (this.dead) return;
      this.o.log(`feed: ${this.base} – ${why}${lasting ? ' (the whole file from now on)' : ''}`);
      this.destroy();
      this.o.fail(why, lasting);
    }
  }

  const supported = !!MS && typeof MS.isTypeSupported === 'function' &&
    MS.isTypeSupported('video/mp4; codecs="avc1.64001e, mp4a.40.2"');
  window.PyFeed = { supported, create: (v, base, o) => new Feed(v, base, o), parseHead };
})();
