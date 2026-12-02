import http.client
import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.config import ConfigManager
from embedmetal.state import RuntimeState
from embedmetal.store import SqliteStore
from embedmetal.web import WebServer


class ProcessControlTests(unittest.TestCase):
    def test_process_control_matches_communication_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            config = ConfigManager(config_dir=directory)
            state = RuntimeState()
            store = SqliteStore(Path(directory) / 'records.db')
            updates = []
            config.add_shai_listener(lambda setting: updates.append(setting.enabled))
            web = WebServer(state=state, store=store, host='127.0.0.1', port=0,
                            config_mgr=config)
            web.start()
            try:
                port = web._server.server_address[1]
                def request(method, path, data=None):
                    conn = http.client.HTTPConnection('127.0.0.1', port)
                    conn.request(method, path, urlencode(data) if data is not None else None,
                                 {'Content-Type': 'application/x-www-form-urlencoded'})
                    response = conn.getresponse()
                    status, body = response.status, response.read().decode()
                    conn.close()
                    return status, body

                self.assertIn('role="switch"', request('GET', '/')[1])
                self.assertIn('aria-hidden="true">비활성', request('GET', '/')[1])
                self.assertEqual(request('POST', '/process', {'enabled': '1'})[0], 303)
                self.assertTrue(config.get().shai.enabled)
                self.assertTrue(ConfigManager(config_dir=directory).get().shai.enabled)
                self.assertTrue(json.loads(request('GET', '/api/state')[1])['shai_enabled'])
                self.assertIn('name="enabled" value="1" checked', request('GET', '/comm')[1])
                self.assertIn('aria-hidden="true">활성', request('GET', '/')[1])
                self.assertEqual(request('POST', '/process', {'enabled': '0'})[0], 303)
                self.assertFalse(config.get().shai.enabled)
                self.assertEqual(updates, [True, False])
                self.assertEqual(request('POST', '/process', {'enabled': 'invalid'})[0], 400)
                self.assertFalse(config.get().shai.enabled)
                self.assertTrue(state.running)

                self.assertEqual(request('POST', '/mode', {'mode': 'TEST_FE'})[0], 303)
                test_state = json.loads(request('GET', '/api/state')[1])
                self.assertTrue(test_state['shai_enabled'])
                self.assertTrue(test_state['shai_test_locked'])
                for path in ('/', '/test'):
                    self.assertIn('aria-hidden="true">활성 고정', request('GET', path)[1])
                self.assertIn('name="enabled" value="1" checked disabled', request('GET', '/comm')[1])
                self.assertEqual(request('POST', '/process', {'enabled': '0'})[0], 409)
                self.assertEqual(request('POST', '/comm', {'enabled': '1', 'batch_size': '5'})[0], 303)
                self.assertEqual(config.get().shai.batch_size, 5)
                self.assertFalse(config.get().shai.enabled)

                self.assertEqual(request('POST', '/mode', {'mode': 'PRODUCT'})[0], 303)
                self.assertFalse(json.loads(request('GET', '/api/state')[1])['shai_enabled'])
            finally:
                web.stop()
                store.close()


if __name__ == '__main__':
    unittest.main()
