from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import InputProvider


class BaseInputBackend(ABC):
    backend_id = "base"

    def __init__(self):
        self.last_error = ""

    @abstractmethod
    def list_providers(self) -> list[InputProvider]:
        raise NotImplementedError

    @abstractmethod
    def claim(self, provider_id: str, controller_index: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def release(self, provider_id: str, controller_index: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def poll(self) -> dict[str, dict[str, Any]]:
        raise NotImplementedError

    def apply_rumble(
        self,
        provider_id: str,
        vibration: tuple[float, float, float, float],
        duration_ms: int = 1000,
    ) -> bool:
        """Applies rumble on the physical device backing a provider.

        :param vibration: (low_amplitude, low_frequency, high_amplitude,
            high_frequency) with amplitudes 0.0-1.0 and frequencies in Hz.

        Backends without rumble support keep this default no-op.
        """
        return False

    def shutdown(self) -> None:
        return
