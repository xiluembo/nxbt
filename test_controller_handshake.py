import logging
import unittest
from types import SimpleNamespace
from unittest import mock

from nxbt.controller.controller import ControllerTypes
from nxbt.controller.protocol import ControllerProtocol
from nxbt.controller.server import ControllerServer


READY_REPORT = bytes([0xA2, 0x01] + [0x00] * 48)


class _FakeTransport:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def recv(self, _bufsize):
        if not self.replies:
            raise BlockingIOError()
        return self.replies.pop(0)

    def sendall(self, data):
        self.sent.append(data)

    def getpeername(self):
        return ("AA:BB:CC:DD:EE:FF", 0)


def _handshake_server():
    protocol = ControllerProtocol(
        ControllerTypes.PRO_CONTROLLER,
        "11:22:33:44:55:66",
    )
    server = SimpleNamespace(
        _stop_requested=False,
        logger=logging.getLogger("nxbt"),
        logger_level=logging.WARNING,
        protocol=protocol,
        sent=[],
    )

    def process_commands(reply):
        if reply:
            protocol.vibration_enabled = True
            protocol.player_number = 1

    def send_report(_itr, msg):
        server.sent.append(msg)

    server.protocol.process_commands = process_commands
    server._send_report = send_report
    return server


class HandshakeWaitTests(unittest.TestCase):
    def test_handshake_waits_until_player_and_vibration(self):
        server = _handshake_server()
        itr = _FakeTransport([READY_REPORT])

        ControllerServer._await_switch_ready(server, itr)

        self.assertEqual(len(server.sent), 1)
        self.assertTrue(server.protocol.vibration_enabled)
        self.assertEqual(server.protocol.player_number, 1)

    def test_handshake_stops_when_shutdown_is_requested(self):
        server = _handshake_server()
        server._stop_requested = True
        itr = _FakeTransport([READY_REPORT])

        with self.assertRaises(InterruptedError):
            ControllerServer._await_switch_ready(server, itr)

        self.assertEqual(server.sent, [])

    def test_run_handshakes_after_initial_reconnect(self):
        itr = _FakeTransport([])
        ctrl = object()
        server = ControllerServer(
            ControllerTypes.PRO_CONTROLLER,
            adapter_path="usb:0",
            backend_name="bumble",
        )
        order = []
        server.lock = None
        server.controller.setup = mock.Mock()
        server.reconnect = mock.Mock(return_value=(itr, ctrl))
        server._await_switch_ready = mock.Mock(side_effect=lambda _itr: order.append("handshake"))
        server.mainloop = mock.Mock(side_effect=lambda *_args: order.append("mainloop"))
        server.backend.save_switch_metadata = mock.Mock()
        server._diagnostic_connected = mock.Mock(side_effect=lambda: order.append("connected"))

        server.run(reconnect_address="AA:BB:CC:DD:EE:FF")

        server.reconnect.assert_called_once_with("AA:BB:CC:DD:EE:FF")
        server._await_switch_ready.assert_called_once_with(itr)
        server.mainloop.assert_called_once_with(itr, ctrl)
        self.assertEqual(order, ["handshake", "connected", "mainloop"])


if __name__ == "__main__":
    unittest.main()
