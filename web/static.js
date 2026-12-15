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
  const BUDGET_KEY = 'pytv.staticPx';    // canvas size this device keeps up with
  let budget = Number(sessionStorage.getItem(BUDGET_KEY)) || 900000;

  // xorshift32: much quicker than Math.random for a million pixels a frame
  let seed = (Math.random() * 0xffffffff) >>> 0 || 1;
  function rnd() {
    seed ^= seed << 13; seed ^= seed >>> 17; seed ^= seed << 5;
    return seed >>> 0;
  }
  const rint = (lo, hi) => lo + (rnd() % (hi - lo + 1));     // lo..hi
  const rhex = (hex) => { const n = parseInt(hex.slice(1), 16); return [n >> 16 & 255, n >> 8 & 255, n & 255]; };

  function create(host) {
    const cv = document.createElement('canvas');
    const fx = document.createElement('div');         // scan-lines, vignette
    cv.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;display:block';
    fx.style.cssText = 'position:absolute;inset:0;pointer-events:none';
    host.append(cv, fx);
    const cx = cv.getContext('2d', { alpha: false });
    let look = null, w = 0, h = 0, img = null, px = null, noise = null, blur = null, prev = null;
    let last = 0, endTimer = null, slow = 0, quick = 0;
    const gainLut = new Uint8Array(256), colLut = new Uint32Array(256);

    function fit() {
      const r = host.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
      const sw = Math.max(1, r.width * dpr), sh = Math.max(1, r.height * dpr);
      // a grain is `block` px of a 1080-line screen, never finer than the screen
      let rows = Math.min(sh, 1080 / look.block), cols = rows * sw / sh;
      if (rows * cols > budget) { const k = Math.sqrt(budget / (rows * cols)); rows *= k; cols *= k; }
      rows = Math.max(1, Math.round(rows)); cols = Math.max(1, Math.round(cols));
      if (rows !== h || cols !== w) {
        w = cols; h = rows; cv.width = w; cv.height = h;
        img = cx.createImageData(w, h);
        px = new Uint32Array(img.data.buffer);
        noise = new Uint8Array((w * h + 3) & ~3);
        blur = new Uint8Array(w * h);
        prev = new Uint8Array(w * h);
      }
      cv.style.imageRendering = look.block > 1 ? 'pixelated' : 'auto';
      // scan-lines every other row of a 1080-line screen, vignette: dark edges
      const cssH = Math.max(1, r.height), period = Math.max(2 / dpr, 2 * cssH / 1080);
      const sl = look.scanlines > 0
        ? `repeating-linear-gradient(to bottom, transparent 0 ${period / 2}px, rgba(0,0,0,${look.scanlines}) ${period / 2}px ${period}px)` : '';
      const vg = look.vignette > 0 ? `radial-gradient(closest-side, rgba(0,0,0,0), rgba(0,0,0,${look.vignette}))` : '';
      fx.style.background = [vg, sl].filter(Boolean).join(',') || 'none';
    }

    function frame(now) {
      if (!look || look.type !== 'static' || now - last < 1000 / FPS - 2) return;
      last = now;
      const t0 = performance.now(), L = look, n = w * h, scale = h / 1080;
      for (let i = 0; i < noise.length; i += 4) {
        const r = rnd();
        noise[i] = r & 255; noise[i + 1] = r >>> 8 & 255; noise[i + 2] = r >>> 16 & 255; noise[i + 3] = r >>> 24;
      }
      // vertical smear over `blur` rows (a running sum per column, wrapping)
      const k = Math.min(Math.floor((h - 1) / 2), Math.round((L.blur - 1) / 2 * scale));
      let src = noise;
      if (k > 0) {
        const taps = 2 * k + 1, acc = new Uint32Array(w);
        for (let d = -k; d <= k; d++) { const o = ((d % h) + h) % h * w; for (let x = 0; x < w; x++) acc[x] += noise[o + x]; }
        for (let y = 0; y < h; y++) {
          const o = y * w, add = ((y + k + 1) % h) * w, sub = ((y - k) % h + h) % h * w;
          for (let x = 0; x < w; x++) { blur[o + x] = acc[x] / taps; acc[x] += noise[add + x] - noise[sub + x]; }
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
      // keep up: a slow device gets a coarser canvas next time, a quick one a finer
      const ms = performance.now() - t0;
      if (ms > 22) slow++; else if (ms < 8) quick++;
      if (slow > 4) { budget = Math.max(150000, budget * 0.7); slow = quick = 0; sessionStorage.setItem(BUDGET_KEY, budget); }
      if (quick > 30 && budget < 2100000) { budget = Math.min(2100000, budget * 1.25); slow = quick = 0; sessionStorage.setItem(BUDGET_KEY, budget); }
    }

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
