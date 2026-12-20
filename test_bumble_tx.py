import unittest

from nxbt.backend_bumble import _ACL_INPUT_PENDING_LIMIT, _BumbleRuntime


INPUT_A = bytes([0xA1, 0x30, 0x01])
INPUT_B = bytes([0xA1, 0x30, 0x02])
ACK = bytes([0xA1, 0x21, 0x00])


class _FakeAclQueue:
    def __init__(self, pending=0):
        self.queued = pending
        self.completed = 0
        self._listeners = []

    @property
    def pending(self):
        return self.queued - self.completed

    def on(self, event, handler):
        if event == "flow":
            self._listeners.append(handler)

    def remove_listener(self, event, handler):
        if event == "flow" and handler in self._listeners:
            self._listeners.remove(handler)

    def complete(self, count=1):
        self.completed += count
        for handler in list(self._listeners):
            handler()


class _FakeHid:
    def __init__(self, acl):
        self.l2cap_intr_channel = object()
        self.acl = acl
        self.sent = []

    def send_pdu_on_intr(self, packet):
        self.sent.append(packet)
        self.acl.queued += 1


class _FakeHost:
    def __init__(self, acl):
        self.acl_packet_queue = acl


class _FakeDevice:
    def __init__(self, acl):
        self.host = _FakeHost(acl)


def _runtime(pending=0):
    runtime = _BumbleRuntime(
        "usb:0",
        "usb:0",
        "Pro Controller",
        0x002508,
        False,
        False,
        None,
    )
    acl = _FakeAclQueue(pending)
    hid = _FakeHid(acl)
    runtime.device = _FakeDevice(acl)
    runtime.hid_device = hid
    return runtime, hid, acl


def _close_runtime(runtime):
    runtime.loop.close()


class BumbleAclBackpressureTests(unittest.TestCase):
    def tearDown(self):
        runtime = getattr(self, "runtime", None)
        if runtime is not None:
            _close_runtime(runtime)

    def test_input_is_held_while_acl_queue_is_full(self):
        self.runtime, hid, _acl = _runtime(pending=_ACL_INPUT_PENDING_LIMIT)
        self.runtime._pending_intr_input = INPUT_A
        self.runtime._intr_send_scheduled = True

        self.runtime._flush_intr_sends()

        self.assertEqual(hid.sent, [])
        self.assertEqual(self.runtime._pending_intr_input, INPUT_A)
        self.assertFalse(self.runtime._intr_send_scheduled)

    def test_input_is_sent_when_acl_queue_has_room(self):
        self.runtime, hid, acl = _runtime(pending=_ACL_INPUT_PENDING_LIMIT - 1)
        self.runtime._pending_intr_input = INPUT_A
        self.runtime._intr_send_scheduled = True

        self.runtime._flush_intr_sends()

        self.assertEqual(hid.sent, [INPUT_A])
        self.assertIsNone(self.runtime._pending_intr_input)
        self.assertEqual(acl.pending, _ACL_INPUT_PENDING_LIMIT)

    def test_ack_is_sent_even_when_acl_queue_is_full(self):
        self.runtime, hid, _acl = _runtime(pending=_ACL_INPUT_PENDING_LIMIT + 3)
        self.runtime._pending_intr_acks = [ACK]
        self.runtime._pending_intr_input = INPUT_A
        self.runtime._intr_send_scheduled = True

        self.runtime._flush_intr_sends()

        self.assertEqual(hid.sent, [ACK])
        self.assertEqual(self.runtime._pending_intr_input, INPUT_A)
        self.assertEqual(self.runtime._pending_intr_acks, [])

    def test_latest_input_is_kept_until_acl_flow_resumes(self):
        self.runtime, hid, acl = _runtime(pending=_ACL_INPUT_PENDING_LIMIT)
        self.runtime._pending_intr_input = INPUT_A
        self.runtime._intr_send_scheduled = True
        self.runtime._flush_intr_sends()

        self.runtime._pending_intr_input = INPUT_B
        acl.complete(_ACL_INPUT_PENDING_LIMIT)
        self.runtime._resume_intr_sends()

        self.assertEqual(hid.sent, [INPUT_B])
        self.assertIsNone(self.runtime._pending_intr_input)

    def test_flow_listener_is_attached_on_flush(self):
        self.runtime, _hid, acl = _runtime(pending=0)
        self.runtime._pending_intr_input = INPUT_A
        self.runtime._intr_send_scheduled = True

        self.runtime._flush_intr_sends()

        self.assertEqual(acl._listeners, [self.runtime._on_acl_flow])
        self.runtime._unwatch_acl_flow()
        self.assertEqual(acl._listeners, [])


if __name__ == "__main__":
    unittest.main()
