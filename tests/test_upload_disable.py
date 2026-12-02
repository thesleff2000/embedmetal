import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.record import Mode
from embedmetal.state import RuntimeState
from embedmetal.store import SqliteStore
from embedmetal.upload import UploadWorker


class UploadDisableTests(unittest.TestCase):
    def test_disabling_waits_for_inflight_and_stops_remaining_batch(self):
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        calls = []

        class Store:
            def list_pending(self, limit, *, test_only=False):
                return [{'record_id': '1'}, {'record_id': '2'}]

            def update_shai_result(self, record_id, **kwargs):
                pass

        class Client:
            def send_infra_receive(self, payload):
                calls.append(payload)
                started.set()
                if not release.wait(2):
                    raise RuntimeError('test timed out')
                return SimpleNamespace(ok=True, code=200, response_text='',
                                       infra_data_no='', procs_data_no='')

        worker = UploadWorker(store=Store(), client=Client(), enabled=True,
                              lcpmt_no='id', apiky_nm='key', max_record_age_sec=0)
        with patch('embedmetal.upload.build_payload_from_row', return_value={}):
            sending = threading.Thread(target=worker._tick)
            sending.start()
            self.assertTrue(started.wait(2))
            disabling = threading.Thread(target=lambda: (worker.reconfigure(enabled=False), finished.set()))
            disabling.start()
            deadline = time.monotonic() + 2
            while worker.status()['enabled'] and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertFalse(worker.status()['enabled'])
            self.assertFalse(finished.wait(0.05))
            release.set()
            sending.join(2)
            disabling.join(2)
            self.assertFalse(sending.is_alive())
            self.assertTrue(finished.is_set())
            self.assertEqual(len(calls), 1)
            self.assertFalse(worker.status()['enabled'])
            worker._tick()
            self.assertEqual(len(calls), 1)

    def test_test_mode_can_send_specimens_while_product_upload_is_off(self):
        with tempfile.TemporaryDirectory() as directory, closing(
            SqliteStore(Path(directory) / 'records.db')
        ) as store:
            state = RuntimeState()
            sent = []

            class Client:
                def send_infra_receive(self, payload):
                    sent.append(payload['limit_crtr_artcl_cd'])
                    state.mode = Mode.PRODUCT
                    return SimpleNamespace(ok=True, code=200, response_text='',
                                           infra_data_no='', procs_data_no='')

            sql = """INSERT INTO records
                (record_id, infra_id, category, mode, msrmt_vl, ccp_type_cd, limit_crtr_artcl_cd,
                 prdct_yn, check_type, photo_started_at, photo_ended_at, photo_duration_ms, created_at)
                VALUES (?, 'CD01', 'NO_DETECT', ?, '0', 'C0030', ?, 'N', 'D', '', '', 30, ?)"""
            for rid, mode, code in [('1', Mode.PRODUCT, 'CD000'), ('2', Mode.TEST_FE, 'CD001'),
                                    ('3', Mode.TEST_SUS, 'CD002')]:
                store._conn.execute(sql, (rid, mode.value, code, rid))

            worker = UploadWorker(store=store, client=Client(), state=state, enabled=False,
                                  lcpmt_no='id', apiky_nm='key', max_record_age_sec=0)
            worker._tick()
            self.assertEqual(sent, [])
            state.mode = Mode.TEST_FE
            self.assertTrue(worker.status()['enabled'])
            worker._tick()
            self.assertEqual(sent, ['CD001'])
            self.assertEqual([r['record_id'] for r in store.list_pending()], ['1', '3'])
            self.assertFalse(worker.status()['enabled'])


if __name__ == '__main__':
    unittest.main()
