import http.client
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.config import ConfigManager
from embedmetal.state import RuntimeState
from embedmetal.web import WebServer


class InputSettingsTests(unittest.TestCase):
    def test_selection_validates_saves_and_requests_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = ConfigManager(config_dir=directory)
            calls = []
            web = WebServer(state=RuntimeState(), store=None, host='127.0.0.1',
                            port=0, config_mgr=cfg, on_restart=lambda: calls.append(True))
            web.start()
            try:
                port = web._server.server_address[1]
                def post(value):
                    client = http.client.HTTPConnection('127.0.0.1', port)
                    client.request('POST', '/input-backend', urlencode({'input_backend': value}),
                                   {'Content-Type': 'application/x-www-form-urlencoded'})
                    response = client.getresponse()
                    status = response.status
                    response.read()
                    client.close()
                    return status

                self.assertEqual(post('invalid'), 400)
                self.assertEqual(cfg.get().input_backend, 'gpio')
                self.assertEqual(post('gpio'), 303)
                self.assertEqual(calls, [])
                self.assertEqual(post('cfnet'), 200)
                self.assertEqual(cfg.get().input_backend, 'cfnet')
                self.assertEqual(ConfigManager(config_dir=directory).get().input_backend, 'cfnet')
                self.assertEqual(calls, [True])
            finally:
                web.stop()


if __name__ == '__main__':
    unittest.main()
