"""
channels_bed.py – for the tests: channels made and changed in a throw-away
movies folder, as a Save on the setup page leaves them.
"""
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import channels_file  # noqa: E402
from ordering import natural_key  # noqa: E402
from playlist_builder import build  # noqa: E402


def videos(store, *files) -> list[dict]:
    """Entries for *files*: paths, or (name in the channel, path)."""
    got = [f if isinstance(f, tuple) else (os.path.basename(f), f) for f in files]
    return sorted(({"name": n, "file": store.name(os.path.realpath(f))} for n, f in got), key=lambda e: natural_key(e["name"]))


@contextlib.contextmanager
def edit(movies: str):
    """with edit(movies) as store: … – then worked out and saved."""
    store = channels_file.load(movies)
    yield store
    with contextlib.redirect_stdout(io.StringIO()):
        build(store)
    store.save()


def channel(movies: str, key, *files, **settings) -> None:
    """Channel *key* plays *files*, with these settings (none: it goes)."""
    with edit(movies) as store:
        store.put(key, {**settings, **({} if settings.get("follow") else {"play": videos(store, *files)})} if files or settings else None)
