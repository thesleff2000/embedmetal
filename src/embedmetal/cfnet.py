"""Read CFDI-16B inputs without modifying any CFNET outputs."""

from __future__ import annotations

import threading
import time


class _Input:
    def __init__(self, channel: int, active: bool) -> None:
        self.channel = channel
        self.is_active = active
        self.when_activated = None
        self.when_deactivated = None
        self._candidate = active
        self._changed_at = 0.0

    def update(self, active: bool, now: float, debounce: float) -> None:
        if active != self._candidate:
            self._candidate = active
            self._changed_at = now
        if active != self.is_active and now - self._changed_at >= debounce:
            self.is_active = active
            callback = self.when_activated if active else self.when_deactivated
            if callback is not None:
                callback()

    def close(self) -> None:
        self.when_activated = None
        self.when_deactivated = None


class CfdiInputs:
    def __init__(self, address: int, photo_channel: int, siren_channel: int,
                 bounce_ms: float, *, bus=None) -> None:
        if type(address) is not int or not 0 <= address <= 7:
            raise ValueError("CFNET address must be 0..7")
        if any(type(c) is not int or not 0 <= c <= 15
               for c in (photo_channel, siren_channel)):
            raise ValueError("CFNET channels must be 0..15")
        if photo_channel == siren_channel or bounce_ms < 0:
            raise ValueError("CFNET channels must differ and bounce_ms must be nonnegative")
        if bus is None:
            from smbus import SMBus
            bus = SMBus(1)
        self._bus = bus
        self._address = 0x20 + address
        self._debounce = bounce_ms / 1000.0
        self._stop = threading.Event()
        self._thread = None
        self.error = None
        try:
            state = self._read()
        except Exception:
            self._bus.close()
            raise
        self.photo = _Input(photo_channel, bool(state & (1 << photo_channel)))
        self.siren = _Input(siren_channel, bool(state & (1 << siren_channel)))

    def _read(self) -> int:
        low, high = self._bus.read_i2c_block_data(self._address, 0xff, 2)
        return ~(low | (high << 8)) & 0xffff

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cfdi-input", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            # shortcut: polling can miss short pulses, validate minimum width on the machine.
            while not self._stop.wait(0.002):
                state = self._read()
                now = time.monotonic()
                for signal in (self.photo, self.siren):
                    signal.update(bool(state & (1 << signal.channel)), now, self._debounce)
        except Exception as exc:
            self.error = exc

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self._bus.close()
