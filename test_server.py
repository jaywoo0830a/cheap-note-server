import http.client
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from server import Library, initialize, valid_archive


def archive(extra=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as out:
        out.writestr("note.db", b"SQLite format 3\0")
        if extra:
            out.writestr(extra, b"data")
    return buffer.getvalue()


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.sqlite3"
        initialize(self.db, "owner", "private password")
        self.start()

    def start(self):
        self.server = Library(("127.0.0.1", 0), self.db)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, status, body=None, token=None, rev=None):
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + token
        if rev:
            headers["If-Match"] = '"%d"' % rev
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            connection.request(method, "/v1/" + path, body, headers)
            response = connection.getresponse()
            data = response.read()
            self.assertEqual(response.status, status)
            return data if response.getheader("Content-Type") == "application/zip" else json.loads(data)
        finally:
            connection.close()

    def login(self):
        return self.request("POST", "login", 200, b'{"username":"owner","password":"private password"}')["token"]

    def test_permissions(self):
        self.request("GET", "notes", 401)
        self.request("POST", "notes?title=X", 401, archive(), "invalid")
        self.request("POST", "login", 401, b'{"username":"owner","password":"wrong"}')
        self.server.next_login = float("inf")
        self.request("POST", "login", 429, b'{"username":"owner","password":"private password"}')

    def test_restart_and_revisions(self):
        token = self.login()
        self.request("POST", "notes?title=X", 422, b"bad", token)
        data = archive("attachments/file")
        key = self.request("POST", "notes?title=A", 200, data, token)["id"]
        path = "notes/" + key
        self.request("PATCH", path+"?title=B", 200, token=token, rev=1)
        self.request("DELETE", path, 409, token=token, rev=1)
        self.server.shutdown()
        self.start()
        self.request("GET", "notes", 401, token=token)
        token = self.login()
        self.assertEqual(self.request("GET", "notes", 200, token=token)[0]["title"], "B")
        self.assertEqual(self.request("GET", path, 200, token=token, rev=2), data)
        self.server.sessions[token] = 0
        self.request("GET", path, 401, token=token, rev=2)

    def test_unsafe_names(self):
        for name in ("attachments/../secret", "/etc/file", "attachments/C:/file", "notes/foo/note.db"):
            self.assertFalse(valid_archive(archive(name)))

    def test_snapshot(self):
        from server import backup, restore
        token = self.login()
        self.request("POST", "notes?title=Snapshot", 200, archive(), token)
        snapshot = io.BytesIO()
        backup(self.db, snapshot)
        restored = self.db.with_name("restored.db")
        restore(restored, io.BytesIO(snapshot.getvalue()))
        with self.assertRaises(FileExistsError):
            restore(restored, io.BytesIO(snapshot.getvalue()))
        self.db = restored
        self.start()
        self.assertEqual(self.request("GET", "notes", 200, token=self.login())[0]["title"], "Snapshot")

    def test_health(self):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            connection.request("GET", "/healthz")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), {"status": "ok"})
        finally:
            connection.close()
