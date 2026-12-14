#!/usr/bin/env python3
"""
audio_sync_analyze.py – how close are two players' *audio* streams?

Input: a stereo recording where the left channel is player A and the right
channel is player B, both playing the same programme (use noise-like audio,
e.g. utilities/make_test_media.py --audio-sync; tones are ambiguous).
For every window the two channels are cross-correlated; the peak gives the
offset of B relative to A (+ = B is later), with sub-sample precision.

    python3 utilities/audio_sync_analyze.py rec.raw            # s16le 48k stereo
    python3 utilities/audio_sync_analyze.py rec.wav --plot lag.csv

Prints median / p95 / max |offset| in ms over the windows where both
players were audible and the correlation was clear.
"""
from __future__ import annotations

import argparse
import sys
import wave

import numpy as np


def load(path: str, rate: int) -> tuple[np.ndarray, int]:
    if path.endswith(".wav"):
        with wave.open(path, "rb") as w:
            rate = w.getframerate()
            assert w.getnchannels() == 2 and w.getsampwidth() == 2, "need 16-bit stereo"
            data = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    else:
        data = np.fromfile(path, np.int16)
    data = data[: len(data) // 2 * 2].reshape(-1, 2).astype(np.float32) / 32768
    return data, rate


def lag_of(a: np.ndarray, b: np.ndarray, max_lag: int) -> tuple[float, float]:
    """Lag (samples, + = b later) and normalised correlation peak."""
    n = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    fa, fb = np.fft.rfft(a, n), np.fft.rfft(b, n)
    cc = np.fft.irfft(fb * np.conj(fa), n)
    cc = np.concatenate([cc[-max_lag:], cc[: max_lag + 1]])   # lags -max..+max
    i = int(np.argmax(cc))
    peak = cc[i] / (np.sqrt(np.dot(a, a) * np.dot(b, b)) + 1e-12)
    frac = 0.0
    if 0 < i < len(cc) - 1:                                     # parabolic fit
        y0, y1, y2 = cc[i - 1], cc[i], cc[i + 1]
        d = y0 - 2 * y1 + y2
        frac = 0.5 * (y0 - y2) / d if d else 0.0
    return i - max_lag + frac, float(peak)


def analyse(path: str, rate: int = 48000, win: float = 0.5, max_ms: float = 400,
            min_corr: float = 0.6, csv: str | None = None) -> dict:
    x, rate = load(path, rate)
    w = int(win * rate)
    max_lag = int(max_ms / 1000 * rate)
    lags, rows = [], []
    for s in range(0, len(x) - w, w):
        a, b = x[s:s + w, 0], x[s:s + w, 1]
        if np.sqrt(np.mean(a * a)) < 0.01 or np.sqrt(np.mean(b * b)) < 0.01:
            rows.append((s / rate, None, None))
            continue
        lag, c = lag_of(a, b, max_lag)
        rows.append((s / rate, lag / rate * 1000, c))
        if c >= min_corr:
            lags.append(lag / rate * 1000)
    if csv:
        with open(csv, "w") as f:
            f.write("t_s,offset_ms,corr\n")
            for t, l, c in rows:
                f.write(f"{t:.2f},{'' if l is None else f'{l:.3f}'},{'' if c is None else f'{c:.3f}'}\n")
    if not lags:
        return {"windows": len(rows), "matched": 0}
    a = np.abs(lags)
    return {
        "windows": len(rows), "matched": len(lags),
        "median_ms": round(float(np.median(lags)), 3),
        "p95_abs_ms": round(float(np.percentile(a, 95)), 3),
        "max_abs_ms": round(float(a.max()), 3),
        "within_1ms_pct": round(100 * float(np.mean(a <= 1.0)), 1),
        "within_5ms_pct": round(100 * float(np.mean(a <= 5.0)), 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording")
    ap.add_argument("--rate", type=int, default=48000, help="for .raw input")
    ap.add_argument("--window", type=float, default=0.5)
    ap.add_argument("--plot", help="write per-window offsets to this CSV")
    a = ap.parse_args()
    r = analyse(a.recording, a.rate, a.window, csv=a.plot)
    for k, v in r.items():
        print(f"  {k:16s} {v}")
    sys.exit(0 if r.get("matched") else 1)


if __name__ == "__main__":
    main()
