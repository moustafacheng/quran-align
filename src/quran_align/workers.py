"""Files aligned N at a time, each worker a process of its own.

A worker is given one file at a time over its own pipe, so when a process dies (out of
memory, a crash in a native library) it is known which file it was on: that file fails and
the others go on in a new worker. Stopping ends the workers, and any ffmpeg they started, at
once instead of waiting for the files still queued.
"""

from __future__ import annotations

import contextlib
import os
import pickle
import signal
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class _Worker:
    process: Any
    conn: Any
    item: Any = None            # the file it is on
    ready: bool = False


def _own_group() -> None:
    """Ctrl-C and Stop go to the parent, which decides; a worker ignores Ctrl-C and leads its
    own process group, so it is ended together with its ffmpeg. It also ends when the parent
    is gone (killed), rather than working on alone."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    if not hasattr(os, "setpgrp"):          # Windows
        return
    # Outside the terminal's foreground group, an ffmpeg that reads the keyboard is suspended.
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    parent = os.getppid()
    os.setpgrp()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1.0)
        os.killpg(os.getpgrp(), signal.SIGKILL)

    threading.Thread(target=watch, daemon=True).start()


def _serve(conn, work: Callable, args: tuple) -> None:
    _own_group()
    conn.send(("ready", None))
    while True:
        try:
            item = conn.recv()
        except EOFError:
            return
        if item is None:
            return
        conn.send(("done", work(item, lambda e: conn.send(("event", e)), *args)))


def _kill(w: _Worker) -> None:
    with contextlib.suppress(AttributeError, ProcessLookupError, PermissionError):
        os.killpg(w.process.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        w.process.kill()


def run_parallel(items: list, jobs: int, ctx, work: Callable, args: tuple, forward: Callable, finish: Callable,
                 lost: Callable) -> None:
    """Calls ``work(item, listener, *args)`` for each item in ``jobs`` processes. In this
    process: ``forward(event)`` for what a listener is given, ``finish(result)`` for each
    result, and ``finish(lost(item, exit code))`` for an item whose process died."""
    from multiprocessing.connection import wait

    queue = deque(items)
    workers: list[_Worker] = []

    def start() -> None:
        ours, theirs = ctx.Pipe()
        process = ctx.Process(target=_serve, args=(theirs, work, args), daemon=True)
        process.start()
        theirs.close()          # so that reading ends when the worker does
        workers.append(_Worker(process, ours))

    def take(w: _Worker) -> bool:
        """Handles one message; False when the worker is gone."""
        try:
            kind, value = w.conn.recv()
        except (EOFError, OSError, pickle.UnpicklingError):
            return False
        if kind == "ready":
            w.ready = True
        elif kind == "event":
            forward(value)
        else:
            w.item = None
            finish(value)
        return True

    try:
        for _ in range(min(jobs, len(queue))):
            start()
        while queue or any(w.item is not None for w in workers):
            for w in workers:
                if w.ready and w.item is None and queue:
                    w.item = queue.popleft()
                    with contextlib.suppress(OSError):      # gone: reading from it says so below
                        w.conn.send(w.item)
            for conn in wait([w.conn for w in workers]):
                w = next(x for x in workers if x.conn is conn)
                if take(w):
                    continue
                w.process.join(5)
                workers.remove(w)
                w.conn.close()
                if not w.ready:
                    raise RuntimeError("a worker process could not start; run without --jobs (a script that calls "
                                       "run() with jobs needs `if __name__ == '__main__':`)")
                if w.item is not None:
                    finish(lost(w.item, w.process.exitcode))
                if queue:
                    start()
        for w in workers:
            with contextlib.suppress(OSError):
                w.conn.send(None)
        for w in workers:
            w.process.join(5)
    finally:
        for w in workers:
            if w.process.is_alive():
                _kill(w)
        for w in workers:       # what they finished before they were stopped still counts
            w.process.join(5)
            with contextlib.suppress(Exception):
                while w.item is not None and w.conn.poll(0) and take(w):
                    pass
            w.conn.close()
