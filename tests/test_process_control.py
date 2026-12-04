import http.client
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.config import ConfigManager
from embedmetal.matcher import Matcher
from embedmetal.processor import Processor
from embedmetal.record import Mode, RecordCategory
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
                test_page = request('GET', '/test')[1]
                self.assertIn('id="test-exit-form"', test_page)
                self.assertIn('test 공정을 종료하고 검출 모드로 전환하시겠습니까?', test_page)
                self.assertIn('name="enabled" value="1" checked disabled', request('GET', '/comm')[1])
                self.assertEqual(request('POST', '/process', {'enabled': '0'})[0], 409)
                self.assertEqual(request('POST', '/comm', {'enabled': '1', 'batch_size': '5'})[0], 303)
                self.assertEqual(config.get().shai.batch_size, 5)
                self.assertFalse(config.get().shai.enabled)

                for _ in range(2):
                    self.assertEqual(request('POST', '/mode', {'mode': 'PRODUCT'})[0], 303)
                product_state = json.loads(request('GET', '/api/state')[1])
                self.assertEqual(product_state['mode'], 'PRODUCT')
                self.assertFalse(product_state['shai_test_locked'])
                self.assertFalse(product_state['shai_enabled'])
                self.assertNotIn('id="test-exit-form"', request('GET', '/test')[1])
            finally:
                web.stop()
                store.close()

    def test_pending_photo_retains_test_mode_after_exit(self):
        state = RuntimeState(initial_mode=Mode.TEST_PRODUCT)
        records = []
        processor = Processor(state=state, infra_id='test', handler=records.append)
        ended_at = datetime.now()
        photo = SimpleNamespace(source='photo', started_at=ended_at - timedelta(milliseconds=50),
                                ended_at=ended_at, duration_ms=50.0, stuck=False)

        with Matcher(handler=processor.on_detection, pending_timeout_sec=60,
                     mode_provider=lambda: state.mode) as matcher:
            matcher.on_photo(photo)
            self.assertEqual(matcher.pending_count, 1)
            state.mode = Mode.PRODUCT

        self.assertEqual(
            [(record.mode, record.category) for record in records],
            [(Mode.TEST_PRODUCT, RecordCategory.NO_DETECT)],
        )


if __name__ == '__main__':
    unittest.main()
