"""Background rumble dispatcher for the Qt frontend.

Forwards rumble values decoded by the controller server to SDL3 gamepads.

The dispatcher runs on its own daemon thread so that reading the shared
nxbt state (an IPC round trip when the process backend is used) and the
SDL rumble calls never run on the Qt GUI thread, keeping the input
dispatch path free of added latency or queueing.
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .controller_manager import ControllerManager
    from .input_backends.manager import InputBackendManager


class RumbleDispatcher:
    # Polling faster than the Switch's ~120Hz output report rate adds
    # nothing; 8ms keeps worst-case reaction under one report period.
    POLL_INTERVAL_S = 0.016
    # Short enough that a missed refresh does not leave a gap, long
    # enough that DualSense HID writes stay well under the Switch
    # sample rate. Updating every HD-rumble frame queues input.
    RUMBLE_DURATION_MS = 80
    REFRESH_INTERVAL_S = 0.05

    def __init__(
        self,
        controller_manager: "ControllerManager",
        input_manager: "InputBackendManager",
    ):
        self._controller_manager = controller_manager
        self._input_manager = input_manager
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_rumble: dict[int, tuple[float, float, float, float]] = {}
        self._last_sent_at: dict[int, float] = {}

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="qt-rumble-dispatcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def forget_controller(self, controller_index: int) -> None:
        self._last_rumble.pop(controller_index, None)
        self._last_sent_at.pop(controller_index, None)

    def _run(self) -> None:
        while not self._stop_event.wait(self.POLL_INTERVAL_S):
            try:
                self._dispatch()
            except Exception:
                # The dispatcher must survive transient state/SDL errors
                # (e.g. a session being torn down mid-iteration).
                continue

    def _dispatch(self) -> None:
        now = time.perf_counter()
        for controller_index in list(self._controller_manager.iter_session_indices()):
            session = self._controller_manager.get_session(controller_index)
            if session is None or session.state != "connected":
                continue

            vibration = self._controller_manager.read_rumble(controller_index)
            if vibration is None:
                continue

            low_amplitude, _, high_amplitude, _ = vibration
            if self._last_rumble.get(controller_index) == vibration:
                if low_amplitude == 0.0 and high_amplitude == 0.0:
                    continue
                elapsed = now - self._last_sent_at.get(controller_index, 0.0)
                if elapsed < self.REFRESH_INTERVAL_S:
                    continue

            self._last_rumble[controller_index] = vibration
            self._last_sent_at[controller_index] = now
            self._input_manager.apply_rumble(
                controller_index, vibration, self.RUMBLE_DURATION_MS
            )
