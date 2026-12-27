"""Single-owner Cheap Note library. Run behind an HTTPS reverse proxy."""
import argparse
import getpass
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import shutil
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MAX = 128 * 1024**2
SESSION_SECONDS = 12 * 3600


def derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)


def initialize(path, username, password):
    if not username.strip() or len(password) < 12:
        raise ValueError("Provide a username and at least 12 password characters")
    salt = secrets.token_bytes(16)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE owner(name TEXT, salt BLOB, digest BLOB)")
        db.execute("CREATE TABLE notes(id TEXT PRIMARY KEY, title TEXT, rev INTEGER, data BLOB)")
        db.execute("INSERT INTO owner VALUES (?,?,?)", (username.strip(), salt, derive(password, salt)))


def backup(path, output):
    """Stream a consistent snapshot, including changes committed to SQLite's WAL."""
    if not os.path.isfile(path):
        raise ValueError("No library to back up")
    with tempfile.TemporaryDirectory(dir=os.path.dirname(path) or ".") as tmp:
        snapshot = os.path.join(tmp, "backup.db")
        with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(snapshot)) as target:
            db.backup(target)
        with open(snapshot, "rb") as stream:
            shutil.copyfileobj(stream, output)


def restore(path, source):
    """Publish a verified backup only into an empty destination."""
    with tempfile.TemporaryDirectory(dir=os.path.dirname(path) or ".") as tmp:
        snapshot = os.path.join(tmp, "restore.db")
        with open(snapshot, "xb") as stream:
            shutil.copyfileobj(source, stream)
        with closing(sqlite3.connect(snapshot)) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Invalid SQLite backup")
            if len(db.execute("SELECT name,salt,digest FROM owner").fetchall()) != 1:
                raise ValueError("Invalid owner")
            db.execute("SELECT id,title,rev,data FROM notes LIMIT 0")
        os.link(snapshot, path)


class Library(ThreadingHTTPServer):
    def __init__(self, address, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            self.owner = db.execute("SELECT * FROM owner").fetchone()
        if not self.owner:
            raise ValueError("Initialize the library first")
        self.sessions = {}
        self.lock = threading.Lock()
        self.transfers = threading.BoundedSemaphore(2)
        self.next_login = 0
        super().__init__(address, Handler)


def valid_archive(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if len(names) > 10000 or len(set(names)) != len(names) or "note.db" not in names:
                return False
            for name in names:
                if name not in ("note.db", "source.pdf") and not name.startswith("attachments/"):
                    return False
                if "\\" in name or ":" in name or any(p in ("", ".", "..") for p in name.split("/")):
                    return False
            if sum(i.file_size for i in archive.infolist()) > 512 * 1024**2:
                return False
            with archive.open("note.db") as f:
                return f.read(16) == b"SQLite format 3\0" and archive.testzip() is None
    except (ValueError, RuntimeError, OSError, EOFError, zlib.error, zipfile.BadZipFile):
        return False


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(90)
        super().setup()

    def log_request(self, code="-", size="-"):
        # Titles in the query string are private.
        self.log_message("%s %s", self.command, code)

    def reply(self, status, value=None):
        binary = isinstance(value, bytes)
        body = value if binary else json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/zip" if binary else "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self, limit):
        n = int(self.headers.get("Content-Length", "-1"))
        if not 0 < n <= limit or self.headers.get("Transfer-Encoding"):
            raise ValueError
        body = self.rfile.read(n)
        if len(body) != n:
            raise ValueError
        return body

    def login(self):
        payload = json.loads(self.body(4096))
        if not isinstance(payload, dict) or not isinstance(payload.get("password"), str):
            raise ValueError
        server = self.server
        with server.lock:
            now = time.monotonic()
            if now < server.next_login:
                return self.reply(429)
            server.next_login = now + 1
        name, salt, digest = server.owner
        if not hmac.compare_digest(derive(payload["password"], salt), digest) or payload.get("username") != name:
            return self.reply(401)
        token = secrets.token_urlsafe(32)
        with server.lock:
            server.sessions = {k: v for k, v in server.sessions.items() if v > now}
            server.sessions[token] = now + SESSION_SECONDS
        self.reply(200, {"token": token})

    def dispatch(self):
        try:
            route = urlsplit(self.path)
            if route.path == "/healthz" and self.command == "GET":
                with closing(sqlite3.connect(self.server.path, timeout=2)) as db:
                    if not db.execute("SELECT 1 FROM owner").fetchone():
                        return self.reply(503)
                    db.execute("SELECT id FROM notes LIMIT 1")
                return self.reply(200, {"status": "ok"})
            if route.path == "/v1/login" and self.command == "POST":
                return self.login()
            token = self.headers.get("Authorization", "")
            if not token.startswith("Bearer "):
                return self.reply(401)
            logout = self.command == "POST" and route.path == "/v1/logout"
            with self.server.lock:
                valid = self.server.sessions.get(token[7:], 0) > time.monotonic()
                if valid and logout:
                    del self.server.sessions[token[7:]]
            if not valid:
                return self.reply(401)
            if logout:
                return self.reply(200)
            if not self.server.transfers.acquire(False):
                return self.reply(503)
            try:
                with closing(sqlite3.connect(self.server.path, timeout=15)) as db:
                    self.notes(db, route)
            finally:
                self.server.transfers.release()
        except (ConnectionError, TimeoutError):
            # A client can leave during a transfer.
            self.close_connection = True
        except (ValueError, OverflowError):
            self.reply(400)
        except sqlite3.Error:
            self.reply(503)

    def notes(self, db, route):
        match = re.fullmatch(r"/v1/notes(?:/([0-9a-f]{32}))?", route.path)
        if not match:
            return self.reply(404)
        key = match[1]
        method = self.command
        if not key and method == "GET":
            rows = db.execute("SELECT id,title,rev,length(data) FROM notes ORDER BY title,id")
            return self.reply(200, [dict(id=k, title=t, rev=r, size=s) for k,t,r,s in rows])
        if key:
            rev = int(self.headers.get("If-Match", "0").strip('"'))
            if method == "GET":
                row = db.execute("SELECT data FROM notes WHERE id=? AND rev=?", (key, rev)).fetchone()
                return self.reply(200, row[0]) if row else self.reply(409)
        if method in ("POST", "PUT", "PATCH"):
            title = parse_qs(route.query).get("title", [""])[0].strip()
            if not title or len(title) > 256 or not title.isprintable():
                raise ValueError
        if method in ("POST", "PUT"):
            if int(self.headers.get("Content-Length", "0")) > MAX:
                return self.reply(413)
            data = self.body(MAX)
            if not valid_archive(data):
                return self.reply(422)
        with db:
            if not key and method == "POST":
                key, rev = secrets.token_hex(16), 0
                result = db.execute("INSERT INTO notes VALUES (?,?,1,?)", (key, title, data))
            elif key and method == "PUT":
                result = db.execute("UPDATE notes SET title=?,data=?,rev=rev+1 WHERE id=? AND rev=?",
                                    (title, data, key, rev))
            elif key and method == "PATCH":
                result = db.execute("UPDATE notes SET title=?,rev=rev+1 WHERE id=? AND rev=?", (title,key,rev))
            elif key and method == "DELETE":
                result = db.execute("DELETE FROM notes WHERE id=? AND rev=?", (key,rev))
            else:
                return self.reply(405)
        if result.rowcount != 1:
            return self.reply(409)
        self.reply(200, dict(id=key, rev=rev+1))

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = dispatch


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=os.getenv("CHEAP_NOTE_DB", "library.sqlite3"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--init", metavar="USERNAME")
    action.add_argument("--backup", action="store_true", help="Write a snapshot to standard output")
    action.add_argument("--restore", action="store_true", help="Read a snapshot into an empty library")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--bind", default=os.getenv("CHEAP_NOTE_BIND", "127.0.0.1"))
    args = parser.parse_args()
    if args.backup:
        if sys.stdout.isatty():
            parser.error("Redirect stdout to a backup file")
        backup(args.db, sys.stdout.buffer)
    elif args.restore:
        if os.path.exists(args.db):
            parser.error("Restore requires an empty destination")
        restore(args.db, sys.stdin.buffer)
    elif args.init is not None:
        if os.path.exists(args.db):
            parser.error("Database exists. Choose another --db to create a new library.")
        password = getpass.getpass("Password (12+ characters): ")
        if password != getpass.getpass("Repeat password: "):
            parser.error("Passwords differ")
        try:
            initialize(args.db, args.init, password)
        except ValueError as error:
            parser.error(str(error))
    elif os.path.isfile(args.db):
        print(f"Cheap Note listening on {args.bind}:{args.port}")
        Library((args.bind, args.port), args.db).serve_forever()
    else:
        parser.error("Run with --init USERNAME first")
