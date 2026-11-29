#!/usr/bin/env python3
"""A smart-HTTP git server with Basic auth, for the engine tests.

Serves repositories from one project root through `git http-backend`, and
accepts either a login/password pair or a token as `x-access-token:<token>` —
exactly the two headers the plugin builds. `PORT=0` asks the OS for a free port;
the chosen one is printed as `PORT=<n>` on the first line.

    python mock_git_http.py --root DIR --port 0 [--user U --password P --token T]
"""
from __future__ import annotations

import argparse
import base64
import http.server
import os
import subprocess
import sys


def build_handler(root: str, users: dict, token: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _authorized(self):
            header = self.headers.get("Authorization", "")
            if not header.startswith("Basic "):
                return False, ""
            try:
                raw = base64.b64decode(header[6:]).decode("utf-8")
            except Exception:
                return False, ""
            user, _, password = raw.partition(":")
            if token and user == "x-access-token" and password == token:
                return True, user
            return users.get(user) == password, user

        def _serve(self):
            ok, user = self._authorized()
            if not ok:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="git"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            path, _, query = self.path.partition("?")
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            env = os.environ.copy()
            env.update({
                "GIT_PROJECT_ROOT": root,
                "GIT_HTTP_EXPORT_ALL": "1",
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "REQUEST_METHOD": self.command,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(length),
                "REMOTE_USER": user,
                "REMOTE_ADDR": self.client_address[0],
                "SERVER_PROTOCOL": "HTTP/1.1",
                "GATEWAY_INTERFACE": "CGI/1.1",
            })
            proc = subprocess.run(["git", "http-backend"], input=body, env=env,
                                  capture_output=True)
            head, _, payload = proc.stdout.partition(b"\r\n\r\n")
            status = 200
            headers = []
            for line in head.decode("utf-8", "replace").split("\r\n"):
                if not line:
                    continue
                key, _, value = line.partition(":")
                if key.lower() == "status":
                    status = int(value.strip().split()[0])
                else:
                    headers.append((key.strip(), value.strip()))
            self.send_response(status)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        do_GET = _serve
        do_POST = _serve

    return Handler


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help="directory holding <name>.git")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--user", default="alice")
    parser.add_argument("--password", default="s3cret")
    parser.add_argument("--token", default="tok-123")
    args = parser.parse_args()
    handler = build_handler(args.root, {args.user: args.password}, args.token)
    server = Server(("127.0.0.1", args.port), handler)
    print(f"PORT={server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
