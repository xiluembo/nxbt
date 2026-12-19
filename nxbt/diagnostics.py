"""Bounded, asynchronous diagnostics for the Qt application."""

import atexit
import hashlib
import json
import logging
import multiprocessing
import os
import queue
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler


_channel = None
_run = None
_local = threading.local()


def configure(channel, run):
    global _channel, _run
    _channel, _run = channel, run


def configuration():
    return _channel, _run


def enabled():
    return _channel is not None


def peer_token(address):
    if _run is None:
        return None
    return hashlib.blake2s(str(address).encode(), key=bytes.fromhex(_run),
                           digest_size=8).hexdigest()


def bind(controller, adapter):
    _local.controller = controller
    _local.adapter = adapter


def emit(event, **fields):
    if _channel is None:
        return
    dropped = getattr(_local, "dropped", 0)
    record = {
        "utc": datetime.now(timezone.utc).isoformat(),
        "monotonic": time.monotonic(),
        "run": _run,
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
        "controller": getattr(_local, "controller", None),
        "adapter": getattr(_local, "adapter", None),
        "event": event,
        **fields,
    }
    if dropped:
        record["dropped_events"] = dropped
    try:
        _channel.put_nowait(record)
    except queue.Full:
        _local.dropped = dropped + 1
    except (OSError, ValueError):
        pass
    else:
        _local.dropped = 0


_gui_stage = None
_heartbeat = None


def heartbeat():
    global _heartbeat
    _heartbeat = time.monotonic()


@contextmanager
def phase(name, *, gui=False, **fields):
    global _gui_stage
    if not enabled():
        yield
        return
    previous_stage = _gui_stage
    if gui:
        _gui_stage = name
    started = time.monotonic()
    emit(name + ".begin", **fields)
    failure = {}
    try:
        yield
    except Exception as exc:
        failure["error"] = type(exc).__name__
        for key in ("errno", "error_code"):
            code = getattr(exc, key, None)
            if isinstance(code, int):
                failure[key] = code
        raise
    finally:
        emit(name + ".end", ms=round((time.monotonic() - started) * 1000, 2),
             **failure, **fields)
        if gui:
            _gui_stage = previous_stage


class Window:
    """Aggregate counters and timing maxima while a connection settles."""

    def __init__(self):
        self.started = self.deadline = self.last = 0
        self.values = {}

    def begin(self):
        self.started = self.last = time.monotonic()
        self.deadline = float("inf")
        self.values.clear()

    def connected(self):
        self.deadline = time.monotonic() + 15

    def count(self, name, value=1):
        self.values[name] = self.values.get(name, 0) + value

    def maximum(self, name, value):
        self.values[name] = max(self.values.get(name, 0), value)

    def flush(self, now, event, **fields):
        if now - self.last >= 1:
            emit(event, window_ms=round((now - self.last) * 1000, 2),
                 **self.values, **fields)
            self.last = now
            self.values.clear()

    def active(self, now):
        return enabled() and self.started <= now <= self.deadline and self.started > 0


def start(path, backend):
    global _heartbeat, _gui_stage
    _heartbeat = _gui_stage = None
    try:
        handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024,
                                      backupCount=3, encoding="utf-8", delay=False)
        channel = multiprocessing.Queue(2048) if backend == "linux" else queue.Queue(2048)
    except (OSError, RuntimeError):
        return lambda: None

    configure(channel, uuid.uuid4().hex)
    stopped = threading.Event()

    def write_records():
        while True:
            try:
                record = channel.get(timeout=0.2)
            except queue.Empty:
                if stopped.is_set():
                    break
                continue
            handler.emit(logging.LogRecord(
                "nxbt.diagnostics", logging.INFO, "", 0,
                json.dumps(record, ensure_ascii=True), (), None,
            ))
        handler.close()

    def monitor():
        stalled = None
        while not stopped.wait(0.2):
            now = time.monotonic()
            if _heartbeat is not None and now - _heartbeat >= 1:
                if stalled is None:
                    stalled = _heartbeat
                    emit("qt.stalled", stage=_gui_stage, gap_ms=round((now - stalled) * 1000))
            elif stalled is not None:
                emit("qt.resumed", gap_ms=round((_heartbeat - stalled) * 1000))
                stalled = None

    writer = threading.Thread(target=write_records, name="diagnostics-writer", daemon=True)
    writer.start()
    threading.Thread(target=monitor, name="qt-heartbeat-monitor", daemon=True).start()
    emit("diagnostics.started", backend=backend)

    def stop():
        if not stopped.is_set():
            emit("diagnostics.stopped")
            stopped.set()
            writer.join(timeout=2)
            configure(None, None)

    atexit.register(stop)
    return stop
