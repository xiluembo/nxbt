"""Nintendo Switch HD Rumble decoder targeting SDL rumble output.

The Switch encodes each actuator's rumble as a 32-bit little-endian value in
HID output reports (0x01, 0x10 and 0x11). The top 2 bits select a packet
type, and the payload carries up to three AM/FM samples encoded either as
7-bit absolute values or as 5-bit differential commands applied to the
decoder's current state. The widely known dekuNukem byte table only covers
the single-sample 7-bit ("one7bit") case; games mostly stream the 5-bit
differential frames, so a stateful decoder is required.

This decoder is a Python port of MissionControl's SwitchRumbleDecoder
(mc_mitm/source/controllers/switch_rumble_decoder.cpp), which reproduces
the encoding used by Nintendo's HID library.

Amplitudes are normalized so that the "safe maximum" encoding (7-bit code
100, raw byte 0xC8) maps to 1.0 — the same scale used by Yuzu's
VibrationValue and by dekuNukem's rumble_data_table.md.

The vibration value to SDL motor conversion mirrors Yuzu's SDL driver
(SetVibration + RumblePlay in src/input_common/drivers/sdl_driver.cpp),
including the operation order: the exponential amplitude curve is applied
first and the frequency attenuation is applied on top of the resulting SDL
value.

References:
  - ndeadly/MissionControl (switch_rumble_decoder.cpp)
  - dekuNukem/Nintendo_Switch_Reverse_Engineering (rumble_data_table.md)
  - Yuzu: sdl_driver.cpp and joycon_protocol/rumble.cpp
"""

from __future__ import annotations

# Rumble bytes sent by the Switch when both actuators are idle
NEUTRAL_RUMBLE = bytes([0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40])

# (low_amplitude, low_frequency, high_amplitude, high_frequency)
# The decoder's initial/neutral state outputs exactly these values.
DEFAULT_VIBRATION = (0.0, 160.0, 0.0, 320.0)

# Decoder state limits (log2 domain), from MissionControl
_MIN_AMPLITUDE = -8.0
_MAX_AMPLITUDE = 0.0
_DEFAULT_AMPLITUDE = _MIN_AMPLITUDE
_AMPLITUDE_THRESHOLD = -7.9375

_MIN_FREQUENCY = -2.0
_MAX_FREQUENCY = 2.0
_DEFAULT_FREQUENCY = 0.0

_CENTER_FREQ_LOW = 160.0
_CENTER_FREQ_HIGH = 320.0

# MissionControl's amplitude scale is absolute (7-bit code 127 -> 1.0).
# Yuzu/dekuNukem normalize against the safe maximum (code 100 -> 1.0),
# which sits at 2^-0.84375 of the absolute scale. Compensate so both
# pipelines agree on amplitude 1.0 for the safe maximum.
_AMP_NORMALIZATION_EXP = 0.84375

# 5-bit differential command actions
_IGNORE = 0
_DEFAULT = 1
_SUBSTITUTE = 2
_SUM = 3

# 5-bit command table: (am_action, am_offset, fm_action, fm_offset)
_COMMAND_TABLE = (
    (_DEFAULT, 0.0, _DEFAULT, 0.0),
    (_SUBSTITUTE, 0.0, _IGNORE, 0.0),
    (_SUBSTITUTE, -0.5, _IGNORE, 0.0),
    (_SUBSTITUTE, -1.0, _IGNORE, 0.0),
    (_SUBSTITUTE, -1.5, _IGNORE, 0.0),
    (_SUBSTITUTE, -2.0, _IGNORE, 0.0),
    (_SUBSTITUTE, -2.5, _IGNORE, 0.0),
    (_SUBSTITUTE, -3.0, _IGNORE, 0.0),
    (_SUBSTITUTE, -3.5, _IGNORE, 0.0),
    (_SUBSTITUTE, -4.0, _IGNORE, 0.0),
    (_SUBSTITUTE, -4.5, _IGNORE, 0.0),
    (_SUBSTITUTE, -5.0, _IGNORE, 0.0),
    (_IGNORE, 0.0, _SUBSTITUTE, -0.375),
    (_IGNORE, 0.0, _SUBSTITUTE, -0.1875),
    (_IGNORE, 0.0, _SUBSTITUTE, 0.0),
    (_IGNORE, 0.0, _SUBSTITUTE, 0.1875),
    (_IGNORE, 0.0, _SUBSTITUTE, 0.375),
    (_SUM, 0.125, _SUM, 0.03125),
    (_SUM, 0.125, _IGNORE, 0.0),
    (_SUM, 0.125, _SUM, -0.03125),
    (_SUM, 0.03125, _SUM, 0.03125),
    (_SUM, 0.03125, _IGNORE, 0.0),
    (_SUM, 0.03125, _SUM, -0.03125),
    (_IGNORE, 0.0, _SUM, 0.03125),
    (_IGNORE, 0.0, _IGNORE, 0.0),
    (_IGNORE, 0.0, _SUM, -0.03125),
    (_SUM, -0.03125, _SUM, 0.03125),
    (_SUM, -0.03125, _IGNORE, 0.0),
    (_SUM, -0.03125, _SUM, -0.03125),
    (_SUM, -0.125, _SUM, 0.03125),
    (_SUM, -0.125, _IGNORE, 0.0),
    (_SUM, -0.125, _SUM, -0.03125),
)


def _am_7bit(code: int) -> float:
    """7-bit absolute amplitude code to the log2 domain."""
    if code == 0:
        return -8.0
    if code < 16:
        return 0.25 * code - 7.75
    if code < 32:
        return 0.0625 * code - 4.9375
    return 0.03125 * code - 3.96875


def _fm_7bit(code: int) -> float:
    """7-bit absolute frequency code to the log2 domain."""
    return 0.03125 * code - 2.0


def _apply_command(action, offset, current, default, minimum, maximum):
    if action == _IGNORE:
        return current
    if action == _SUBSTITUTE:
        return offset
    if action == _SUM:
        return min(max(current + offset, minimum), maximum)
    return default


class ActuatorRumbleDecoder:
    """Stateful decoder for one actuator's 4-byte rumble stream."""

    __slots__ = ("_lo_amp", "_lo_freq", "_hi_amp", "_hi_freq")

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._lo_amp = _DEFAULT_AMPLITUDE
        self._lo_freq = _DEFAULT_FREQUENCY
        self._hi_amp = _DEFAULT_AMPLITUDE
        self._hi_freq = _DEFAULT_FREQUENCY

    def decode(self, data: bytes | bytearray) -> int:
        """Applies one 4-byte encoded frame to the decoder state.

        :return: The number of samples the frame carried (0 means the
            frame requested no state update).
        """
        value = data[0] | (data[1] << 8) | (data[2] << 16) | (data[3] << 24)
        packet_type = (value >> 30) & 0x3

        if packet_type == 0:
            return 0

        if packet_type == 1:
            if value & 0xFFFFF == 0:
                # one5bit: single differential sample
                self._apply_5bit((value >> 25) & 0x1F, (value >> 20) & 0x1F)
                return 1
            if value & 0x3 == 0:
                # one7bit: single absolute sample (dekuNukem's table)
                self._lo_amp = _am_7bit((value >> 23) & 0x7F)
                self._lo_freq = _fm_7bit((value >> 16) & 0x7F)
                self._hi_amp = _am_7bit((value >> 9) & 0x7F)
                self._hi_freq = _fm_7bit((value >> 2) & 0x7F)
                return 1
            # three7bit: one absolute component + two differential samples
            high_select = value & 0x1
            freq_select = (value >> 2) & 0x1
            code_7bit = (value >> 23) & 0x7F
            if high_select:
                if freq_select:
                    self._hi_freq = _fm_7bit(code_7bit)
                else:
                    self._hi_amp = _am_7bit(code_7bit)
            else:
                if freq_select:
                    self._lo_freq = _fm_7bit(code_7bit)
                else:
                    self._lo_amp = _am_7bit(code_7bit)
            self._apply_5bit((value >> 18) & 0x1F, (value >> 13) & 0x1F)
            self._apply_5bit((value >> 8) & 0x1F, (value >> 3) & 0x1F)
            return 3

        if packet_type == 2:
            if value & 0x3FF == 0:
                # two5bit: two differential samples
                self._apply_5bit((value >> 25) & 0x1F, (value >> 20) & 0x1F)
                self._apply_5bit((value >> 15) & 0x1F, (value >> 10) & 0x1F)
                return 2
            # two7bit: one band absolute, the other differential
            high_select = value & 0x1
            fm_code = (value >> 1) & 0x7F
            am_code = (value >> 23) & 0x7F
            amfm_5bit = (value >> 18) & 0x1F
            if high_select:
                self._hi_amp = _am_7bit(am_code)
                self._hi_freq = _fm_7bit(fm_code)
                self._apply_5bit_low(amfm_5bit)
            else:
                self._lo_amp = _am_7bit(am_code)
                self._lo_freq = _fm_7bit(fm_code)
                self._apply_5bit_high(amfm_5bit)
            self._apply_5bit((value >> 13) & 0x1F, (value >> 8) & 0x1F)
            return 2

        # packet_type == 3 -> three5bit: three differential samples
        self._apply_5bit((value >> 25) & 0x1F, (value >> 20) & 0x1F)
        self._apply_5bit((value >> 15) & 0x1F, (value >> 10) & 0x1F)
        self._apply_5bit((value >> 5) & 0x1F, value & 0x1F)
        return 3

    def current_output(self) -> tuple[float, float, float, float]:
        """The decoder state as (low_amp, low_freq, high_amp, high_freq)."""
        return (
            self._amp_to_01(self._lo_amp),
            (2.0**self._lo_freq) * _CENTER_FREQ_LOW,
            self._amp_to_01(self._hi_amp),
            (2.0**self._hi_freq) * _CENTER_FREQ_HIGH,
        )

    def _apply_5bit(self, lo_code: int, hi_code: int) -> None:
        self._apply_5bit_low(lo_code)
        self._apply_5bit_high(hi_code)

    def _apply_5bit_low(self, code: int) -> None:
        am_action, am_offset, fm_action, fm_offset = _COMMAND_TABLE[code]
        self._lo_amp = _apply_command(
            am_action, am_offset, self._lo_amp,
            _DEFAULT_AMPLITUDE, _MIN_AMPLITUDE, _MAX_AMPLITUDE,
        )
        self._lo_freq = _apply_command(
            fm_action, fm_offset, self._lo_freq,
            _DEFAULT_FREQUENCY, _MIN_FREQUENCY, _MAX_FREQUENCY,
        )

    def _apply_5bit_high(self, code: int) -> None:
        am_action, am_offset, fm_action, fm_offset = _COMMAND_TABLE[code]
        self._hi_amp = _apply_command(
            am_action, am_offset, self._hi_amp,
            _DEFAULT_AMPLITUDE, _MIN_AMPLITUDE, _MAX_AMPLITUDE,
        )
        self._hi_freq = _apply_command(
            fm_action, fm_offset, self._hi_freq,
            _DEFAULT_FREQUENCY, _MIN_FREQUENCY, _MAX_FREQUENCY,
        )

    @staticmethod
    def _amp_to_01(linear: float) -> float:
        if linear < _AMPLITUDE_THRESHOLD:
            return 0.0
        return min(1.0, 2.0 ** (linear + _AMP_NORMALIZATION_EXP))


class RumbleDecoder:
    """Decodes the full 8-byte rumble payload (left + right actuators)."""

    __slots__ = ("_left", "_right")

    def __init__(self):
        self._left = ActuatorRumbleDecoder()
        self._right = ActuatorRumbleDecoder()

    def reset(self) -> None:
        self._left.reset()
        self._right.reset()

    def decode(
        self, rumble_bytes: bytes | bytearray
    ) -> tuple[float, float, float, float] | None:
        """Applies one 8-byte rumble payload and returns the new output.

        :return: (low_amplitude, low_frequency, high_amplitude,
            high_frequency) — the equivalent of Yuzu's VibrationValue — or
            None when the frame carried no state update.
        """
        if len(rumble_bytes) < 8:
            return None

        left_samples = self._left.decode(rumble_bytes[0:4])
        right_samples = self._right.decode(rumble_bytes[4:8])
        if left_samples == 0 and right_samples == 0:
            return None

        l_lo_amp, l_lo_freq, l_hi_amp, l_hi_freq = self._left.current_output()
        r_lo_amp, r_lo_freq, r_hi_amp, r_hi_freq = self._right.current_output()

        # SDL exposes two motors while the Switch drives four (two per
        # side). Take the strongest amplitude per band and average the
        # frequencies.
        return (
            max(l_lo_amp, r_lo_amp),
            (l_lo_freq + r_lo_freq) * 0.5,
            max(l_hi_amp, r_hi_amp),
            (l_hi_freq + r_hi_freq) * 0.5,
        )


# Yuzu's RumblePlay frequency attenuation constants
_LF_SENSITIVITY_START = 140.0
_LF_SENSITIVITY_WIDTH = 400.0
_HF_SENSITIVITY_START = 200.0
_HF_SENSITIVITY_WIDTH = 700.0
_MIN_FREQUENCY_SCALE = 0.3

# Yuzu's SetVibration exponential curve factors
_AMPLITUDE_EXP_FACTOR = 0.35
_AMPLITUDE_HD_FACTOR = 1.0


def vibration_to_sdl(
    vibration: tuple[float, float, float, float],
    hd_rumble: bool = False,
) -> tuple[int, int]:
    """Convert a vibration value to SDL uint16 motor intensities.

    Mirrors Yuzu's pipeline: SetVibration applies the exponential amplitude
    curve (factor 1.0 when the target controller has HD rumble, 0.35
    otherwise), then RumblePlay attenuates the result by frequency.

    :param vibration: (low_amplitude, low_frequency, high_amplitude,
        high_frequency), as returned by RumbleDecoder.decode.
    :param hd_rumble: Whether the target physical controller has HD rumble
        (Switch Pro/Joy-Con, DualSense); skips the amplitude curve like Yuzu.
    :return: (low_frequency_motor, high_frequency_motor) as uint16 values.
    """
    low_amp, low_freq, high_amp, high_freq = vibration
    factor = _AMPLITUDE_HD_FACTOR if hd_rumble else _AMPLITUDE_EXP_FACTOR

    low_sdl = _amplitude_exp(low_amp, factor) * _frequency_scale(
        low_freq, _LF_SENSITIVITY_START, _LF_SENSITIVITY_WIDTH
    )
    high_sdl = _amplitude_exp(high_amp, factor) * _frequency_scale(
        high_freq, _HF_SENSITIVITY_START, _HF_SENSITIVITY_WIDTH
    )

    return (
        min(0xFFFF, max(0, int(low_sdl))),
        min(0xFFFF, max(0, int(high_sdl))),
    )


# DualSense (especially over Bluetooth) cannot absorb a HID rumble
# write on every Switch HD-rumble sample (~120 Hz). Writes share the
# gamepad HID channel with input; flooding them queues both rumble and
# button reads. Skip updates that the motors cannot resolve.
_SDL_MOTOR_DELTA = 512


def sdl_motors_need_update(
    previous: tuple[int, int] | None,
    current: tuple[int, int],
) -> bool:
    """True when *current* should be sent to SDL_RumbleGamepad."""
    if previous is None:
        return True
    if current == (0, 0) or previous == (0, 0):
        return current != previous
    return (
        abs(previous[0] - current[0]) > _SDL_MOTOR_DELTA
        or abs(previous[1] - current[1]) > _SDL_MOTOR_DELTA
    )


def _frequency_scale(freq: float, start: float, width: float) -> float:
    if freq <= start:
        return 1.0
    return max(1.0 - (freq - start) / width, _MIN_FREQUENCY_SCALE)


def _amplitude_exp(amplitude: float, factor: float) -> float:
    """Yuzu's process_amplitude_exp: perceptual curve scaled to uint16."""
    if amplitude <= 0.0:
        return 0.0
    amp = min(1.0, max(0.0, amplitude))
    return (amp + (amp**factor)) * 0.5 * 0xFFFF
