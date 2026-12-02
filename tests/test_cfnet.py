import sys
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    import gpiozero  # noqa: F401
except ModuleNotFoundError:
    sys.modules["gpiozero"] = types.SimpleNamespace(Button=object)

from embedmetal.acquire import EdgeAcquirer
from embedmetal.cfnet import CfdiInputs


class FakeBus:
    def __init__(self, values):
        self.values = iter(values)
        self.closed = False

    def read_i2c_block_data(self, address, register, length):
        assert (address, register, length) == (0x20, 0xff, 2)
        value = next(self.values)
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.closed = True


class CfnetTests(unittest.TestCase):
    def test_polarity_and_existing_pulse_semantics(self):
        bus = FakeBus([[0xff, 0xff], [0xfd, 0xff], [0xfe, 0xff]])
        inputs = CfdiInputs(0, 1, 0, 5, bus=bus)
        events = []
        photo = EdgeAcquirer(source="photo", pin=1, handler=events.append,
                             min_duration_ms=0, button=inputs.photo)
        siren = EdgeAcquirer(source="siren", pin=0, handler=events.append,
                             latch_mode=True, button=inputs.siren)
        self.assertEqual(inputs._read(), 2)
        self.assertEqual(inputs._read(), 1)
        inputs.photo.update(True, 1.0, 0.005)
        inputs.photo.update(True, 1.006, 0.005)
        inputs.photo.update(False, 2.0, 0.005)
        inputs.photo.update(False, 2.006, 0.005)
        inputs.siren.update(True, 3.0, 0.005)
        inputs.siren.update(True, 3.006, 0.005)
        self.assertEqual([e.source for e in events], ["photo", "siren"])
        self.assertFalse(events[0].stuck)
        self.assertEqual(events[1].duration_ms, 0)
        photo.close()
        siren.close()
        inputs.close()
        self.assertTrue(bus.closed)

    def test_read_error_is_not_reported_as_inactive(self):
        bus = FakeBus([[0xff, 0xff], OSError("lost")])
        inputs = CfdiInputs(0, 1, 0, 5, bus=bus)
        inputs.start()
        deadline = time.monotonic() + 1
        while inputs.error is None and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertIsInstance(inputs.error, OSError)
        inputs.close()
        self.assertTrue(bus.closed)

    def test_invalid_configuration_fails_before_read(self):
        bus = FakeBus([])
        for address, photo, siren in [(8, 1, 0), (0, 16, 0), (0, 1, 1)]:
            with self.assertRaises(ValueError):
                CfdiInputs(address, photo, siren, 5, bus=bus)


if __name__ == "__main__":
    unittest.main()
