"""Exercise the Rust client against a temporary loopback library."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from server import Library, initialize

if __name__ == "__main__":
    client = Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parents[1] / "cheap-note"
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "test.sqlite3"
        initialize(db, "tester", "test password")
        with Library(("127.0.0.1", 0), db) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            address = "http://127.0.0.1:%d" % server.server_port
            try:
                subprocess.run(["cargo", "test", "-p", "note-ui", "--lib", "cloud_round_trip", "--", "--ignored"],
                               cwd=client, env=dict(os.environ, TEST_SERVER=address), check=True)
            finally:
                server.shutdown()
