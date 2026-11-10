import unittest

from nxbt.controller.controller import ControllerTypes
from nxbt.controller.protocol import (
    ControllerProtocol,
    SwitchReportParser,
    SwitchResponses,
)
from nxbt.controller.rumble import (
    DEFAULT_VIBRATION,
    NEUTRAL_RUMBLE,
    RumbleDecoder,
    sdl_motors_need_update,
    vibration_to_sdl,
)

# one7bit frame: 160Hz low band at max safe amplitude, high band idle
LOW_RUMBLE_ACTUATOR = [0x00, 0x01, 0x40, 0x72]
# one7bit frame: 320Hz high band at max safe amplitude, low band idle
HIGH_RUMBLE_ACTUATOR = [0x00, 0xC9, 0x40, 0x40]
# one7bit frame: both bands idle (the Switch's neutral frame)
NEUTRAL_ACTUATOR = [0x00, 0x01, 0x40, 0x40]


def _one5bit_actuator(low_code, high_code):
    """Builds a one5bit differential frame for a single actuator."""
    value = (0x1 << 30) | (low_code << 25) | (high_code << 20)
    return [
        value & 0xFF,
        (value >> 8) & 0xFF,
        (value >> 16) & 0xFF,
        (value >> 24) & 0xFF,
    ]


def _output_report(report_id, rumble, subcommand=None, length=50):
    data = [0xA2, report_id, 0x00] + list(rumble)
    if subcommand is not None:
        data += subcommand
    if len(data) < length:
        data += [0x00] * (length - len(data))
    return bytes(data)


class RumbleDecoderOne7BitTests(unittest.TestCase):
    def test_neutral_rumble_decodes_to_default_vibration(self):
        decoder = RumbleDecoder()
        self.assertEqual(decoder.decode(NEUTRAL_RUMBLE), DEFAULT_VIBRATION)

    def test_short_data_returns_none(self):
        decoder = RumbleDecoder()
        self.assertIsNone(decoder.decode(b"\x00\x01"))

    def test_low_band_max_decodes_to_full_amplitude(self):
        decoder = RumbleDecoder()
        low_amp, low_freq, high_amp, _ = decoder.decode(
            bytes(LOW_RUMBLE_ACTUATOR * 2)
        )
        self.assertEqual(low_amp, 1.0)
        self.assertAlmostEqual(low_freq, 160.0)
        self.assertEqual(high_amp, 0.0)

    def test_high_band_max_decodes_to_full_amplitude(self):
        decoder = RumbleDecoder()
        low_amp, _, high_amp, high_freq = decoder.decode(
            bytes(HIGH_RUMBLE_ACTUATOR * 2)
        )
        self.assertEqual(low_amp, 0.0)
        self.assertEqual(high_amp, 1.0)
        self.assertAlmostEqual(high_freq, 320.0)

    def test_amplitude_is_monotonic(self):
        half_amp_actuator = [0x00, 0x01, 0x40, 0x59]
        full = RumbleDecoder().decode(bytes(LOW_RUMBLE_ACTUATOR * 2))[0]
        half = RumbleDecoder().decode(bytes(half_amp_actuator * 2))[0]
        self.assertGreater(full, half)
        self.assertGreater(half, 0.0)


class RumbleDecoderDifferentialTests(unittest.TestCase):
    # 5-bit command 18: amplitude sum +0.125, frequency ignored
    RAMP_UP = _one5bit_actuator(18, 24)
    # 5-bit command 24: ignore both (state probe)
    NO_OP = _one5bit_actuator(24, 24)
    # 5-bit command 0: reset both bands to defaults (silence)
    RESET = _one5bit_actuator(0, 0)

    def test_packet_type_zero_returns_none(self):
        decoder = RumbleDecoder()
        self.assertIsNone(decoder.decode(bytes([0x00, 0x00, 0x00, 0x00] * 2)))

    def test_differential_sum_ramps_amplitude(self):
        decoder = RumbleDecoder()
        previous = 0.0
        for _ in range(8):
            low_amp = decoder.decode(bytes(self.RAMP_UP * 2))[0]
            self.assertGreater(low_amp, previous)
            previous = low_amp

    def test_differential_sum_saturates_at_full_amplitude(self):
        decoder = RumbleDecoder()
        for _ in range(64):
            result = decoder.decode(bytes(self.RAMP_UP * 2))
        self.assertEqual(result[0], 1.0)

    def test_default_command_silences_output(self):
        decoder = RumbleDecoder()
        decoder.decode(bytes(LOW_RUMBLE_ACTUATOR * 2))
        result = decoder.decode(bytes(self.RESET * 2))
        self.assertEqual(result, DEFAULT_VIBRATION)

    def test_ignore_command_preserves_state(self):
        decoder = RumbleDecoder()
        first = decoder.decode(bytes(LOW_RUMBLE_ACTUATOR * 2))
        probe = decoder.decode(bytes(self.NO_OP * 2))
        self.assertEqual(first, probe)

    def test_reset_restores_default_state(self):
        decoder = RumbleDecoder()
        decoder.decode(bytes(LOW_RUMBLE_ACTUATOR * 2))
        decoder.reset()
        probe = decoder.decode(bytes(self.NO_OP * 2))
        self.assertEqual(probe, DEFAULT_VIBRATION)

    def test_actuators_merge_with_max_amplitude(self):
        decoder = RumbleDecoder()
        frame = bytes(LOW_RUMBLE_ACTUATOR) + bytes(NEUTRAL_ACTUATOR)
        low_amp, low_freq, _, _ = decoder.decode(frame)
        self.assertEqual(low_amp, 1.0)
        self.assertAlmostEqual(low_freq, 160.0)


class VibrationToSdlTests(unittest.TestCase):
    def test_no_attenuation_at_or_below_sensitivity_start(self):
        # Yuzu: freq <= 140 (low) / 200 (high) keeps full amplitude
        self.assertEqual(
            vibration_to_sdl((1.0, 140.0, 1.0, 200.0)), (0xFFFF, 0xFFFF)
        )

    def test_curve_is_applied_before_frequency_scale(self):
        # Yuzu order: curve(amp) * freq_scale.
        # amp 1.0 @ 160Hz low: 65535 * (1 - 20/400) = 62258
        low, high = vibration_to_sdl((1.0, 160.0, 0.0, 320.0))
        self.assertEqual(low, 62258)
        self.assertEqual(high, 0)

    def test_frequency_scale_has_minimum(self):
        # Yuzu clamps the attenuation at 0.3
        low, _ = vibration_to_sdl((1.0, 1000.0, 0.0, 320.0))
        self.assertEqual(low, int(0xFFFF * 0.3))

    def test_hd_rumble_uses_linear_amplitude(self):
        # Yuzu: HD rumble targets use factor 1.0 (linear); others 0.35
        standard, _ = vibration_to_sdl((0.5, 140.0, 0.0, 320.0), hd_rumble=False)
        hd, _ = vibration_to_sdl((0.5, 140.0, 0.0, 320.0), hd_rumble=True)
        self.assertEqual(hd, int(0.5 * 0xFFFF))
        self.assertGreater(standard, hd)

    def test_zero_vibration_maps_to_zero(self):
        self.assertEqual(vibration_to_sdl(DEFAULT_VIBRATION), (0, 0))

    def test_motor_update_skips_sub_threshold_deltas(self):
        self.assertTrue(sdl_motors_need_update(None, (1000, 1000)))
        self.assertFalse(sdl_motors_need_update((1000, 1000), (1100, 1100)))
        self.assertTrue(sdl_motors_need_update((1000, 1000), (2000, 1000)))
        self.assertTrue(sdl_motors_need_update((1000, 1000), (0, 0)))
        self.assertTrue(sdl_motors_need_update((0, 0), (1000, 0)))


class RumbleReportParserTests(unittest.TestCase):
    def test_rumble_only_report_extracts_rumble(self):
        rumble = bytes(LOW_RUMBLE_ACTUATOR * 2)
        report = bytes([0xA2, 0x10, 0x00]) + rumble
        parsed = SwitchReportParser(report)
        self.assertEqual(parsed.rumble_data, rumble)
        self.assertEqual(parsed.response, SwitchResponses.NO_DATA)

    def test_truncated_rumble_only_report_has_no_rumble(self):
        report = bytes([0xA2, 0x10, 0x00, 0x00])
        parsed = SwitchReportParser(report)
        self.assertIsNone(parsed.rumble_data)
        self.assertEqual(parsed.response, SwitchResponses.NO_DATA)

    def test_subcommand_report_extracts_rumble_and_subcommand(self):
        rumble = bytes(HIGH_RUMBLE_ACTUATOR * 2)
        report = _output_report(0x01, rumble, subcommand=[0x30, 0x01])
        parsed = SwitchReportParser(report)
        self.assertEqual(parsed.rumble_data, rumble)
        self.assertEqual(parsed.response, SwitchResponses.SET_PLAYER)

    def test_unpadded_49_byte_subcommand_report_is_parsed(self):
        rumble = bytes(HIGH_RUMBLE_ACTUATOR * 2)
        report = _output_report(
            0x01, rumble, subcommand=[0x48, 0x01], length=49
        )
        self.assertEqual(len(report), 49)
        parsed = SwitchReportParser(report)
        self.assertEqual(parsed.rumble_data, rumble)
        self.assertEqual(parsed.response, SwitchResponses.ENABLE_VIBRATION)
        self.assertEqual(parsed.subcommand[1], 0x01)

    def test_nfc_ir_request_report_extracts_rumble(self):
        rumble = bytes(HIGH_RUMBLE_ACTUATOR * 2)
        report = _output_report(0x11, rumble, subcommand=[0x00])
        parsed = SwitchReportParser(report)
        self.assertEqual(parsed.rumble_data, rumble)

    def test_no_data_report_has_no_rumble(self):
        parsed = SwitchReportParser(None)
        self.assertIsNone(parsed.rumble_data)
        self.assertEqual(parsed.response, SwitchResponses.NO_DATA)


class RumbleProtocolTests(unittest.TestCase):
    def _protocol(self):
        return ControllerProtocol(
            ControllerTypes.PRO_CONTROLLER,
            "00:11:22:33:44:55",
        )

    def test_vibration_flag_follows_subcommand_argument(self):
        protocol = self._protocol()
        self.assertFalse(protocol.vibration_enabled)

        enable = _output_report(0x01, NEUTRAL_RUMBLE, subcommand=[0x48, 0x01])
        protocol.process_commands(enable)
        self.assertTrue(protocol.vibration_enabled)

        disable = _output_report(0x01, NEUTRAL_RUMBLE, subcommand=[0x48, 0x00])
        protocol.process_commands(disable)
        self.assertFalse(protocol.vibration_enabled)

    def test_unpadded_49_byte_enable_vibration_is_acked(self):
        protocol = self._protocol()
        enable = _output_report(
            0x01, NEUTRAL_RUMBLE, subcommand=[0x48, 0x01], length=49
        )
        protocol.process_commands(enable)
        self.assertTrue(protocol.vibration_enabled)
        self.assertEqual(protocol.report[14], 0x80)
        self.assertEqual(protocol.report[15], 0x48)

    def test_imu_write_does_not_clobber_subcommand_ack(self):
        protocol = self._protocol()
        protocol.imu_enabled = True
        enable = _output_report(0x01, NEUTRAL_RUMBLE, subcommand=[0x48, 0x01])
        protocol.process_commands(enable)
        protocol.set_imu_data([[0, 0, 0, 0, 0, 0]] * 3)

        self.assertEqual(protocol.report[1], 0x21)
        self.assertEqual(protocol.report[14], 0x80)
        self.assertEqual(protocol.report[15], 0x48)

    def test_last_rumble_data_tracks_latest_report(self):
        protocol = self._protocol()
        first = bytes(LOW_RUMBLE_ACTUATOR * 2)
        second = bytes(HIGH_RUMBLE_ACTUATOR * 2)

        protocol.process_commands(bytes([0xA2, 0x10, 0x00]) + first)
        self.assertEqual(protocol.last_rumble_data, first)

        protocol.process_commands(bytes([0xA2, 0x10, 0x01]) + second)
        self.assertEqual(protocol.last_rumble_data, second)

        # Reports without rumble bytes keep the previous state
        protocol.process_commands(None)
        self.assertEqual(protocol.last_rumble_data, second)


class InputTxRateLimitTests(unittest.TestCase):
    def test_without_rumble_every_tick_is_due(self):
        from nxbt.controller.server import decide_input_tx

        should_send, in_rumble = decide_input_tx(
            now=10.0,
            last_0x10_at=0.0,
            last_0x30_at=9.999,
            is_subcommand_reply=False,
            tick=1,
        )
        self.assertFalse(in_rumble)
        self.assertTrue(should_send)

    def test_during_rumble_skips_under_16ms(self):
        from nxbt.controller.server import decide_input_tx

        should_send, in_rumble = decide_input_tx(
            now=10.010,
            last_0x10_at=10.0,
            last_0x30_at=10.0,
            is_subcommand_reply=False,
            tick=1,
        )
        self.assertTrue(in_rumble)
        self.assertFalse(should_send)

    def test_during_rumble_sends_after_16ms(self):
        from nxbt.controller.server import decide_input_tx

        should_send, _ = decide_input_tx(
            now=10.016,
            last_0x10_at=10.0,
            last_0x30_at=10.0,
            is_subcommand_reply=False,
            tick=1,
        )
        self.assertTrue(should_send)

    def test_subcommand_ack_always_sends(self):
        from nxbt.controller.server import decide_input_tx

        should_send, _ = decide_input_tx(
            now=10.001,
            last_0x10_at=10.0,
            last_0x30_at=10.0,
            is_subcommand_reply=True,
            tick=1,
        )
        self.assertTrue(should_send)


if __name__ == "__main__":
    unittest.main()
