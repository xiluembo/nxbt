import time
import queue
import logging
import traceback
import atexit
from threading import Thread
import statistics as stat

from .controller import Controller, ControllerTypes
from .. import diagnostics
from ..backend import get_backend
from .protocol import ControllerProtocol
from .input import InputParser
from .rumble import DEFAULT_VIBRATION, RumbleDecoder
from .utils import format_msg_controller, format_msg_switch

# hid-nintendo JC_INPUT_REPORT_MAX_DELTA. IMU makes every 0x30 unique,
# so during rumble 0x10 on the same ACL the input report is slot-limited
# (~16 ms); the latest buttons/sticks ride the next slot. 0x21 ACKs and
# the idle 132 Hz tick are unchanged.
_RUMBLE_TX_WINDOW_S = 0.08
_RUMBLE_INPUT_MIN_DELTA_S = 0.016


def decide_input_tx(now, last_0x10_at, last_0x30_at, is_subcommand_reply, tick):
    """Returns (should_send, in_rumble) for one controller tick."""
    in_rumble = (now - last_0x10_at) < _RUMBLE_TX_WINDOW_S
    if is_subcommand_reply or tick >= 132:
        return True, in_rumble
    if in_rumble:
        return (now - last_0x30_at) >= _RUMBLE_INPUT_MIN_DELTA_S, in_rumble
    return True, in_rumble


class ControllerServer:
    def __init__(
        self,
        controller_type,
        adapter_path="/org/bluez/hci0",
        state=None,
        task_queue=None,
        lock=None,
        colour_body=None,
        colour_buttons=None,
        backend_name=None,
    ):
        self.logger = logging.getLogger("nxbt")
        # Cache logging level to increase performance on checks
        self.logger_level = self.logger.level

        atexit.register(self._on_exit)

        if state:
            self.state = state
        else:
            self.state = {
                "state": "",
                "finished_macros": [],
                "errors": None,
                "direct_input": None,
                "rumble": DEFAULT_VIBRATION,
            }

        self.task_queue = task_queue

        self.controller_type = controller_type
        self.colour_body = colour_body
        self.colour_buttons = colour_buttons

        if lock:
            self.lock = lock

        self.reconnect_counter = 0
        self._tx_metrics = diagnostics.Window()
        self._last_tick_at = None

        # Initializing Bluetooth through the selected backend
        self.backend = get_backend(backend_name)
        self.bt = self.backend.create_controller_adapter(adapter_path=adapter_path)

        self.controller = Controller(self.bt, self.controller_type)
        self.protocol = ControllerProtocol(
            self.controller_type,
            self.bt.address,
            colour_body=self.colour_body,
            colour_buttons=self.colour_buttons,
        )
        self.colour_body = list(self.protocol.colour_body)
        self.colour_buttons = list(self.protocol.colour_buttons)

        self.input = InputParser(self.protocol)

        # Debug timekeeping storage array
        self.times = []

        # Initial reconnection overload protection
        self.tick = 1
        self._stop_requested = False
        self._server_transport = None

        # Stateful HD Rumble decoder; every received output report must be
        # fed to it since frames may carry differential (delta) samples.
        self._rumble_decoder = RumbleDecoder()
        self._pending_vibration = None
        self._last_published_vibration = DEFAULT_VIBRATION
        self._last_publish_time = 0.0
        self._last_0x10_at = 0.0
        self._last_0x30_at = 0.0

    def run(self, reconnect_address=None, controller_index=None):
        """Runs the mainloop of the controller server.

        :param reconnect_address: The Bluetooth MAC address of a
        previously connected to Nintendo Switch, defaults to None
        :type reconnect_address: string or list, optional
        """

        diagnostics.bind(controller_index, getattr(self.bt, "adapter_path", None))
        self._tx_metrics.begin()
        diagnostics.emit("controller.initializing", backend=self.backend.name,
                         reconnect=bool(reconnect_address))
        self.state["state"] = "initializing"

        try:
            # If we have a lock, prevent other controllers
            # from initializing at the same time and saturating the DBus,
            # potentially causing a kernel panic.
            if self.lock:
                with diagnostics.phase("bluetooth.lock_wait"):
                    self.lock.acquire()
            try:
                with diagnostics.phase("controller.setup"):
                    self.controller.setup()

                if reconnect_address:
                    try:
                        itr, ctrl = self.reconnect(reconnect_address)
                    except OSError:
                        if isinstance(reconnect_address, str):
                            raise
                        itr, ctrl = self.connect()
                else:
                    itr, ctrl = self.connect()
            finally:
                if self.lock:
                    self.lock.release()

            self.switch_address = itr.getpeername()[0]
            self.state["last_connection"] = self.switch_address
            self.state["colour_body"] = list(self.colour_body)
            self.state["colour_buttons"] = list(self.colour_buttons)
            self.backend.save_switch_metadata(
                getattr(self.bt, "adapter_path", None),
                self.switch_address,
                {
                    "colour_body": self.colour_body,
                    "colour_buttons": self.colour_buttons,
                },
            )

            self._diagnostic_connected()
            self.state["state"] = "connected"

            self.mainloop(itr, ctrl)

        except KeyboardInterrupt:
            pass
        except InterruptedError:
            pass
        except Exception as exc:
            diagnostics.emit("controller.crashed", error=type(exc).__name__,
                             errno=getattr(exc, "errno", None))
            try:
                self.state["state"] = "crashed"
                self.state["errors"] = traceback.format_exc()
                return self.state
            except Exception as e:
                self.logger.debug("Error during graceful shutdown:")
                self.logger.debug(traceback.format_exc())

    def _diagnostic_connected(self):
        self._tx_metrics.connected()
        diagnostics.emit("controller.connected")
        mark_connected = getattr(self.bt, "mark_diagnostic_connected", None)
        if mark_connected is not None:
            mark_connected()

    def _send_report(self, itr, msg):
        if not diagnostics.enabled():
            itr.sendall(msg)
            return
        now = time.monotonic()
        if not self._tx_metrics.active(now):
            itr.sendall(msg)
            return
        try:
            itr.sendall(msg)
            self._tx_metrics.count("reports_submitted")
            if len(msg) > 1 and msg[1] == 0x30:
                self._tx_metrics.count("input_reports_submitted")
        except OSError:
            self._tx_metrics.count("send_errors")
            raise
        finally:
            self._tx_metrics.maximum("send_ms", round((time.monotonic() - now) * 1000, 2))
            self._tx_metrics.flush(now, "controller.tx")

    def _record_tick(self):
        now = time.monotonic()
        if self._tx_metrics.active(now):
            self._tx_metrics.count("ticks")
            if self._last_tick_at is not None:
                self._tx_metrics.maximum("tick_gap_ms", round((now - self._last_tick_at) * 1000, 2))
            self._last_tick_at = now
            self._tx_metrics.flush(now, "controller.tx")

    def mainloop(self, itr, ctrl):
        duration_start = time.perf_counter()
        while True:
            if self._stop_requested:
                return
            # Start timing command processing
            timer_start = time.perf_counter()
            if diagnostics.enabled():
                self._record_tick()

            # Rumble-only (0x10) reports can burst well above 132 Hz.
            # Decode them for the stateful HD rumble decoder, but never
            # let the drain steal the input-report deadline: a long
            # drain before sendall is what queued seconds of stale
            # 0x30s on the HCI link during extended rumble.
            reply = self._recv_switch_output(itr)

            # Getting any inputs from the task queue
            if self.task_queue:
                try:
                    while True:
                        msg = self.task_queue.get_nowait()
                        if msg and msg["type"] == "macro":
                            self.input.buffer_macro(msg["macro"], msg["macro_id"])
                        elif msg and msg["type"] == "stop":
                            self.input.stop_macro(msg["macro_id"], state=self.state)
                        elif msg and msg["type"] == "clear":
                            self.input.clear_macros()
                        elif msg and msg["type"] == "shutdown":
                            self._stop_requested = True
                            return
                except queue.Empty:
                    pass

            # Set Direct Input
            if self.state["direct_input"]:
                self.input.set_controller_input(self.state["direct_input"])

            self.protocol.process_commands(reply)
            self.input.set_protocol_input(state=self.state)

            self._publish_rumble_state()

            msg = self.protocol.get_report()

            if self.logger_level <= logging.DEBUG and reply and len(reply) > 45:
                self.logger.debug(format_msg_controller(msg))

            try:
                now = time.perf_counter()
                is_subcommand_reply = len(msg) > 1 and msg[1] == 0x21
                should_send, _ = decide_input_tx(
                    now,
                    self._last_0x10_at,
                    self._last_0x30_at,
                    is_subcommand_reply,
                    self.tick,
                )
                if should_send:
                    self._send_report(itr, msg)
                    self._last_0x30_at = now
                    if self.tick >= 132:
                        self.tick = 0
            except BlockingIOError:
                continue
            except OSError as e:
                # Attempt to reconnect to the Switch
                itr, ctrl = self.save_connection(e)

            # Figure out how long it took to process commands
            duration_end = time.perf_counter()
            duration_elapsed = duration_end - duration_start
            duration_start = duration_end

            sleep_time = 1 / 132 - duration_elapsed
            if sleep_time >= 0:
                time.sleep(sleep_time)
            self.tick += 1

            if self.logger_level <= logging.DEBUG:
                self.times.append(duration_elapsed)
                if len(self.times) > 100:
                    self.times.pop()
                mean_time = stat.mean(self.times)

                self.logger.debug(f"Tick: {self.tick}, Mean Time: {str(1 / mean_time)}")

    _RUMBLE_DRAIN_BUDGET_S = 0.002
    _RUMBLE_DRAIN_MAX_PACKETS = 16

    def _recv_switch_output(self, itr):
        """Receives Switch output, draining 0x10 rumble within a budget."""
        reply = None
        deadline = time.perf_counter() + self._RUMBLE_DRAIN_BUDGET_S
        drained = 0
        try:
            while drained < self._RUMBLE_DRAIN_MAX_PACKETS:
                reply = itr.recv(50)
                if len(reply) > 40:
                    self.logger.debug(format_msg_switch(reply))
                self._decode_rumble_packet(reply)
                drained += 1
                if len(reply) < 2 or reply[1] != 0x10:
                    break
                if time.perf_counter() >= deadline:
                    break
        except BlockingIOError:
            pass
        return reply

    def _decode_rumble_packet(self, packet):
        """Feeds one Switch output report to the stateful rumble decoder."""
        if (
            len(packet) >= 11
            and packet[0] == 0xA2
            and packet[1] in (0x01, 0x10, 0x11, 0x12)
        ):
            if packet[1] == 0x10:
                self._last_0x10_at = time.perf_counter()
            frame = bytes(packet[3:11])
            decoded = self._rumble_decoder.decode(frame)
            if decoded is not None:
                self._pending_vibration = decoded

    def _reset_rumble_state(self):
        self._rumble_decoder.reset()
        self._pending_vibration = None
        self._last_published_vibration = DEFAULT_VIBRATION
        self._last_publish_time = 0.0

    def _publish_rumble_state(self):
        """Shares the latest decoded vibration value through the state.

        The (potentially expensive, e.g. IPC-backed) state write only
        happens when the decoded values actually change, keeping the
        mainloop overhead negligible.
        """

        # Publish decoder output. The Switch already sends neutral rumble
        # when system vibration is off; gating on the parsed 0x48 flag
        # drops real rumble if that flag is missed or left stale.
        vibration = self._pending_vibration
        if vibration is None:
            return

        if vibration == self._last_published_vibration:
            return

        # Peak hold: single-frame rumble ticks (~15ms) would otherwise be
        # zeroed before the Qt dispatcher's poll (~16ms effective on
        # Windows) ever sees them. Amplitude increases publish instantly;
        # decreases are held back briefly so short bursts stay visible.
        now = time.perf_counter()
        new_peak = max(vibration[0], vibration[2])
        old_peak = max(
            self._last_published_vibration[0],
            self._last_published_vibration[2],
        )
        if new_peak < old_peak and now - self._last_publish_time < 0.05:
            return

        self._last_published_vibration = vibration
        self._last_publish_time = now
        try:
            self.state["rumble"] = vibration
        except Exception:
            # Never let state sharing issues take down the connection
            pass

    def save_connection(self, error, state=None):
        diagnostics.emit("controller.link_error", error=type(error).__name__,
                         errno=getattr(error, "errno", None))
        self._tx_metrics.begin()
        self._last_tick_at = None
        while self.reconnect_counter < 2:
            if self._stop_requested:
                raise InterruptedError()
            try:
                self.logger.debug("Attempting to reconnect")
                # Reinitialize the protocol
                self.protocol = ControllerProtocol(
                    self.controller_type,
                    self.bt.address,
                    colour_body=self.colour_body,
                    colour_buttons=self.colour_buttons,
                )
                self.input.reassign_protocol(self.protocol)
                self._reset_rumble_state()
                if self.lock:
                    with diagnostics.phase("bluetooth.lock_wait"):
                        self.lock.acquire()
                try:
                    itr, ctrl = self.reconnect(self.switch_address)

                    received_first_message = False
                    while True:
                        # Attempt to get output from Switch
                        try:
                            reply = itr.recv(50)
                            if self.logger_level <= logging.DEBUG and len(reply) > 40:
                                self.logger.debug(format_msg_switch(reply))
                        except BlockingIOError:
                            reply = None

                        if reply:
                            received_first_message = True

                        self.protocol.process_commands(reply)
                        msg = self.protocol.get_report()

                        if self.logger_level <= logging.DEBUG and reply:
                            self.logger.debug(format_msg_controller(msg))

                        try:
                            self._send_report(itr, msg)
                        except BlockingIOError:
                            continue

                        # Exit pairing loop when player lights have been set and
                        # vibration has been enabled
                        if (
                            reply
                            and len(reply) > 45
                            and self.protocol.vibration_enabled
                            and self.protocol.player_number
                        ):
                            break

                        # Switch responds to packets slower during pairing
                        # Pairing cycle responds optimally on a 15Hz loop
                        if not received_first_message:
                            time.sleep(1)
                        else:
                            time.sleep(1 / 15)

                    diagnostics.emit("controller.handshake_ready", player=self.protocol.player_number,
                                     vibration=bool(self.protocol.vibration_enabled))
                    self._diagnostic_connected()
                    self.state["state"] = "connected"
                    return itr, ctrl
                finally:
                    if self.lock:
                        self.lock.release()
            except OSError as exc:
                diagnostics.emit("controller.reconnect_failed", attempt=self.reconnect_counter + 1,
                                 error=type(exc).__name__, errno=exc.errno)
                self.reconnect_counter += 1
                self.logger.debug(error)
                time.sleep(0.5)

        # If we can't reconnect, transition to attempting
        # to connect to any Switch.
        diagnostics.emit("controller.pairing_fallback")
        self.logger.debug("Connecting to any Switch")
        self.reconnect_counter = 0

        # Reinitialize initial communication overload protections
        self.tick = 1

        # Reinitialize the protocol
        self.protocol = ControllerProtocol(
            self.controller_type,
            self.bt.address,
            colour_body=self.colour_body,
            colour_buttons=self.colour_buttons,
        )
        self.input.reassign_protocol(self.protocol)
        self._reset_rumble_state()

        # Since we were forced to attempt a reconnection
        # we need to press the L/SL and R/SR buttons before
        # we can proceed with any input.
        if self.controller_type == ControllerTypes.PRO_CONTROLLER:
            self.input.current_macro_commands = "L R 0.0s".strip(" ").split(" ")
        elif self.controller_type == ControllerTypes.JOYCON_L:
            self.input.current_macro_commands = "JCL_SL JCL_SR 0.0s".strip(" ").split(
                " "
            )
        elif self.controller_type == ControllerTypes.JOYCON_R:
            self.input.current_macro_commands = "JCR_SL JCR_SR 0.0s".strip(" ").split(
                " "
            )

        if self.lock:
            with diagnostics.phase("bluetooth.lock_wait"):
                self.lock.acquire()
        try:
            itr, ctrl = self.connect()
        finally:
            if self.lock:
                self.lock.release()

        self.switch_address = itr.getpeername()[0]
        self.state["last_connection"] = self.switch_address
        self._diagnostic_connected()
        self.state["state"] = "connected"

        return itr, ctrl

    def connection_reset_watchdog(self):
        connected_devices = []
        connected_devices_count = {}
        while self._crw_running:
            paths = self.bt.find_connected_devices(alias_filter="Nintendo Switch")
            # Keep track of Switches that connect
            if len(paths) > 0:
                connected_devices = list(set(connected_devices + paths))

            # Increment a counter if a Switch connected and disconnected
            disconnected = list(set(connected_devices) - set(paths))
            if len(disconnected) > 0:
                for path in disconnected:
                    if path not in connected_devices_count.keys():
                        connected_devices_count[path] = 1
                    else:
                        connected_devices_count[path] += 1
                connected_devices = list(set(connected_devices) - set(disconnected))

            # Delete Switches that connect/disconnect twice.
            # This behaviour is characteristic of connection issues and is corrected
            # by removing the Switch's connection to the system.
            if len(connected_devices_count.keys()) > 0:
                for key in connected_devices_count.keys():
                    if connected_devices_count[key] >= 2:
                        self.logger.debug(
                            "A Nintendo Switch disconnected. Resetting Connection..."
                        )
                        self.logger.debug(f"Removing {str(key)}")
                        self.bt.remove_device(key)
                        connected_devices_count[key] = 0

            time.sleep(0.1)

    def connect(self):
        """Configures as a specified controller, pairs with a Nintendo Switch,
        and creates/accepts sockets for communication with the Switch.
        """

        # The controller server will continue attempting to connect
        # to any Nintendo Switch until the connection procedure fully
        # succeeds. This prevents situations where the Switch will
        # disconnect during a connection.
        while True:
            if self._stop_requested:
                raise InterruptedError()
            try:
                self.state["state"] = "connecting"

                with diagnostics.phase("pairing.open_transport"):
                    server_transport = self.bt.create_server_transport()
                self._server_transport = server_transport
                self.protocol.bt_address = self.bt.address

                with diagnostics.phase("pairing.discoverable"):
                    self.bt.set_discoverable(True)

                # WARNING:
                # A device's class must be set **AFTER** discoverability
                # is set. If it is set before or in a similar timeframe,
                # the class will be reset to the default value.
                self.bt.set_class("0x02508")

                self._crw_running = True
                crw = Thread(target=self.connection_reset_watchdog)
                crw.start()

                with diagnostics.phase("pairing.accept"):
                    itr, ctrl = server_transport.accept()
                self._server_transport = None

                self._crw_running = False

                # Send an empty input report to the Switch to prompt a reply
                self.protocol.process_commands(None)
                msg = self.protocol.get_report()
                self._send_report(itr, msg)

                # Setting interrupt connection as non-blocking.
                # In this case, non-blocking means it throws a "BlockingIOError"
                # for sending and receiving, instead of blocking.
                self.bt.set_nonblocking(itr)

                # Mainloop
                received_first_message = False
                while True:
                    # Attempt to get output from Switch
                    try:
                        reply = itr.recv(50)
                        if self.logger_level <= logging.DEBUG and len(reply) > 40:
                            self.logger.debug(format_msg_switch(reply))
                    except BlockingIOError:
                        reply = None

                    if reply:
                        received_first_message = True

                    self.protocol.process_commands(reply)
                    msg = self.protocol.get_report()

                    if self.logger_level <= logging.DEBUG and reply:
                        self.logger.debug(format_msg_controller(msg))

                    try:
                        self._send_report(itr, msg)
                    except BlockingIOError:
                        continue

                    # Exit pairing loop when player lights have been set and
                    # vibration has been enabled
                    if (
                        reply
                        and len(reply) > 45
                        and self.protocol.vibration_enabled
                        and self.protocol.player_number
                    ):
                        break

                    # Switch responds to packets slower during pairing
                    # Pairing cycle responds optimally on a 15Hz loop
                    if not received_first_message:
                        time.sleep(1)
                    else:
                        time.sleep(1 / 15)

                diagnostics.emit("controller.handshake_ready", player=self.protocol.player_number,
                                 vibration=bool(self.protocol.vibration_enabled))
                break
            except OSError as e:
                diagnostics.emit("controller.pairing_failed", error=type(e).__name__, errno=e.errno)
                if self._stop_requested:
                    raise InterruptedError() from e
                self.logger.debug(e)

        self.input.exited_grip_order_menu = False

        return itr, ctrl

    def reconnect(self, reconnect_address):
        """Attempts to reconnect with a Switch at the given address.

        :param reconnect_address: The Bluetooth MAC address of the Switch
        :type reconnect_address: string or list
        """

        self.state["state"] = "reconnecting"
        if self._stop_requested:
            raise InterruptedError()
        with diagnostics.phase("controller.reconnect", attempt=self.reconnect_counter + 1):
            itr, ctrl = self.bt.create_reconnect_transport(reconnect_address)
        self.protocol.bt_address = self.bt.address

        # Send an empty input report to the Switch to prompt a reply
        self.protocol.process_commands(None)
        msg = self.protocol.get_report()
        self._send_report(itr, msg)

        # Setting interrupt connection as non-blocking
        # In this case, non-blocking means it throws a "BlockingIOError"
        # for sending and receiving, instead of blocking
        self.bt.set_nonblocking(itr)

        return itr, ctrl

    def _on_exit(self):
        try:
            self.bt.reset_address()
        except Exception:
            return

    def request_shutdown(self):
        self._stop_requested = True
        if self.task_queue:
            try:
                self.task_queue.put_nowait({"type": "shutdown"})
            except Exception:
                pass
        if self._server_transport is not None:
            try:
                self._server_transport.close()
            except Exception:
                pass
        try:
            self.bt.reset_address()
        except Exception:
            pass


def run_controller_server(
    controller_type,
    adapter_path,
    state,
    task_queue,
    lock,
    colour_body,
    colour_buttons,
    backend_name,
    reconnect_address,
    controller_index=None,
    diagnostic_config=(None, None),
):
    diagnostics.configure(*diagnostic_config)
    server = ControllerServer(
        controller_type,
        adapter_path=adapter_path,
        state=state,
        task_queue=task_queue,
        lock=lock,
        colour_body=colour_body,
        colour_buttons=colour_buttons,
        backend_name=backend_name,
    )
    server.run(reconnect_address, controller_index)
