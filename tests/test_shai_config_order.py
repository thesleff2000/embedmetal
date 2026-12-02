import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.config import ConfigManager


class ShaiConfigOrderTests(unittest.TestCase):
    def test_concurrent_updates_notify_in_saved_order(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ConfigManager(config_dir=directory)
            started = threading.Event()
            release = threading.Event()
            off_done = threading.Event()
            states = []

            def listener(config):
                if config.enabled:
                    started.set()
                    if not release.wait(2):
                        raise RuntimeError('test timed out')
                states.append(config.enabled)

            manager.add_shai_listener(listener)
            on = threading.Thread(target=lambda: manager.update_shai(enabled=True))
            off = threading.Thread(target=lambda: (manager.update_shai(enabled=False), off_done.set()))
            on.start()
            self.assertTrue(started.wait(2))
            off.start()
            try:
                self.assertFalse(off_done.wait(0.05))
            finally:
                release.set()
                on.join(2)
                off.join(2)
            self.assertFalse(on.is_alive())
            self.assertFalse(off.is_alive())
            self.assertEqual(states, [True, False])
            self.assertFalse(manager.get().shai.enabled)
            self.assertFalse(ConfigManager(config_dir=directory).get().shai.enabled)


if __name__ == '__main__':
    unittest.main()
