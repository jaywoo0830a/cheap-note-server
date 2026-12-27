#!/bin/sh
# Disposable Compose stack. Does not require changing DNS or a machine's trust store.
set -eu
cd "$(dirname "$0")"
project="cheap-note-smoke-$$"
export NOTE_DOMAIN=notes.localhost NOTE_PORT=18765 HTTP_PORT=127.0.0.1:18080 HTTPS_PORT=127.0.0.1:18443
stack() {
    docker compose --env-file /dev/null -p "$project" -f compose.yaml -f compose.https.yaml "$@"
}
scratch=$(mktemp -d)
cleanup() {
    stack down -v --remove-orphans
    rm -f "$scratch/root.crt" "$scratch/db" "$scratch/login" "$scratch/note.zip" "$scratch/notes.json" "$scratch/result.zip"
    rmdir "$scratch"
}
trap cleanup EXIT
stack config -q
stack build server
printf 'sample password\nsample password\n' | stack run -T --rm server --init tester
stack up -d --wait --wait-timeout 90
stack exec -T caddy caddy validate --config /etc/caddy/Caddyfile
stack cp caddy:/data/caddy/pki/authorities/local/root.crt "$scratch/root.crt"
api() {
    curl -fsS --noproxy '*' --resolve notes.localhost:18443:127.0.0.1 --cacert "$scratch/root.crt" "$@"
}
base=https://notes.localhost:18443
api "$base/healthz" | grep -q '"ok"'
api -d '{"username":"tester","password":"sample password"}' "$base/v1/login" > "$scratch/login"
grep -q '"token"' "$scratch/login"
stack exec -T server python -c '
import io, sys, zipfile, sqlite3
db=sqlite3.connect(":memory:")
db.execute("CREATE TABLE example(id INTEGER)")
with zipfile.ZipFile(sys.stdout.buffer, "w") as archive:
    archive.writestr("note.db",db.serialize())
    archive.writestr("attachments/test.txt", b"hello")
' > "$scratch/note.zip"
token=$(sed -n 's/.*"token": "\([^"]*\)".*/\1/p' "$scratch/login")
api -H "Authorization: Bearer $token" --data-binary "@$scratch/note.zip" "$base/v1/notes?title=Demo" | grep -q '"rev": 1'
stack exec -T server python /app/server.py --backup > "$scratch/db"
grep -aq 'SQLite format' "$scratch/db"
stack down
stack up -d --wait --wait-timeout 90
api --retry 3 --retry-connrefused "$base/healthz" | grep -q '"ok"'
api -d '{"username":"tester","password":"sample password"}' "$base/v1/login" > "$scratch/login"
token=$(sed -n 's/.*"token": "\([^"]*\)".*/\1/p' "$scratch/login")
api -H "Authorization: Bearer $token" "$base/v1/notes" > "$scratch/notes.json"
id=$(sed -n 's/.*"id": "\([^"]*\)".*/\1/p' "$scratch/notes.json")
api -H "Authorization: Bearer $token" -H 'If-Match: "1"' "$base/v1/notes/$id" > "$scratch/result.zip"
cmp "$scratch/note.zip" "$scratch/result.zip"
echo 'Verified HTTPS, account and file persistence, backup and restart.'
