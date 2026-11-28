#!/usr/bin/env python3
"""Minimal Jira Server / Data Center REST (API 2) mock for testing `kb.py fetch --kind jira`.

Serves the endpoints the Jira fetcher uses, in the 8.x/9.x shape:
  GET /rest/api/2/myself
  GET /rest/api/2/project
  GET /rest/api/2/search         (jql, startAt/maxResults, expand=renderedFields)
  GET /secure/attachment/{id}/{file}

Requires an Authorization header: either "Bearer test-token" or, when
--user/--password are given, HTTP Basic for those credentials. Answers 401
otherwise, which is what Jira does for an unknown token — it has no anonymous
`myself` answer to fall back on.

The JQL subset is deliberately small and refuses anything it does not implement,
so a test can never pass on a query the mock silently ignored:
  project in ("A", "B") / project = "A"
  updated >= "YYYY-MM-DD"
  status = "Open"
  labels in ("db") / labels = "db"
  summary ~ "text"
and an ORDER BY, which is ignored apart from being accepted.
Run: python tests/mock_jira.py [--port 0]   (prints PORT=<n> on stdout)
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d4944415478da63f8cfc0000003010100c9fe92ef"
    "0000000049454e44ae426082"
)

PROJECTS = [
    {"key": "DBA", "name": "Databases", "projectTypeKey": "software"},
    {"key": "OPS", "name": "Operations", "projectTypeKey": "service_desk"},
]

DESCRIPTION_101 = """<h3>What to do</h3>
<p>Rotate the Patroni passwords on both sites, then reload.</p>
<ul><li>drain the leader</li><li>rotate the secret</li><li>reload the followers</li></ul>
<div class="code panel"><pre>patronictl -c /etc/patroni.yml restart pg01</pre></div>
<table><tbody><tr><th>Site</th><th>Owner</th></tr>
<tr><td>a</td><td>Ivan</td></tr></tbody></table>
<p>Related: <a href="/browse/OPS-102">OPS-102</a> and <a href="/browse/DBA-201">DBA-201</a>.</p>
<p><img src="/secure/attachment/10001/topology.png" alt="Topology"/></p>"""

COMMENT_101 = "<p>Rotated on <strong>pg01</strong>; followers follow.</p>"

DESCRIPTION_102 = """<p>The pool hit <code>max_client_conn</code> during the failover drill.</p>"""

DESCRIPTION_201 = """<h3>Weekly check</h3><p>Run <code>pgbackrest verify</code> and record it here.</p>"""

ISSUES = [
    {
        "id": "10001", "key": "OPS-101", "project": "OPS",
        "summary": "Rotate Patroni passwords",
        "issuetype": "Task", "status": "In Progress", "priority": "High",
        "assignee": "Ivan Petrov", "reporter": "Petr Sidorov",
        "labels": ["db", "ops"], "updated": "2026-09-14T10:00:00.000+0300",
        "description": DESCRIPTION_101,
        "comments": [{"author": "Ivan Petrov", "created": "2026-09-15T08:30:00.000+0300",
                      "body": COMMENT_101}],
        "attachments": [{"id": "10001", "filename": "topology.png"}],
    },
    {
        "id": "10002", "key": "OPS-102", "project": "OPS",
        "summary": "PgBouncer pool exhausted",
        "issuetype": "Bug", "status": "Done", "priority": "Highest",
        "assignee": "", "reporter": "Petr Sidorov",
        "labels": [], "updated": "2025-04-02T12:30:00.000+0300",
        "description": DESCRIPTION_102, "comments": [], "attachments": [],
    },
    {
        "id": "10003", "key": "OPS-103", "project": "OPS",
        "summary": "Archive old runbooks",
        "issuetype": "Task", "status": "Closed", "priority": "Low",
        "assignee": "", "reporter": "", "labels": [], "updated": "2026-01-01T00:00:00.000+0300",
        "description": "", "comments": [], "attachments": [],
    },
    {
        "id": "10004", "key": "DBA-201", "project": "DBA",
        "summary": "Backup verification",
        "issuetype": "Task", "status": "Open", "priority": "Medium",
        "assignee": "Anna Kim", "reporter": "Anna Kim",
        "labels": ["sql"], "updated": "2026-10-20T09:00:00.000+0300",
        "description": DESCRIPTION_201, "comments": [], "attachments": [],
    },
]

ISSUE_BY_KEY = {issue["key"]: issue for issue in ISSUES}

#: Counters the tests read from /__stats, so a run can prove it did not fetch an
#: attachment the base already had.
STATS = {"attachments": 0}


def _jira_date(stamp: str) -> str:
    return str(stamp or "")[:10]


def _bound(value: str) -> str:
    """A JQL date bound as YYYY-MM-DD: a literal date or a `-7d` / `-1w` offset.

    Jira's period parser takes at most four digits per component and refuses the
    rest ("Date value '-36500d' for field 'created' is invalid"), which is how the
    first "everything" default broke on a real server. The mock keeps that limit
    so the same mistake fails here instead of only in production.
    """
    text = value.strip().strip('"\'')
    m = re.fullmatch(r"-(\d+)([dwm])", text)
    if m:
        if len(m.group(1)) > 4:
            raise ValueError(f"period out of range: {text}")
        days = int(m.group(1)) * {"d": 1, "w": 7, "m": 30}[m.group(2)]
        return (dt.date.today() - dt.timedelta(days=days)).isoformat()
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:[T ].*)?", text)
    return m.group(1) if m else text


def _match(issue: dict, jql: str):
    """Return None when the query is supported and matches, else a reason string."""
    body = re.split(r"\border\s+by\b", jql, maxsplit=1, flags=re.I)[0].strip()
    if not body:
        return None

    def one(clause: str):
        clause = clause.strip()
        # The engine wraps a user-supplied query in parentheses, so drop one
        # level of grouping before matching a single clause.
        while clause.startswith("(") and clause.endswith(")"):
            clause = clause[1:-1].strip()
        if not clause:
            return True
        m = re.fullmatch(r'project\s+(?:in\s*\(([^)]*)\)|=\s*"([^"]*)")', clause, re.I)
        if m:
            keys = [k.strip().strip('"\'') for k in (m.group(1) or m.group(2)).split(",")]
            return issue["project"] in keys
        m = re.fullmatch(r'(created|updated)\s*(>=|<=|>|<)\s*"?([^"\s]*)"?', clause, re.I)
        if m:
            field, op, bound = m.group(1).lower(), m.group(2), _bound(m.group(3))
            mine = _jira_date(issue.get(field) or issue["updated"])
            return {"<": mine < bound, "<=": mine <= bound,
                    ">": mine > bound, ">=": mine >= bound}[op]
        m = re.fullmatch(r'status\s*=\s*"([^"]*)"', clause, re.I)
        if m:
            return issue["status"].lower() == m.group(1).lower()
        m = re.fullmatch(r'labels\s+(?:in\s*\(([^)]*)\)|=\s*"([^"]*)")', clause, re.I)
        if m:
            wanted = {k.strip().strip('"') for k in (m.group(1) or m.group(2)).split(",")}
            return bool(wanted & {str(l) for l in issue["labels"]})
        m = re.fullmatch(r'summary\s*~\s*"([^"]*)"', clause, re.I)
        if m:
            return m.group(1).lower() in issue["summary"].lower()
        raise ValueError(clause)

    # A conjunction at the top level is enough for the queries the tests use;
    # the engine itself only ever joins independent clauses with AND.
    parts = [p for p in re.split(r"\s+and\s+", body, flags=re.I) if p.strip()]
    try:
        matches = all(one(p) for p in parts)
    except ValueError as exc:
        return f"unsupported jql in mock: {exc}"
    return None if matches else "no match"


class Handler(BaseHTTPRequestHandler):
    token = "test-token"
    basic_user = ""
    basic_password = ""
    page_size = 2          # force the client to paginate
    delay = 0.0            # seconds per search response, for cancellation tests
    truncate_attachment = False

    def log_message(self, *args):
        pass

    # ---- helpers -------------------------------------------------------
    def _authorized(self):
        header = self.headers.get("Authorization") or ""
        if header == f"Bearer {self.token}":
            return True
        if self.basic_user and header.startswith("Basic "):
            try:
                raw = base64.b64decode(header[6:]).decode("utf-8")
            except Exception:
                raw = ""
            if raw == f"{self.basic_user}:{self.basic_password}":
                return True
        self._json({"errorMessages": ["You are not authenticated."]}, 401)
        return False

    def _json(self, payload, code=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _binary(self, blob):
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(blob)))
        if self.truncate_attachment:
            # A proxy or an antivirus that cuts a download short: the promised
            # length is bigger than what arrives, which is IncompleteRead for the
            # client. The import must survive it.
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(blob[: len(blob) // 2])
            self.wfile.flush()
            self.close_connection = True
            return
        self.end_headers()
        self.wfile.write(blob)

    def _issue_payload(self, issue):
        fields = {
            "summary": issue["summary"],
            "status": {"name": issue["status"]},
            "issuetype": {"name": issue["issuetype"]},
            "priority": {"name": issue["priority"]},
            "labels": issue["labels"],
            "created": issue["updated"],
            "updated": issue["updated"],
            "project": {"key": issue["project"],
                        "name": next(p["name"] for p in PROJECTS if p["key"] == issue["project"])},
            "description": issue["description"] or None,
            "comment": {"comments": [
                {"author": {"displayName": c["author"]}, "created": c["created"],
                 "body": c["body"]} for c in issue["comments"]],
                "maxResults": len(issue["comments"]), "total": len(issue["comments"])},
            "attachment": [{"id": a["id"], "filename": a["filename"], "size": len(PNG),
                            "content": f"{{BASE}}/secure/attachment/{a['id']}/{a['filename']}"}
                           for a in issue["attachments"]],
        }
        if issue["assignee"]:
            fields["assignee"] = {"displayName": issue["assignee"]}
        if issue["reporter"]:
            fields["reporter"] = {"displayName": issue["reporter"]}
        rendered = {
            "description": issue["description"],
            "comment": {"comments": [{"body": c["body"]} for c in issue["comments"]]},
        }
        return {"id": issue["id"], "key": issue["key"], "fields": fields,
                "renderedFields": rendered}

    # ---- routes --------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        path = parsed.path

        if path == "/__stats":
            return self._json(dict(STATS))

        if not self._authorized():
            return

        if self.delay and path.startswith("/rest/api/2/search"):
            time.sleep(self.delay)

        if path == "/rest/api/2/myself":
            return self._json({
                "name": self.basic_user or "api-token-user",
                "displayName": self.basic_user or "API token user",
                "active": True,
            })

        if path == "/rest/api/2/project":
            return self._json(PROJECTS)

        if path == "/rest/api/2/search":
            jql = query.get("jql", "")
            start = int(query.get("startAt", 0))
            # Jira honours maxResults up to its own cap; the mock caps lower so the
            # client has to page and the paging code is exercised.
            size = min(int(query.get("maxResults", 50)), self.page_size)
            matched, refused = [], None
            for issue in ISSUES:
                reason = _match(issue, jql)
                if reason and reason != "no match":
                    refused = reason
                    break
                if reason is None:
                    matched.append(issue)
            if refused:
                return self._json({"errorMessages": [refused]}, 400)
            matched.sort(key=lambda i: i["updated"])
            batch = matched[start:start + size] if size else []
            base = f"http://{self.headers.get('Host', '127.0.0.1')}"
            payload = [self._issue_payload(issue) for issue in batch]
            for row in payload:
                for att in row["fields"]["attachment"]:
                    att["content"] = att["content"].replace("{BASE}", base)
            return self._json({
                "expand": "renderedFields",
                "startAt": start, "maxResults": size, "total": len(matched),
                "issues": payload,
            })

        if path.startswith("/secure/attachment/"):
            STATS["attachments"] += 1
            return self._binary(PNG)

        self._json({"errorMessages": ["not found: " + path]}, 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--token", default="test-token")
    ap.add_argument("--user", default="", help="accept HTTP Basic for this user")
    ap.add_argument("--password", default="")
    ap.add_argument("--delay", type=float, default=0.0, help="seconds added to each search response")
    ap.add_argument("--truncate-attachment", action="store_true",
                    help="promise more bytes than are sent, like a proxy that cuts a download")
    args = ap.parse_args()
    Handler.token = args.token
    Handler.basic_user = args.user
    Handler.basic_password = args.password
    Handler.delay = args.delay
    Handler.truncate_attachment = args.truncate_attachment
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"PORT={srv.server_address[1]}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    sys.exit(main())
