/*
 * static.js – the change-over between channels, drawn live: nothing has to
 * load while the next channel does.  The browser player and the setup
 * page's preview both use it, so what you design is what viewers see.
 *
 * A "look" is channel_manager.py's TRANSITION_DEFAULT (config.py's STATIC_*
 * settings, changed in the setup page):
 *   type   static (snow + hiss) | fade (black, then the channel fades in) | cut (black)
 *   sec    how long, at least (the next channel also has to be playing)
 *   block, blur, scanlines, jitter, tear, tear_shift, flicker, gain,
 *   persist, vignette, tint – the snow, as utilities/make_static.py renders
 *   it for the local player; sizes in px are for a 1080-line screen
 *   hiss, tone, audio_fade – the sound;  fade_in – for "fade"
 *   standard  "" | pal | ntsc – the raster (one field: 288 / 240 lines),
 *             the frame rate (25 / 29.97) and the hum's pitch (50 / 60 Hz)
 *   chroma    colour speckle 0–1 (PAL snow is nearly grey, NTSC's rainbow);
 *             drawn at a quarter of the width, as a TV's colour signal is
 *   hum       mains hum under the hiss, 0–1
 */
'use strict';
(function () {
  // per TV standard: raster lines (one field), frames a second, hum (Hz)
  // – utilities/make_static.py renders the local player's loop the same way
  const STD = { '': [240, 30, 60], pal: [288, 25, 50], ntsc: [240, 30000 / 1001, 60] };
  const std = (l) => STD[l && l.standard] || STD[''];
  const CHROMA_X = 4;                    // colour is a quarter of the width

  // xorshift32: much quicker than Math.random for a million pixels a frame
  let seed = (Math.random() * 0xffffffff) >>> 0 || 1;
  function rnd() {
    seed ^= seed << 13; seed ^= seed >>> 17; seed ^= seed << 5;
    return seed >>> 0;
  }
  const rint = (lo, hi) => lo + (rnd() % (hi - lo + 1));     // lo..hi
  const rhex = (hex) => { const n = parseInt(hex.slice(1), 16); return [n >> 16 & 255, n >> 8 & 255, n & 255]; };

  // fractional vertical box blur, in raster rows (fixed-point weights summing to 65536)
  function blurKernel(blurPx, h) {
    const width = Math.min(h, Math.max(0, blurPx) * h / 1080);
    if (width <= 1) return { taps: [], wts: [] };
    const half = width / 2, maxD = Math.floor(half + 0.5);
    const taps = [], raw = [];
    let total = 0;
    for (let d = -maxD; d <= maxD; d++) {
      const ov = Math.min(half, d + 0.5) - Math.max(-half, d - 0.5);
      if (ov > 1e-9) { taps.push(d); raw.push(ov); total += ov; }
    }
    if (taps.length <= 1) return { taps: [], wts: [] };
    const wts = raw.map((v) => Math.round(v / total * 65536));
    const sum = wts.reduce((a, b) => a + b, 0);
    const mid = taps.indexOf(0);
    if (mid >= 0) wts[mid] += 65536 - sum;
    return { taps, wts };
  }

  function create(host) {
    const cv = document.createElement('canvas');
    const fx = document.createElement('div');         // scan-lines, vignette
    cv.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;display:block;image-rendering:auto';
    fx.style.cssText = 'position:absolute;inset:0;pointer-events:none';
    host.append(cv, fx);
    const cx = cv.getContext('2d', { alpha: false });
    let look = null, w = 0, h = 0, img = null, px = null, noise = null, blur = null, blurAcc = null, prev = null;
    let blurKey = '', blurTaps = [], blurWts = [], cw = 0, cu = null, cvv = null;
    let last = 0, endTimer = null;
    const gainLut = new Uint8Array(256), colLut = new Uint32Array(256);

    function syncBlur(blurPx) {
      const k = `${h}:${blurPx}`;
      if (k === blurKey) return;
      blurKey = k;
      const ker = blurKernel(blurPx, h);
      blurTaps = ker.taps; blurWts = ker.wts;
    }

    function fit() {
      const r = host.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
      const sw = Math.max(1, r.width * dpr), sh = Math.max(1, r.height * dpr);
      // fixed old-TV SD raster (~240 lines; 320x240 on 4:3), coarser if block > 4
      let rows = Math.min(sh, std(look)[0], 1080 / look.block), cols = rows * sw / sh;
      rows = Math.max(1, Math.round(rows)); cols = Math.max(1, Math.round(cols));
      if (rows !== h || cols !== w) {
        w = cols; h = rows; cv.width = w; cv.height = h;
        img = cx.createImageData(w, h);
        px = new Uint32Array(img.data.buffer);
        noise = new Uint8Array((w * h + 3) & ~3);
        blur = new Uint8Array(w * h);
        blurAcc = new Uint32Array(w);
        prev = new Uint8Array(w * h);
        cw = Math.ceil(w / CHROMA_X);
        cu = new Int8Array((cw * h + 3) & ~3); cvv = new Int8Array(cu.length);
        blurKey = '';
      }
      syncBlur(look.blur);
      cv.style.imageRendering = 'auto';
      // scan-lines every other row of a 1080-line screen, vignette: dark edges
      const cssH = Math.max(1, r.height), period = Math.max(2 / dpr, 2 * cssH / 1080);
      const sl = look.scanlines > 0
        ? `repeating-linear-gradient(to bottom, transparent 0 ${period / 2}px, rgba(0,0,0,${look.scanlines}) ${period / 2}px ${period}px)` : '';
      const vg = look.vignette > 0 ? `radial-gradient(closest-side, rgba(0,0,0,0), rgba(0,0,0,${look.vignette}))` : '';
      fx.style.background = [vg, sl].filter(Boolean).join(',') || 'none';
    }

    function frame(now, fps = 0) {      // fps: fewer than FPS (a slow device's wait)
      const rate = Math.min(fps || Infinity, std(look)[1]);
      if (!look || look.type !== 'static' || now - last < 1000 / rate - 2) return;
      last = now;
      const L = look, scale = h / 1080;
      for (let i = 0; i < noise.length; i += 4) {
        const r = rnd();
        noise[i] = r & 255; noise[i + 1] = r >>> 8 & 255; noise[i + 2] = r >>> 16 & 255; noise[i + 3] = r >>> 24;
      }
      // fractional vertical smear scaled to this raster
      syncBlur(L.blur);
      let src = noise;
      if (blurTaps.length) {
        const nTaps = blurTaps.length;
        for (let y = 0; y < h; y++) {
          blurAcc.fill(32768);
          for (let t = 0; t < nTaps; t++) {
            const ro = (((y + blurTaps[t]) % h) + h) % h * w;
            const wt = blurWts[t];
            for (let x = 0; x < w; x++) blurAcc[x] += noise[ro + x] * wt;
          }
          const o = y * w;
          for (let x = 0; x < w; x++) blur[o + x] = blurAcc[x] >>> 16;
        }
        src = blur;
      }
      // each row rolled a little (jitter), a band torn sideways, flicker,
      // brightness, phosphor afterglow, colour
      const J = Math.round(L.jitter * scale), band = L.tear > 0 ? Math.max(1, Math.floor(h * L.tear)) : 0;
      const y0 = band ? rint(0, h - band) : -1, dx = band ? rint(-Math.round(L.tear_shift * scale), Math.round(L.tear_shift * scale)) : 0;
      const [lo, hi] = L.flicker, f = (lo + (rnd() / 4294967296) * (hi - lo)) * L.gain;
      // per frame, two small tables do the per-pixel arithmetic: brightness
      // (flicker × gain, clipped) and colour
      const [tr, tg, tb] = rhex(L.tint);
      for (let v = 0; v < 256; v++) {
        gainLut[v] = Math.min(255, v * f);
        colLut[v] = 0xff000000 | ((v * tb / 255) << 16) | ((v * tg / 255) << 8) | (v * tr / 255);
      }
      const pi = Math.round(L.persist * 256), qi = 256 - pi;
      // colour speckle: signed noise for U and V, at a quarter of the width,
      // as strong as the luma under it (L.chroma 1: about fully saturated)
      const kc = (L.chroma || 0) * 0.5 / 128;
      if (kc) {
        for (let i = 0; i < cu.length; i += 4) {
          const a = rnd(), b = rnd();
          cu[i] = a; cu[i + 1] = a >>> 8; cu[i + 2] = a >>> 16; cu[i + 3] = a >>> 24;
          cvv[i] = b; cvv[i + 1] = b >>> 8; cvv[i + 2] = b >>> 16; cvv[i + 3] = b >>> 24;
        }
      }
      const r1 = tr / 255, g1 = tg / 255, b1 = tb / 255;
      const c8 = (v) => (v < 0 ? 0 : v > 255 ? 255 : v | 0);
      for (let y = 0; y < h; y++) {
        let s = J ? rint(-J, J) : 0;
        if (y >= y0 && y < y0 + band) s += dx;
        s = ((s % w) + w) % w;
        const o = y * w;
        // the row rolled right by s: x < s comes from the row's end
        for (let x = 0; x < w; x++) {
          const i = o + x;
          const sx = x < s ? x - s + w : x - s;
          let v = gainLut[src[o + sx]];
          if (pi) { v = (v * qi + prev[i] * pi) >> 8; prev[i] = v; }
          if (!kc) { px[i] = colLut[v]; continue; }
          const ci = y * cw + (sx / CHROMA_X | 0), q = v * kc, U = cu[ci] * q, V = cvv[ci] * q;
          px[i] = 0xff000000 | (c8(v * b1 + 2.032 * U) << 16) | (c8(v * g1 - 0.395 * U - 0.581 * V) << 8) | c8(v * r1 + 1.14 * V);
        }
      }
      cx.putImageData(img, 0, 0);
    }

    // a turn of the phone or a resized window during the change-over:
    // the raster, scan-lines and blur sized again
    addEventListener('resize', () => {
      if (look && host.getBoundingClientRect().width) fit();
    });

    return {
      /** show the change-over now, in this look */
      start(l) {
        clearTimeout(endTimer);
        host.style.transition = ''; host.style.opacity = '';
        look = l; last = 0;
        fit();
        prev && prev.fill(0);
        cx.fillStyle = '#000'; cx.fillRect(0, 0, w, h);
        if (look.type !== 'static') fx.style.background = 'none';
      },
      frame,
      /** the next channel is on: hide it (a "fade" lets the picture fade in) */
      end(done) {
        clearTimeout(endTimer);
        const fadeIn = look && look.type === 'fade' ? look.fade_in : 0;
        if (!fadeIn) { done(); return; }
        host.style.transition = `opacity ${fadeIn}s linear`;
        host.style.opacity = '0';
        endTimer = setTimeout(() => { host.style.transition = ''; host.style.opacity = ''; done(); }, fadeIn * 1000);
      },
      get look() { return look; },
    };
  }

  /** the hiss: looped noise through a low-pass filter */
  function hiss(actx) {
    const buf = actx.createBuffer(1, actx.sampleRate * 2, actx.sampleRate);
    const d = buf.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    const src = actx.createBufferSource();
    src.buffer = buf; src.loop = true;
    const lp = actx.createBiquadFilter();
    lp.type = 'lowpass'; lp.frequency.value = 2000;
    const gain = actx.createGain();
    gain.gain.value = 0;
    src.connect(lp).connect(gain).connect(actx.destination);
    src.start();
    // mains hum: the mains frequency and two harmonics (a bare 50 Hz is
    // lost on small speakers); peak 1.8, so its gain is hum / 1.8
    const osc = actx.createOscillator();
    osc.setPeriodicWave(actx.createPeriodicWave(new Float32Array([0, 0, 0, 0]),
      new Float32Array([0, 1, 0.5, 0.3]), { disableNormalization: true }));
    const humGain = actx.createGain();
    humGain.gain.value = 0;
    osc.connect(humGain).connect(actx.destination);
    osc.start();
    // from where the level is now – worked out here: Firefox's gain.value is
    // the last one *set*, not the one a ramp has reached (every frame of a
    // tune-in began at 0 again: a buzz, and too quiet)
    const ramp = (g, to, sec) => {
      const t = actx.currentTime, r = g._ramp || { from: 0, to: 0, t0: 0, t1: 0 };
      const now = t >= r.t1 ? r.to : r.from + (r.to - r.from) * Math.max(0, t - r.t0) / (r.t1 - r.t0);
      g._ramp = { from: now, to, t0: t, t1: t + Math.max(0.005, sec) };
      g.gain.cancelScheduledValues(t);
      g.gain.setValueAtTime(now, t);
      g.gain.linearRampToValueAtTime(to, g._ramp.t1);
    };
    return {
      on(l) {
        lp.frequency.value = l.tone; osc.frequency.value = std(l)[2];
        ramp(gain, l.type === 'static' ? l.hiss : 0, l.audio_fade);
        ramp(humGain, l.type === 'static' ? (l.hum || 0) / 1.8 : 0, l.audio_fade);
      },
      off(l) { const s = l ? l.audio_fade : 0.1; ramp(gain, 0, s); ramp(humGain, 0, s); },
      /** the hiss at *x* of the look's level, now – a tune-in (tuning.js) moves it every frame */
      follow(l, x) {
        lp.frequency.value = l.tone; osc.frequency.value = std(l)[2];
        ramp(gain, l.hiss * x, 0.03);
        ramp(humGain, (l.hum || 0) / 1.8 * x, 0.03);
      },
    };
  }

  window.PyStatic = { create, hiss };
})();
