#!/usr/bin/env python3
"""
events.py  – central hub

• Translates key presses (names from display.py, e.g. "right", "q", "1")
  to high-level action dicts.
• Exposes a thread-safe queue so *any* external source can inject
  the same actions (GPIO, web API, HID, etc.).
"""

from __future__ import annotations
import queue

Action = dict      # alias for readability


class EventManager:
    _fifo: "queue.Queue[Action]" = queue.Queue()      # global, thread-safe

    # ── keyboard path ──────────────────────────────────────────────────
    @classmethod
    def handle(cls, key: str, phase, current_ch, ch_mgr) -> None:
        """Translate one key name → action and enqueue it."""
        act = cls._translate_key(key, phase, current_ch, ch_mgr)
        if act:
            cls._fifo.put(act)

    # ── external / programmatic path ───────────────────────────────────
    @classmethod
    def post(cls, action: Action) -> None:
        """
        Any thread may call this to inject an already-formed action dict, e.g.:
            EventManager.post({"type":"switch_channel","to":11})
        """
        cls._fifo.put(action)

    # ── main-loop consumer ─────────────────────────────────────────────
    @classmethod
    def poll(cls) -> Action | None:
        """Return next queued action or None (non-blocking)."""
        try:
            return cls._fifo.get_nowait()
        except queue.Empty:
            return None

    # ── internal translator ───────────────────────────────────────────
    @staticmethod
    def _translate_key(key, phase, current_ch, ch_mgr) -> Action | None:
        if key in ("quit", "escape", "q"):
            return {"type": "quit"}
        if key == "i":
            return {"type": "toggle_overlay"}
        if phase == "normal" and key in ("right", "space", "left"):
            dest = ch_mgr.next(current_ch) if key in ("right", "space") \
                  else ch_mgr.prev(current_ch)
            return {"type": "switch_channel", "to": dest}
        if key == "f":
            return {"type": "toggle_fullscreen"}
        if key == "c":
            return {"type": "toggle_captions"}
        # m: sound off/on; +/−: volume, 10 % a press (as the browser player)
        if key == "m":
            return {"type": "mute", "on": None}
        if key in ("plus", "equal"):
            return {"type": "adjust_volume", "delta": +0.1}
        if key == "minus":
            return {"type": "adjust_volume", "delta": -0.1}

        # "1"/"2" shift the schedule by ±1 ms, "3"/"4" by ±100 ms
        if key == "1":
            return {"type": "adjust_offset", "delta": +0.001}
        if key == "2":
            return {"type": "adjust_offset", "delta": -0.001}
        if key == "3":
            return {"type": "adjust_offset", "delta": +0.100}
        if key == "4":
            return {"type": "adjust_offset", "delta": -0.100}

        return None
