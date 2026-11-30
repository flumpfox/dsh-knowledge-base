#!/usr/bin/env python3
"""Minimal Rocket.Chat REST API v1 mock for testing `kb.py fetch --kind rocketchat`.

Serves the endpoints the Rocket.Chat reader uses, in the 6.x/7.x shape:

  GET /api/v1/me
  GET /api/v1/channels.list      public channels
  GET /api/v1/groups.list        private groups
  GET /api/v1/channels.history   roomId, count, offset, oldest, latest
  GET /api/v1/groups.history
  GET /api/v1/chat.getThreadMessages
  GET /api/v1/chat.getMessage
  GET /__stats

Authentication is the personal access token pair Rocket.Chat expects:
`X-Auth-Token: test-token` and `X-User-Id: u_alice`. Anything else answers 401,
which is what the real server does for an expired token.

The fixture encodes three situations a real import meets:

* one reply posted with "also send to channel" off (`tshow: false`): the channel
  history does not return it, so the reader must take the thread endpoint;
* a system message (`t: "uj"`) that must not become text;
* a file upload and a rich attachment, both linked, never downloaded.

History is paged two messages at a time and the channel list one row at a
time, so both paging loops run without a slow server.

Run: python tests/mock_rocketchat.py [--port 0]   (prints PORT=<n> on stdout)

`--tls-cert` and `--tls-key` serve the same API over HTTPS with that certificate,
which is how a test proves that a rejected certificate names `--insecure` and that
the flag accepts it. `--rate-limit N` answers the first N history requests with the
same `429` a loaded Rocket.Chat sends ("wait 1 seconds" plus `Retry-After`), so a
test can prove the reader waits and retries instead of failing the import.
"""
from __future__ import annotations

import argparse
import json
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TOKEN = "test-token"
USER_ID = "u_alice"

USERS = {
    "u_alice": {"_id": "u_alice", "username": "alice", "name": "Alice Ivanova"},
    "u_bob": {"_id": "u_bob", "username": "bob", "name": "Bob Petrov"},
}

CHANNELS = [
    {"_id": "ROOMops0000000001", "name": "ops", "type": "channel", "ts": "2026-11-01T00:00:00.000Z"},
    {"_id": "ROOMdba0000000002", "name": "dba-team", "type": "private", "ts": "2026-11-02T00:00:00.000Z"},
    # A channel with no messages at all: selecting only it must be refused before
    # the writer sees no page and tombstones the whole base.
    {"_id": "ROOMempty000000003", "name": "archive", "type": "channel", "ts": "2026-11-03T00:00:00.000Z"},
]


def msg(mid, room, user, stamp, text, **extra):
    payload = {
        "_id": mid,
        "rid": room,
        "msg": text,
        "ts": stamp,
        "_updatedAt": stamp,
        "u": USERS[user],
    }
    payload.update(extra)
    return payload


OPS_MESSAGES = [
    msg("mOpsThread1", "ROOMops0000000001", "u_alice", "2026-11-20T10:00:00.000Z",
        "Как ротировать пароли Patroni в двух ЦОД?", tcount=3),
    msg("rOps1", "ROOMops0000000001", "u_bob", "2026-11-20T10:05:00.000Z",
        "Сначала drain лидера, потом patronictl restart", tmid="mOpsThread1"),
    msg("rOps2", "ROOMops0000000001", "u_alice", "2026-11-20T10:10:00.000Z",
        "На pg02 тоже?", tmid="mOpsThread1", tshow=False),
    msg("rOps3", "ROOMops0000000001", "u_bob", "2026-11-20T10:12:00.000Z",
        "Да, по очереди", tmid="mOpsThread1"),
    msg("mOpsDay1", "ROOMops0000000001", "u_alice", "2026-11-20T11:00:00.000Z",
        "Сегодня дежурю по базам"),
    msg("mOpsDay2", "ROOMops0000000001", "u_bob", "2026-11-21T09:00:00.000Z",
        "Схема после миграции",
        file={"_id": "fileOps1", "name": "schema.png", "type": "image/png"},
        attachments=[{"title": "Ранбук", "title_link": "https://wiki.example/runbook",
                      "text": "Проверено на pg01"}]),
    msg("mOpsDay3", "ROOMops0000000001", "u_alice", "2026-11-30T12:00:00.000Z",
        "Вышли на новый релиз"),
    msg("mOpsJoin", "ROOMops0000000001", "u_bob", "2026-11-30T12:01:00.000Z",
        "bob joined the channel", t="uj"),
    msg("mOpsThread2", "ROOMops0000000001", "u_bob", "2026-11-30T12:30:00.000Z",
        "Куда класть бэкапы после переезда?", tcount=1),
    msg("rOps4", "ROOMops0000000001", "u_alice", "2026-11-30T12:35:00.000Z",
        "В /backup, как раньше", tmid="mOpsThread2"),
]

DBA_MESSAGES = [
    msg("mDbaDay1", "ROOMdba0000000002", "u_bob", "2026-11-25T08:00:00.000Z",
        "Встреча в среду, как обычно"),
    msg("mDbaThread", "ROOMdba0000000002", "u_alice", "2026-11-25T09:00:00.000Z",
        "Где лежит pgbackrest.conf?", tcount=1),
    msg("rDba1", "ROOMdba0000000002", "u_bob", "2026-11-25T09:04:00.000Z",
        "На pg01:/etc/pgbackrest.conf", tmid="mDbaThread"),
]

MESSAGES = {channel["_id"]: [] for channel in CHANNELS}
MESSAGES["ROOMops0000000001"] = OPS_MESSAGES
MESSAGES["ROOMdba0000000002"] = DBA_MESSAGES
#: Counters the tests read from /__stats, so a run can prove it read a hidden
#: reply through the thread endpoint and not through history.
STATS = {"history": 0, "threads": 0, "channels": 0, "rate_limited": 0}


class Handler(BaseHTTPRequestHandler):
    page_size = 2
    channel_size = 1
    rate_limit = 0
    rate_limited = 0

    def log_message(self, *args):
        pass

    # ---- helpers -------------------------------------------------------
    def _authorized(self):
        if (self.headers.get("X-Auth-Token") == TOKEN
                and self.headers.get("X-User-Id") == USER_ID):
            return True
        self._json({"success": False, "error": "Unauthorized", "status": "error"}, 401)
        return False

    def _json(self, payload, code=200, extra_headers=None):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def _room(self, room_id):
        for channel in CHANNELS:
            if channel["_id"] == room_id:
                return channel
        return None

    def _listing(self, kind, offset, count):
        rows = []
        for channel in CHANNELS:
            if channel["type"] != kind:
                continue
            rows.append({
                "_id": channel["_id"],
                "name": channel["name"],
                "msgs": len(MESSAGES[channel["_id"]]),
                "ts": channel["ts"],
                "_updatedAt": MESSAGES[channel["_id"]][-1]["ts"] if MESSAGES[channel["_id"]] else channel["ts"],
                "usersCount": 2,
            })
        return rows[offset:offset + min(count, self.channel_size)]

    def _history(self, room_id, query):
        STATS["history"] += 1
        messages = MESSAGES.get(room_id) or []
        # A reply posted with "also send to channel" off is not part of the room
        # timeline; the thread endpoint is the only complete view of it.
        messages = [row for row in messages if row.get("tshow") is not False]
        oldest = query.get("oldest", "")
        latest = query.get("latest", "")
        if oldest:
            messages = [row for row in messages if row["ts"] >= oldest]
        if latest:
            messages = [row for row in messages if row["ts"] <= latest]
        messages = sorted(messages, key=lambda row: row["ts"], reverse=True)
        offset = int(query.get("offset", 0) or 0)
        count = min(int(query.get("count", 50) or 50), self.page_size)
        return messages[offset:offset + count]

    def _thread(self, root_id):
        STATS["threads"] += 1
        root = None
        for room_messages in MESSAGES.values():
            for row in room_messages:
                if row["_id"] == root_id:
                    root = row
                    break
            if root:
                break
        if root is None:
            return None
        replies = [row for row in MESSAGES.get(root["rid"], []) if row.get("tmid") == root_id]
        # The real endpoint returns the thread as a whole, parent included.
        return [root, *replies]

    # ---- routes --------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        query = {key: value[0] for key, value in parse_qs(parsed.query).items()}
        path = parsed.path

        if path == "/__stats":
            return self._json(dict(STATS))

        if not self._authorized():
            return

        if path == "/api/v1/me":
            return self._json({**USERS[USER_ID], "success": True, "status": "online"})

        if path == "/api/v1/channels.list":
            STATS["channels"] += 1
            rows = self._listing("channel", int(query.get("offset", 0) or 0),
                                 int(query.get("count", 50) or 50))
            return self._json({"channels": rows, "count": len(rows), "offset": int(query.get("offset", 0) or 0),
                               "total": 1, "success": True})

        if path == "/api/v1/groups.list":
            STATS["channels"] += 1
            rows = self._listing("private", int(query.get("offset", 0) or 0),
                                 int(query.get("count", 50) or 50))
            return self._json({"groups": rows, "count": len(rows), "offset": int(query.get("offset", 0) or 0),
                               "total": 1, "success": True})

        if path in ("/api/v1/channels.history", "/api/v1/groups.history"):
            if Handler.rate_limited < Handler.rate_limit:
                Handler.rate_limited += 1
                STATS["rate_limited"] = Handler.rate_limited
                return self._json({
                    "success": False,
                    "error": "Error, too many requests. Please slow down. You must wait 1 "
                             "seconds before trying this endpoint again. [error-too-many-requests]",
                }, 429, {"Retry-After": "1"})
            room_id = query.get("roomId", "")
            room = self._room(room_id)
            if room is None:
                return self._json({"success": False, "error": "invalid-channel"}, 400)
            kind = "private" if path.endswith("groups.history") else "channel"
            if room["type"] != kind:
                return self._json({"success": False, "error": "unauthorized"}, 403)
            rows = self._history(room_id, query)
            return self._json({"messages": rows, "success": True})

        if path == "/api/v1/chat.getThreadMessages":
            root_id = query.get("tmid", "")
            rows = self._thread(root_id)
            if rows is None:
                return self._json({"success": False, "error": "invalid-thread"}, 400)
            offset = int(query.get("offset", 0) or 0)
            count = min(int(query.get("count", 50) or 50), self.page_size)
            batch = rows[offset:offset + count]
            return self._json({"messages": batch, "count": len(batch), "offset": offset,
                               "total": len(rows), "success": True})

        if path == "/api/v1/chat.getMessage":
            msg_id = query.get("msgId", "")
            for room_messages in MESSAGES.values():
                for row in room_messages:
                    if row["_id"] == msg_id:
                        return self._json({"message": row, "success": True})
            return self._json({"success": False, "error": "invalid-message"}, 400)

        self._json({"success": False, "error": "not-found"}, 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--tls-cert", default="", help="serve HTTPS with this certificate")
    ap.add_argument("--tls-key", default="", help="private key for --tls-cert")
    ap.add_argument("--rate-limit", type=int, default=0,
                    help="answer this many history requests with 429 before serving them")
    args = ap.parse_args()
    Handler.rate_limit = args.rate_limit
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    if args.tls_cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(args.tls_cert, args.tls_key)
        srv.socket = context.wrap_socket(srv.socket, server_side=True)
    print(f"PORT={srv.server_address[1]}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
