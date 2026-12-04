import http.client
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from embedmetal.config import ConfigManager
from embedmetal.state import RuntimeState
from embedmetal.store import SqliteStore
from embedmetal.web import WebServer, make_comm_credential


class CommAccessTests(unittest.TestCase):
    def start_web(self, credential):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        credential_file = directory / "comm-password.hash"
        credential_file.write_text(credential, encoding="ascii")
        config = ConfigManager(config_dir=directory)
        store = SqliteStore(directory / "records.db")
        self.addCleanup(store.close)
        web = WebServer(state=RuntimeState(), store=store, host="127.0.0.1", port=0,
                        config_mgr=config, comm_credential_file=credential_file,
                        on_restart=lambda: self.fail("Unexpected restart"))
        web.start()
        self.addCleanup(web.stop)
        self.port = web._server.server_address[1]
        return config

    def request(self, method, path, cookie=None, fields=None):
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if cookie is not None:
            headers["Cookie"] = cookie
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            body = urlencode(fields) if fields is not None else None
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode()
        finally:
            connection.close()

    def test_gate_covers_comm_and_settings_writes(self):
        config = self.start_web(make_comm_credential(b"example-test-password"))
        status, headers, page = self.request("GET", "/comm")
        self.assertEqual(status, 200)
        self.assertNotIn("WWW-Authenticate", headers)
        self.assertEqual(page.count("<input "), 1)
        self.assertIn('name="password" type="password"', page)
        self.assertNotIn('name="lcpmt_no"', page)

        status, headers, page = self.request("POST", "/comm/login",
                                            fields={"password": "incorrect-password"})
        self.assertEqual(status, 401)
        self.assertNotIn("Set-Cookie", headers)
        self.assertIn('role="alert"', page)

        protected = (
            ("POST", "/comm", {"lcpmt_no": "test-license"}),
            ("POST", "/system", {"infra_id": "UPDATED"}),
            ("POST", "/input-backend", {"input_backend": "gpio"}),
        )
        for method, path, fields in protected:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.request(method, path, fields=fields)[0], 401)

        self.assertEqual(config.get().shai.lcpmt_no, "")
        self.assertEqual(config.get().infra_id, "CD01")

        status, headers, _ = self.request("POST", "/comm/login",
                                         fields={"password": "example-test-password"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/comm")
        session = headers["Set-Cookie"]
        self.assertIn("HttpOnly", session)
        self.assertIn("SameSite=Strict", session)
        cookie = session.split(";", 1)[0]
        self.assertIn('name="lcpmt_no"', self.request("GET", "/comm", cookie)[2])
        suffix = "1" if cookie.endswith("0") else "0"
        self.assertNotIn('name="lcpmt_no"', self.request("GET", "/comm", cookie[:-1] + suffix)[2])

        for method, path, fields in protected:
            self.assertEqual(self.request(method, path, cookie, fields)[0], 303)
        self.assertEqual(config.get().shai.lcpmt_no, "test-license")
        self.assertEqual(config.get().infra_id, "UPDATED")
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.request("POST", "/process", fields={"enabled": "1"})[0], 303)

        expiration = int(cookie.split("=", 1)[1].split(".", 1)[0])
        with patch("embedmetal.web.time", return_value=expiration + 1):
            self.assertNotIn('name="lcpmt_no"', self.request("GET", "/comm", cookie)[2])
            self.assertEqual(self.request("POST", "/system", cookie)[0], 401)

    def test_invalid_credential_keeps_comm_locked(self):
        with self.assertLogs("embedmetal.web", level="ERROR"):
            self.start_web("invalid")
        self.assertIn('name="password"', self.request("GET", "/comm")[2])
        self.assertEqual(self.request("POST", "/comm/login", fields={"password": "example"})[0], 401)
        self.assertEqual(self.request("GET", "/api/state")[0], 200)


if __name__ == "__main__":
    unittest.main()
