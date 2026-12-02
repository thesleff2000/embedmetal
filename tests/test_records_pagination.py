import http.client
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.state import RuntimeState
from embedmetal.store import SqliteStore
from embedmetal.web import WebServer


class RecordsPaginationTests(unittest.TestCase):
    def test_pages_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SqliteStore(Path(directory) / 'records.db')
            sql = ('INSERT INTO records (record_id, infra_id, category, mode, ccp_type_cd, '
                   'limit_crtr_artcl_cd, prdct_yn, check_type, photo_started_at, '
                   'photo_ended_at, photo_duration_ms, created_at) '
                   'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
            for i in range(45):
                ts = f'2026-12-02T14:00:{i:02d}'
                store._conn.execute(sql, (str(i), 'CD01', 'NO_DETECT', 'PRODUCT',
                                          'CCP', 'CD000', 'Y', 'A', ts, ts, 10, ts))
            self.assertEqual([r['record_id'] for r in store.list_recent(20, 20)],
                             [str(i) for i in range(24, 4, -1)])
            web = WebServer(state=RuntimeState(), store=store, host='127.0.0.1', port=0)
            web.start()
            try:
                def get(query):
                    connection = http.client.HTTPConnection('127.0.0.1', web._server.server_address[1])
                    connection.request('GET', '/records' + query)
                    response = connection.getresponse()
                    text = response.read().decode('utf-8')
                    self.assertEqual(response.status, 200)
                    connection.close()
                    return text

                first = get('')
                self.assertIn('14:00:44', first)
                self.assertNotIn('14:00:24', first)
                self.assertIn('/records?page=2', first)
                second = get('?page=2')
                self.assertIn('14:00:24', second)
                self.assertNotIn('14:00:44', second)
                self.assertIn('/records?page=1', second)
                self.assertIn('/records?page=3', second)
                self.assertIn('14:00:00', get('?page=999'))
                self.assertIn('14:00:44', get('?page=invalid'))
                self.assertIn('14:00:44', get('?page=-1'))
            finally:
                web.stop()
                store.close()


if __name__ == '__main__':
    unittest.main()
