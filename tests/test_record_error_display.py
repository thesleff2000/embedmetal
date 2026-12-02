import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from embedmetal.config import ConfigManager
from embedmetal.state import RuntimeState
from embedmetal.web import _render_records_page


class RecordStore:
    def list_recent(self, limit, offset=0):
        return [{
            'category': 'NO_DETECT', 'created_at': '2026-12-02T12:00:00',
            'mode': 'PRODUCT', 'limit_crtr_artcl_cd': 'CD000', 'msrmt_vl': '0',
            'photo_duration_ms': 100, 'siren_started_at': None,
            'shai_status': 'failed', 'shai_code': 500,
            'shai_response': '인증 실패 <script>secret-key</script> permit-number',
        }]

    def count_by_shai_status(self):
        return {'failed': 1}

    def count_by_category(self):
        return {'NO_DETECT': 1}


class RecordErrorDisplayTests(unittest.TestCase):
    def test_failure_reason_escaped_and_credentials_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = ConfigManager(config_dir=directory)
            cfg.update_shai(apiky_nm='secret-key', lcpmt_no='permit-number')
            result = _render_records_page(RuntimeState(), RecordStore(), cfg)
            self.assertIn('사유 (500):', result)
            self.assertIn('인증 실패 &lt;script&gt;[가림]&lt;/script&gt; [가림]', result)
            self.assertNotIn('secret-key', result)
            self.assertNotIn('permit-number', result)
            self.assertNotIn('<script>secret-key</script>', result)


if __name__ == '__main__':
    unittest.main()
