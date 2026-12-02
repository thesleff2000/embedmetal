import http.client
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.state import RuntimeState
from embedmetal.store import SqliteStore
from embedmetal.web import WebServer


class NoDemoTests(unittest.TestCase):
    def test_demo_is_unavailable_even_with_legacy_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SqliteStore(Path(directory) / 'records.db')
            web = WebServer(state=RuntimeState(), store=store, host='127.0.0.1',
                            port=0, show_inject=True)
            web.start()
            try:
                client = http.client.HTTPConnection('127.0.0.1', web._server.server_address[1])
                client.request('GET', '/')
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertNotIn('DEMO', response.read().decode())
                client.request('POST', '/inject', 'kind=DETECT',
                               {'Content-Type': 'application/x-www-form-urlencoded'})
                response = client.getresponse()
                self.assertEqual(response.status, 404)
                response.read()
                self.assertEqual(store.list_recent(), [])
                client.close()
            finally:
                web.stop()
                store.close()


if __name__ == '__main__':
    unittest.main()
