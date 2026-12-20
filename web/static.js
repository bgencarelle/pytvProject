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
 */
'use strict';
(function () {
  const FPS = 30;                        // like the rendered loop
  const SD_ROWS = 240;                   // old-TV SD raster ceiling (320x240 on 4:3)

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
    let blurKey = '', blurTaps = [], blurWts = [];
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
      let rows = Math.min(sh, SD_ROWS, 1080 / look.block), cols = rows * sw / sh;
      rows = Math.max(1, Math.round(rows)); cols = Math.max(1, Math.round(cols));
      if (rows !== h || cols !== w) {
        w = cols; h = rows; cv.width = w; cv.height = h;
        img = cx.createImageData(w, h);
        px = new Uint32Array(img.data.buffer);
        noise = new Uint8Array((w * h + 3) & ~3);
        blur = new Uint8Array(w * h);
        blurAcc = new Uint32Array(w);
        prev = new Uint8Array(w * h);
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
      if (!look || look.type !== 'static' || now - last < 1000 / (fps || FPS) - 2) return;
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
      for (let y = 0; y < h; y++) {
        let s = J ? rint(-J, J) : 0;
        if (y >= y0 && y < y0 + band) s += dx;
        s = ((s % w) + w) % w;
        const o = y * w;
        // the row rolled right by s: x < s comes from the row's end
        for (let x = 0; x < w; x++) {
          const i = o + x;
          let v = gainLut[src[x < s ? o + x - s + w : o + x - s]];
          if (pi) { v = (v * qi + prev[i] * pi) >> 8; prev[i] = v; }
          px[i] = colLut[v];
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
    const ramp = (to, sec) => {
      const t = actx.currentTime;
      gain.gain.cancelScheduledValues(t);
      gain.gain.setValueAtTime(gain.gain.value, t);
      gain.gain.linearRampToValueAtTime(to, t + Math.max(0.005, sec));
    };
    return {
      on(l) { lp.frequency.value = l.tone; ramp(l.type === 'static' ? l.hiss : 0, l.audio_fade); },
      off(l) { ramp(0, l ? l.audio_fade : 0.1); },
    };
  }

  window.PyStatic = { create, hiss };
})();
