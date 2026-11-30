#!/usr/bin/env python3
"""End-to-end checks for kb.py against a synthetic Confluence export.

Run:  python tests/run_tests.py
Each case rebuilds a temporary KB from scratch, so it never touches a real one.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
KB_PY = ROOT / "kb.py"
PY = sys.executable
sys.path.insert(0, str(HERE))
import make_fixture  # noqa: E402
sys.path.insert(0, str(ROOT))
import kb as engine  # noqa: E402

WORK = HERE / "_work"
failures = []
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        failures.append(name)


def run(*args, kb=WORK / "kb", env=None):
    cmd = [PY, str(KB_PY), "--kb", str(kb), *args]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, **env} if env else None)


def make_self_signed(path: Path):
    """A self-signed certificate for 127.0.0.1, or None when openssl is unavailable.

    A test certificate is generated at run time instead of being committed: a
    private key in the repository is exactly what the secret scan is for.
    """
    openssl = shutil.which("openssl")
    if not openssl:
        # Git for Windows ships openssl outside PATH; CI's Linux images have it in PATH.
        for candidate in (r"C:\Program Files\Git\usr\bin\openssl.exe",
                          "/usr/bin/openssl", "/usr/local/bin/openssl"):
            if Path(candidate).exists():
                openssl = candidate
                break
    if not openssl:
        return None
    cert = path / "tls-cert.pem"
    key = path / "tls-key.pem"
    result = subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(key), "-out", str(cert), "-days", "1",
         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
        capture_output=True, text=True,
    )
    return (cert, key) if result.returncode == 0 and cert.exists() and key.exists() else None


def manifest(kb=WORK / "kb"):
    rows = {}
    path = kb / "MANIFEST.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            rows[row["id"]] = row
    return rows


def article(kb, pid):
    for md in (kb).rglob(f"*--{pid}.md"):
        return md
    return None


def reset():
    if WORK.exists():
        # Git marks its object files read-only, and an interrupted run can leave a
        # shallow mirror behind; a plain rmtree then fails on Windows.
        def force(func, path, _exc):
            try:
                # Keep the existing mode: a directory needs its execute bit.
                os.chmod(path, os.stat(path).st_mode | stat.S_IWUSR | stat.S_IREAD)
                func(path)
            except OSError:
                pass

        shutil.rmtree(WORK, onerror=force)
    if WORK.exists():
        # A directory the current user cannot delete (a sandbox ACL, another
        # process holding a file) would otherwise surface as a confusing
        # FileExistsError from mkdir.
        raise SystemExit(f"cannot clear {WORK}: remove it by hand and run again")
    WORK.mkdir(parents=True)


def main():
    reset()
    v1 = WORK / "v1.zip"
    v2 = WORK / "v2.zip"
    make_fixture.build(v1)
    kb = WORK / "kb"

    print("case 1: first import")
    r = run("import", "--zip", str(v1), "--base-url", "https://confluence.example.local")
    check("exit 0", r.returncode == 0, r.stderr[-400:])
    check("3 pages added", "added      3" in r.stdout, r.stdout)
    m = manifest()
    check("manifest has 3 rows", len(m) == 3, str(len(m)))
    check("page id parsed from meta", "101" in m)
    fm_text = article(kb, "101").read_text(encoding="utf-8")
    check("frontmatter has source_updated", "source_updated: 2025-03-14" in fm_text)
    check("code fence with language", "```yaml" in fm_text)
    check("callout rendered", "> [!NOTE] Важно" in fm_text)
    check("task list rendered", "- [x] Проверить DNS" in fm_text)
    check("internal link resolved", "--102.md)" in fm_text)
    check("image points at attachments", "](../attachments/101/topology.png)" in fm_text)
    check("noise removed", "Powered by Atlassian" not in fm_text and "Комментарий" not in fm_text)
    complex_md = article(kb, "103").read_text(encoding="utf-8")
    check("complex table kept as html", complex_md.count("<table>") == 1, complex_md)
    check("ol items split", "2. Проверить nftables" in complex_md, complex_md)
    check("unique index file", (kb / "INDEX.md").exists())
    check("attachment with ':' is written under a safe name",
          (kb / "attachments" / "101" / "image2026-2-3 21_0_24.png").exists(),
          str([p.name for p in (kb / "attachments" / "101").iterdir()]) if (kb / "attachments" / "101").exists() else "no attachments dir")
    check("article links the same safe name",
          "](../attachments/101/image2026-2-3 21_0_24.png)" in fm_text, fm_text[:600])

    print("case 2: annotations survive a no-op reimport")
    p101 = article(kb, "101")
    text = p101.read_text(encoding="utf-8")
    text = text.replace("status: current", "status: legacy\ntags: [\"patroni\", \"dc\"]\nnotes: \"ручная пометка в шапке\"")
    text = text.replace("## Параметры etcd", "## Параметры etcd\n\nРучная пометка: проверить 2026-11.")
    p101.write_text(text, encoding="utf-8")
    r = run("import", "--zip", str(v1), "--base-url", "https://confluence.example.local")
    check("all unchanged", "unchanged  3" in r.stdout, r.stdout)
    after = article(kb, "101").read_text(encoding="utf-8")
    check("manual body edit kept", "Ручная пометка" in after)
    check("manual status kept", "status: legacy" in after)
    check("manual tags kept", "patroni" in after)

    print("case 3: reimport with a changed and a dropped page")
    make_fixture.build(
        v2, drop=(103,), date101="2026-09-01",
        extra101="<p>Обновление 2026: переход на Patroni 4.0, synchronous_mode = quorum.</p>",
    )
    r = run("import", "--zip", str(v2), "--base-url", "https://confluence.example.local")
    check("exit 0", r.returncode == 0, r.stderr[-400:])
    check("one changed", "changed    1" in r.stdout, r.stdout)
    check("one unchanged", "unchanged  1" in r.stdout, r.stdout)
    check("one deprecated", "deprecated 1" in r.stdout, r.stdout)
    changed = article(kb, "101").read_text(encoding="utf-8")
    check("new text present", "Patroni 4.0" in changed)
    check("new source date", "source_updated: 2026-09-01" in changed)
    check("body edit dropped on change (documented)", "Ручная пометка" not in changed)
    check("frontmatter notes survived the update", "ручная пометка в шапке" in changed)
    check("manual status survived the update", "status: legacy" in changed)
    gone = article(kb, "103").read_text(encoding="utf-8")
    check("dropped page tombstoned", "status: deprecated" in gone and "deprecated_on:" in gone)
    check("dropped page file still exists", article(kb, "103") is not None)
    check("manifest marks it deprecated", manifest()["103"]["status"] == "deprecated")

    print("case 4: search")
    r = run("search", "etcd")
    check("search finds etcd page", "Настройка Patroni" in r.stdout, r.stdout)
    check("snippet has no markdown pipes", "|" not in r.stdout, r.stdout)
    r = run("search", "pgbouncer")
    check("search finds pgbouncer", "PgBouncer" in r.stdout, r.stdout)
    r = run("search", "synchronous_mode")
    check("underscore term searchable", "Patroni" in r.stdout, r.stdout)
    r = run("search", "несуществующееслово")
    check("no-match message", "no matches" in r.stdout, r.stdout)

    print("case 5: audit and stats")
    r = run("audit", "--json")
    data = json.loads(r.stdout)
    check("audit flags deprecated page", any(i["status"] == "deprecated" for i in data), r.stdout[:300])
    ids = {i["id"] for i in data}
    check("audit flags stale 2024 page", "102" in ids, str(ids))
    r = run("stats")
    check("stats counts 3 articles", "articles: 3" in r.stdout, r.stdout)

    print("case 6: index rebuild is idempotent and db is queryable")
    r = run("index")
    check("index exit 0", r.returncode == 0, r.stderr[-300:])
    con = sqlite3.connect(str(kb / "kb.sqlite"))
    n = con.execute("SELECT count(*) FROM meta").fetchone()[0]
    con.close()
    check("meta table filled", n == 3, str(n))
    r = run("get", "PgBouncer")
    check("get by title", "pool_mode" in r.stdout, r.stdout[:200])

    print("case 7: legacy export without metadata")
    legacy = WORK / "legacy.zip"
    make_fixture.build_legacy(legacy)
    kb2 = WORK / "kb-legacy"
    r = run("import", "--zip", str(legacy), kb=kb2)
    check("legacy exit 0", r.returncode == 0, r.stderr[-400:])
    check("page id from filename", '"id": "777"' in (kb2 / "MANIFEST.jsonl").read_text(encoding="utf-8"))
    art = next(kb2.rglob("*--777.md"), None)
    check("legacy article written", art is not None)
    if art:
        txt = art.read_text(encoding="utf-8")
        check("legacy title from h1", "title: Старая страница" in txt, txt[:300])
        check("legacy list split", "- Первый пункт" in txt and "- Второй пункт" in txt, txt)
        check("legacy pre without lang", "```\necho hello" in txt, txt)
        check("legacy link unresolved but marked", "confluence:pageId=101" in txt, txt)

    print("case 8: windows-1251 export")
    cp = WORK / "cp1251.zip"
    make_fixture.build_cp1251(cp)
    kb3 = WORK / "kb-cp1251"
    r = run("import", "--zip", str(cp), kb=kb3)
    check("cp1251 exit 0", r.returncode == 0, r.stderr[-400:])
    art = next(kb3.rglob("*--888.md"), None)
    check("cp1251 article written", art is not None)
    if art:
        txt = art.read_text(encoding="utf-8")
        check("cp1251 title decoded", "Резервное копирование PostgreSQL" in txt, txt[:300])
        check("no replacement chars", "\ufffd" not in txt, txt[:300])

    print("case 9: REST API fetch against a Confluence 8.x mock")
    mock = subprocess.Popen(
        [PY, str(HERE / "mock_confluence.py"), "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )
    try:
        first = mock.stdout.readline().strip()
        port = first.split("=", 1)[1]
        url = f"http://127.0.0.1:{port}"

        kb4 = WORK / "kb-api"
        r = run("fetch", "--url", url, "--token", "test-token", "--space-type", "all", kb=kb4)
        check("fetch exit 0", r.returncode == 0, r.stderr[-500:])
        check("3 non-empty pages imported", "added      3" in r.stdout, r.stdout + r.stderr[-300:])
        m4 = manifest(kb4)
        check("spaces split from index.html", len({row["space"] for row in m4.values()}) == 2,
              str({row["space"] for row in m4.values()}))
        art = article(kb4, "1001")
        check("api article written", art is not None)
        if art:
            txt = art.read_text(encoding="utf-8")
            check("version.when became source_updated", "source_updated: 2026-09-14" in txt, txt[:300])
            check("canonical url used", "viewpage.action?pageId=1001" in txt, txt[:300])
            check("code fence language from brush", "```bash" in txt, txt)
            check("note macro rendered", "> [!NOTE] Важно" in txt, txt)
            check("attachment rewritten without query", "(../attachments/1001/topology.png)" in txt, txt)
            check("cross-page link resolved", "(pgbouncer--1002.md)" in txt, txt)
        check("attachment downloaded", (kb4 / "attachments" / "1001" / "topology.png").exists())
        check("an attachment title with ':' stays extractable",
              (kb4 / "attachments" / "1001" / "image2026-2-3 21_0_24.png").exists(),
              str([p.name for p in (kb4 / "attachments" / "1001").iterdir()]))

        r = run("fetch", "--url", url, "--token", "test-token", "--list-spaces", kb=kb4)
        check("list-spaces lists both", "DBA" in r.stdout and "OPS" in r.stdout, r.stdout[:300])

        r = run("fetch", "--url", url, "--token", "wrong", kb=WORK / "kb-api-bad")
        check("bad token rejected", r.returncode == 2 and "401" in r.stderr, r.stderr[:300])

        r = run("fetch", "--url", url, "--token", "test-token", "--spaces", "OPS", kb=WORK / "kb-api-one")
        check("--spaces filter works", "added      1" in r.stdout, r.stdout + r.stderr[-200:])
    finally:
        mock.terminate()
        try:
            mock.wait(timeout=5)
        except subprocess.TimeoutExpired:
            mock.kill()

    print("case 10: --progress contract (archive source)")
    kb5 = WORK / "kb-progress"
    r = run("import", "--zip", str(v1), "--progress", kb=kb5)
    check("progress exit 0", r.returncode == 0, r.stderr[-300:])
    lines = [ln for ln in r.stderr.splitlines() if ln.startswith("PROGRESS ")]
    check("start line plus one line per page", len(lines) == 4, str(lines))
    parsed = []
    for ln in lines:
        m = re.fullmatch(r"PROGRESS (\d+)/(\d+)(?: (.*))?", ln)
        parsed.append((int(m.group(1)), int(m.group(2)), (m.group(3) or "")) if m else (None, None, ln))
    check("every line matches `PROGRESS <done>/<total> [space]`",
          all(d is not None for d, _, _ in parsed), str(parsed))
    check("total is the page-file count", {t for _, t, _ in parsed} == {3}, str(parsed))
    check("counter runs 0..total without gaps", [d for d, _, _ in parsed] == [0, 1, 2, 3], str(parsed))
    check("space names reach the reader", {s for _, _, s in parsed} - {""} == {"DBA", "Infra"}, str(parsed))
    check("summary counts pages, not space folders", "added      3" in r.stdout, r.stdout)

    print("case 11: file source — space discovery and --spaces narrowing")
    two = WORK / "two-spaces.zip"
    make_fixture.build_two_spaces(two)
    r = run("inspect", "--zip", str(two), "--json")
    data = json.loads(r.stdout)
    check("inspect exit 0 and ok", r.returncode == 0 and data.get("ok") is True, r.stdout[:300])
    check("inspect counts pages", data.get("pages") == 2, str(data.get("pages")))
    check("inspect reads spaces from index.html",
          {(s["key"], s["name"], s["pages"]) for s in data.get("spaces", [])}
          == {("DBA", "Databases", 1), ("OPS", "Operations", 1)}, str(data.get("spaces")))
    kb6 = WORK / "kb-two"
    r = run("import", "--zip", str(two), kb=kb6)
    check("both spaces imported", "added      2" in r.stdout, r.stdout)
    r = run("import", "--zip", str(two), "--spaces", "DBA", kb=kb6)
    check("narrowed import exit 0", r.returncode == 0, r.stderr[-300:])
    check("narrowing is reported", "filtered   1" in r.stdout, r.stdout)
    check("unselected space is not tombstoned", manifest(kb6)["201"]["status"] == "current",
          str(manifest(kb6)["201"]))
    check("unselected article still current", "status: deprecated" not in article(kb6, "201").read_text(encoding="utf-8"))
    r = run("import", "--zip", str(two), "--spaces", "NOPE", kb=kb6)
    check("unknown space rejected", r.returncode == 3 and "none of the requested spaces" in r.stderr, r.stderr)

    print("case 11b: a page that is in the source leaves its tombstone")
    sys.path.insert(0, str(ROOT))
    import kb as kb_mod_revive  # noqa: E402
    kb_rev = WORK / "kb-revive"
    r = run("import", "--zip", str(two), kb=kb_rev)
    check("revive fixture imported", "added      2" in r.stdout, r.stdout)
    # The 1.0.0 incremental bug kept the article and marked it gone; the page is
    # still in the source, so the next pass must return it to current.
    page = article(kb_rev, "101")
    fm, body = kb_mod_revive.fm_parse(page.read_text(encoding="utf-8"))
    fm["status"] = "deprecated"
    fm["deprecated_on"] = "2026-01-01"
    fm["notes"] = "Source page no longer present in the export."
    page.write_text(kb_mod_revive.fm_dump(fm) + "\n\n" + body, encoding="utf-8")
    rows = manifest(kb_rev)
    rows["101"]["status"] = "deprecated"
    (kb_rev / "MANIFEST.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows.values()), encoding="utf-8")

    r = run("import", "--zip", str(two), kb=kb_rev)
    check("the run counts the revived page", "revived    1" in r.stdout, r.stdout)
    check("the article is current again", manifest(kb_rev)["101"]["status"] == "current",
          str(manifest(kb_rev)["101"]["status"]))
    fm_after = article(kb_rev, "101").read_text(encoding="utf-8")
    check("the tombstone date is gone", "deprecated_on" not in fm_after, fm_after[:300])
    check("the importer's note is gone", "no longer present" not in fm_after, fm_after[:300])

    print("case 12: inspect rejects what the file source must not accept")
    r = run("inspect", "--zip", str(WORK / "absent.zip"), "--json")
    check("missing file -> code file-missing",
          r.returncode == 2 and json.loads(r.stdout)["code"] == "file-missing", r.stdout)
    not_zip = WORK / "not-a-zip.zip"
    not_zip.write_text("hello", encoding="utf-8")
    r = run("inspect", "--zip", str(not_zip), "--json")
    check("plain file -> code file-not-zip",
          r.returncode == 2 and json.loads(r.stdout)["code"] == "file-not-zip", r.stdout)
    empty = WORK / "empty.zip"
    empty.write_bytes(b"")
    r = run("inspect", "--zip", str(empty), "--json")
    check("empty file -> code file-empty",
          r.returncode == 2 and json.loads(r.stdout)["code"] == "file-empty", r.stdout)
    no_html = WORK / "no-html.zip"
    with __import__("zipfile").ZipFile(no_html, "w") as zf:
        zf.writestr("readme.txt", "nothing here")
    r = run("inspect", "--zip", str(no_html), "--json")
    check("archive without pages -> code file-no-pages",
          r.returncode == 2 and json.loads(r.stdout)["code"] == "file-no-pages", r.stdout)

    print("case 13: --progress contract (REST source)")
    mock = subprocess.Popen(
        [PY, str(HERE / "mock_confluence.py"), "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )
    try:
        port = mock.stdout.readline().strip().split("=", 1)[1]
        url = f"http://127.0.0.1:{port}"
        r = run("fetch", "--url", url, "--token", "test-token", "--progress",
                "--space-type", "all", kb=WORK / "kb-api-progress")
        check("fetch progress exit 0", r.returncode == 0, r.stderr[-400:])
        lines = [ln for ln in r.stderr.splitlines() if ln.startswith("PROGRESS ")]
        check("fetch progress covers every listed page", len(lines) == 5, str(lines))
        last = lines[-1].split(" ")
        check("fetch progress ends at total", last[1].split("/")[0] == last[1].split("/")[1], last[1])
        totals = {int(ln.split(" ")[1].split("/")[1]) for ln in lines}
        check("full fetch knows its page total from the CQL count", totals == {4}, str(totals))
        check("fetch progress names both spaces",
              {"DBA", "OPS"} <= {ln.rsplit(" ", 1)[-1] for ln in lines}, str(lines))

        print("case 14: incremental fetch via CQL search")
        r = run("fetch", "--url", url, "--token", "test-token", "--spaces", "DBA",
                "--since", "2025-01-01", kb=WORK / "kb-api-since")
        check("since fetch exit 0", r.returncode == 0, r.stderr[-400:])
        check("only newer pages imported", "added      2" in r.stdout, r.stdout + r.stderr[-200:])

        # Regression: an incremental pass sees part of the source, so a page it
        # did not ask for is not gone and must never be tombstoned.
        partial = WORK / "kb-api-progress"
        r = run("fetch", "--url", url, "--token", "test-token", "--since", "2026-01-01", kb=partial)
        check("incremental fetch exits 0", r.returncode == 0, r.stderr[-400:])
        check("incremental fetch tombstones nothing", "deprecated 0" in r.stdout, r.stdout)
        check("a page outside the window stays current",
              manifest(partial)["1002"]["status"] == "current", str(manifest(partial)["1002"]["status"]))
        check("the partial view says so", "tombstones: skipped" in r.stderr, r.stderr[-300:])
        r = run("fetch", "--url", url, "--token", "test-token", "--since", "2030-01-01", kb=partial)
        check("an empty incremental window is a success",
              r.returncode == 0 and "nothing changed" in r.stderr and "deprecated 0" in r.stdout,
              r.stdout + r.stderr[-300:])
    finally:
        mock.terminate()
        try:
            mock.wait(timeout=5)
        except subprocess.TimeoutExpired:
            mock.kill()

    print("case 14b: Jira source — projects, JQL, issues and attachments")
    jira = subprocess.Popen(
        [PY, str(HERE / "mock_jira.py"), "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )
    try:
        jport = jira.stdout.readline().strip().split("=", 1)[1]
        jurl = f"http://127.0.0.1:{jport}"
        kb_jira = WORK / "kb-jira"
        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--progress", kb=kb_jira)
        check("jira fetch exit 0", r.returncode == 0, r.stderr[-400:])
        check("every issue becomes an article", "added      4" in r.stdout, r.stdout + r.stderr[-200:])
        # A long run says what stage it is in: a progress bar that reached its
        # total while articles are still being written reads as a hung import.
        for stage in ("PHASE listing", "PHASE writing", "PHASE indexing"):
            check(f"the run announces {stage.split()[1]}", stage in r.stderr, r.stderr[-500:])
        check("the listing spool is gone after the run",
              not list((kb_jira / "raw").glob("*.jsonl")), str(list((kb_jira / "raw").glob("*"))))
        lines = [ln for ln in r.stderr.splitlines() if ln.startswith("PROGRESS ")]
        check("jira progress knows the issue total", bool(lines) and lines[-1].split(" ")[1] == "4/4",
              str(lines))
        check("jira progress names the project", {"OPS", "DBA"} <= {ln.rsplit(" ", 1)[-1] for ln in lines},
              str(lines))
        check("the query is printed for the reader", "ORDER BY updated ASC" in r.stderr, r.stderr[-300:])
        # A relative period is not a safe "everything": Jira refuses five digits
        # ("Date value '-36500d' ... is invalid"), so the default is a real date.
        check("an unscoped query uses a literal date, not a period",
              'created >= "1970-01-01"' in r.stderr and "36500" not in r.stderr, r.stderr[-400:])

        row = manifest(kb_jira)["OPS-101"]
        check("the issue key is the article id", row["id"] == "OPS-101", str(row))
        check("the project becomes the space", row["space"] == "Operations", str(row["space"]))
        check("the source link opens the issue", row["source_url"] == f"{jurl}/browse/OPS-101",
              row["source_url"])
        check("the issue date becomes source_updated", row["source_updated"] == "2026-09-14",
              str(row["source_updated"]))
        page = article(kb_jira, "OPS-101")
        text = page.read_text(encoding="utf-8") if page else ""
        check("the header carries key, type, status and assignee",
              all(bit in text for bit in ("**OPS-101**", "Task", "In Progress", "Ivan Petrov")),
              text[:600])
        check("the description becomes markdown",
              "## Description" in text and "drain the leader" in text, text[:800])
        check("a rendered table stays a table", "| Site | Owner |" in text, text[-900:])
        check("comments become their own section",
              "## Comments" in text and "followers follow" in text, text[-700:])
        check("an issue link becomes a local link",
              "ops-102-pgbouncer-pool-exhausted--OPS-102.md" in text and "jira:/browse" not in text,
              text[-900:])
        check("an attachment is saved inside the base",
              (kb_jira / "attachments" / "OPS-101" / "topology.png").exists(), "attachment missing")
        check("the image points at the saved copy",
              "![Topology](../attachments/OPS-101/topology.png)" in text, text[-900:])
        check("the article is searchable",
              "ops-101-rotate-patroni-passwords" in (kb_jira / "INDEX.md").read_text(encoding="utf-8"),
              (kb_jira / "INDEX.md").read_text(encoding="utf-8")[:400])

        # A rerun over a base that already holds the attachment must not pull it
        # again: the same file over a slow link was hours of a cancelled import.
        def attachment_hits():
            with urllib.request.urlopen(f"{jurl}/__stats") as answer:
                return json.loads(answer.read().decode("utf-8"))["attachments"]

        first_hits = attachment_hits()
        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token", kb=kb_jira)
        check("a second jira run exits 0", r.returncode == 0, r.stderr[-300:])
        check("a second jira run changes nothing", "unchanged  4" in r.stdout, r.stdout)
        check("a rerun does not download an attachment it already holds",
              attachment_hits() == first_hits, f"{first_hits} -> {attachment_hits()}")

        # A manifest can be missing after a killed run: the articles are there, so
        # the rows are rebuilt from their frontmatter and the diff keeps working.
        (kb_jira / "MANIFEST.jsonl").unlink()
        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token", kb=kb_jira)
        check("a run without a manifest still reconciles", "unchanged  4" in r.stdout,
              r.stdout + r.stderr[-200:])
        check("the recovered manifest is written back", (kb_jira / "MANIFEST.jsonl").exists())
        check("recovery is reported", "recovered" in r.stderr, r.stderr[-300:])

        print("case 14c: Jira — project list, a user JQL, an incremental pass, a bad token")
        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token", "--list-spaces")
        check("the project list is key and name",
              "OPS\tOperations" in r.stdout and "DBA\tDatabases" in r.stdout, r.stdout)

        kb_jql = WORK / "kb-jira-jql"
        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--jql", 'status = "Open"', kb=kb_jql)
        check("a user JQL narrows the run", "added      1" in r.stdout, r.stdout + r.stderr[-200:])
        check("the narrowed run wrote the matching issue",
              sorted(manifest(kb_jql)) == ["DBA-201"], str(sorted(manifest(kb_jql))))

        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--since", "2026-01-01", kb=kb_jira)
        check("an incremental pass exits 0", r.returncode == 0, r.stderr[-400:])
        check("an incremental pass tombstones nothing", "deprecated 0" in r.stdout, r.stdout)
        check("an issue outside the window stays current",
              manifest(kb_jira)["OPS-102"]["status"] == "current",
              str(manifest(kb_jira)["OPS-102"]["status"]))
        check("the partial view says so", "tombstones: skipped" in r.stderr, r.stderr[-300:])

        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--since", "2030-01-01", kb=kb_jira)
        check("an empty incremental window is a success",
              r.returncode == 0 and "deprecated 0" in r.stdout and "nothing changed" in r.stderr,
              r.stdout + r.stderr[-300:])

        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "wrong-token",
                kb=WORK / "kb-jira-denied")
        check("a rejected token is named, not summarised",
              r.returncode == 2 and "401" in r.stderr and "access token" in r.stderr,
              r.stderr[-300:])

        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--jql", 'fixVersion = "1.0"', kb=WORK / "kb-jira-bad-query")
        check("a refused query is reported as the query, not as raw JSON",
              r.returncode == 2 and "Jira refused the query" in r.stderr
              and "fixVersion" in r.stderr and '"errorMessages"' not in r.stderr,
              r.stderr[-400:])

        print("case 14e: --no-attachments and --dry-run touch nothing")
        kb_plain = WORK / "kb-jira-noattachments"
        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--no-attachments", kb=kb_plain)
        check("a run without attachments still writes the articles",
              r.returncode == 0 and "added      4" in r.stdout, r.stdout + r.stderr[-200:])
        check("no attachment directory is created", not (kb_plain / "attachments").exists(),
              str(list(kb_plain.rglob("*")))[:300])
        kb_dry = WORK / "kb-jira-dryrun"
        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--dry-run", kb=kb_dry)
        check("a dry run writes no article", not list(kb_dry.rglob("*.md")),
              str(list(kb_dry.rglob("*")))[:300])
        check("a dry run writes no attachment", not (kb_dry / "attachments").exists(),
              str(list(kb_dry.rglob("*")))[:300])

        r = run("fetch", "--kind", "jira", "--url", jurl, "--token", "test-token",
                "--spaces", "OPS", kb=kb_jira)
        check("a narrowed project set tombstones the dropped one",
              manifest(kb_jira)["DBA-201"]["status"] == "deprecated",
              str(manifest(kb_jira)["DBA-201"]["status"]))
    finally:
        jira.terminate()
        try:
            jira.wait(timeout=5)
        except subprocess.TimeoutExpired:
            jira.kill()

    print("case 14f: Rocket.Chat source — channels, threads and daily digests")
    rc = subprocess.Popen(
        [PY, str(HERE / "mock_rocketchat.py"), "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )
    try:
        rport = re.search(r"PORT=(\d+)", rc.stdout.readline()).group(1)
        rurl = f"http://127.0.0.1:{rport}"
        rc_env = {"ROCKETCHAT_TOKEN": "test-token"}
        kb_rc = WORK / "kb-rc"
        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                "--progress", kb=kb_rc, env=rc_env)
        check("rocketchat fetch exit 0", r.returncode == 0, r.stderr[-600:])
        check("threads and channel-days become articles", "added      7" in r.stdout,
              r.stdout + r.stderr[-300:])
        for stage in ("PHASE listing", "PHASE writing", "PHASE indexing"):
            check(f"the rocketchat run announces {stage.split()[1]}", stage in r.stderr,
                  r.stderr[-500:])
        lines = [ln for ln in r.stderr.splitlines() if ln.startswith("PROGRESS ")]
        check("the total counts every room message", bool(lines) and lines[0].split(" ")[1].endswith("/13"),
              str(lines[:3]))
        check("progress names the channel", {"#ops", "#dba-team"} <= {ln.rsplit(" ", 1)[-1] for ln in lines},
              str(lines))

        rows = manifest(kb_rc)
        check("a thread is an article keyed by its opening message",
              "mOpsThread1" in rows and "mDbaThread" in rows, str(sorted(rows)))
        check("a channel-day is an article", "ROOMops0000000001-2026-11-30" in rows, str(sorted(rows)))
        check("a public channel and a private group both import",
              rows["mOpsThread1"]["space"] == "#ops" and rows["mDbaThread"]["space"] == "#dba-team",
              str({k: v["space"] for k, v in rows.items()}))
        check("the article links back to the message",
              rows["mOpsThread1"]["source_url"] == f"{rurl}/channel/ops?msg=mOpsThread1",
              rows["mOpsThread1"]["source_url"])
        check("a private group links under /group",
              rows["mDbaThread"]["source_url"] == f"{rurl}/group/dba-team?msg=mDbaThread",
              rows["mDbaThread"]["source_url"])
        check("the thread date is its last reply",
              rows["mOpsThread1"]["source_updated"] == "2026-11-20",
              rows["mOpsThread1"]["source_updated"])

        thread = article(kb_rc, "mOpsThread1").read_text(encoding="utf-8")
        check("the thread carries every reply, including a hidden one",
              "Сначала drain лидера" in thread and "На pg02 тоже?" in thread
              and "Да, по очереди" in thread, thread[:1200])
        check("the thread names its authors and time",
              "Alice Ivanova (@alice)" in thread and "2026-11-20 10:05" in thread, thread[:600])
        check("the thread header says it is a thread",
              "· thread ·" in thread and f"[Open in Rocket.Chat]({rurl}/channel/ops?msg=mOpsThread1)" in thread,
              thread[:400])

        day = article(kb_rc, "ROOMops0000000001-2026-11-21").read_text(encoding="utf-8")
        check("a file upload stays a link to the server",
              f"[schema.png]({rurl}/file-upload/fileOps1/schema.png)" in day, day[-800:])
        check("a rich attachment becomes a bullet with its text",
              "[Ранбук](https://wiki.example/runbook)" in day and "Проверено на pg01" in day, day[-900:])
        digest20 = article(kb_rc, "ROOMops0000000001-2026-11-20").read_text(encoding="utf-8")
        check("a thread opening is not copied into the day digest",
              digest20.count("### ") == 1 and "Сначала drain лидера" not in digest20,
              digest20[:800])
        check("the digest links the thread that started that day",
              "## Threads" in digest20 and "как-ротировать-пароли-patroni-в-двух-цод--mOpsThread1.md" in digest20,
              digest20[-600:])
        check("a system message is not text",
              "bob joined" not in "".join(p.read_text(encoding="utf-8")
                                          for p in kb_rc.rglob("*.md")), "a join event leaked into the base")
        check("the article is searchable",
              "mops-thread1" in (kb_rc / "INDEX.md").read_text(encoding="utf-8").lower()
              or "ротировать" in (kb_rc / "INDEX.md").read_text(encoding="utf-8").lower(),
              (kb_rc / "INDEX.md").read_text(encoding="utf-8")[:500])

        def rc_stats():
            with urllib.request.urlopen(f"{rurl}/__stats") as answer:
                return json.loads(answer.read().decode("utf-8"))

        check("a hidden reply was read through the thread endpoint", rc_stats()["threads"] >= 1,
              str(rc_stats()))

        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                kb=kb_rc, env=rc_env)
        check("a second rocketchat run changes nothing", "unchanged  7" in r.stdout,
              r.stdout + r.stderr[-300:])

        print("case 14g: Rocket.Chat — channel list, incremental pass, a bad token")
        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                "--list-spaces", kb=WORK / "kb-rc-list", env=rc_env)
        check("the channel list is id and name",
              "ROOMops0000000001\t#ops" in r.stdout and "ROOMdba0000000002\t#dba-team" in r.stdout,
              r.stdout)

        kb_one = WORK / "kb-rc-one"
        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                "--spaces", "dba-team", kb=kb_one, env=rc_env)
        check("--spaces accepts a channel name", r.returncode == 0 and "added      2" in r.stdout,
              r.stdout + r.stderr[-300:])
        check("the selection imports only that channel",
              {row["space"] for row in manifest(kb_one).values()} == {"#dba-team"},
              str({row["space"] for row in manifest(kb_one).values()}))

        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                "--since", "2026-11-30", kb=kb_rc, env=rc_env)
        check("an incremental pass exits 0", r.returncode == 0, r.stderr[-500:])
        check("an incremental pass tombstones nothing",
              "deprecated 0" in r.stdout and "tombstones: skipped" in r.stderr,
              r.stdout + r.stderr[-300:])
        check("an article outside the window stays current",
              manifest(kb_rc)["mOpsThread1"]["status"] == "current",
              str(manifest(kb_rc)["mOpsThread1"]["status"]))
        check("the window still yields its own day",
              "ROOMops0000000001-2026-11-30" in manifest(kb_rc), str(sorted(manifest(kb_rc))))

        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                "--since", "2030-01-01", kb=kb_rc, env=rc_env)
        check("an empty incremental window is a success",
              r.returncode == 0 and "deprecated 0" in r.stdout and "nothing changed" in r.stderr,
              r.stdout + r.stderr[-300:])

        # A full run that finds nothing must be refused before the writer would
        # tombstone a whole base it merely saw no page of.
        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                "--spaces", "ROOMempty000000003", kb=kb_rc, env=rc_env)
        check("an empty full run is refused with rc-empty",
              r.returncode == 3 and "rc-empty" in r.stderr, r.stdout + r.stderr[-300:])
        check("and it leaves every article as it was",
              all(row["status"] == "current" for row in manifest(kb_rc).values()),
              str({key: row["status"] for key, row in manifest(kb_rc).items()}))

        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--user", "u_alice",
                "--token", "wrong-token", kb=WORK / "kb-rc-denied", env={})
        check("a rejected token is named", r.returncode == 2 and "401" in r.stderr
              and "rc-auth" in r.stderr, r.stderr[-400:])

        r = run("fetch", "--kind", "rocketchat", "--url", rurl, "--token", "test-token",
                kb=WORK / "kb-rc-nouser", env={})
        check("a user id is required", r.returncode == 2 and "user id" in r.stderr, r.stderr[-300:])
    finally:
        rc.terminate()
        try:
            rc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            rc.kill()

    print("case 14h: a rejected TLS certificate names --insecure, and the flag accepts it")
    tls = make_self_signed(WORK)
    if not tls:
        print("  SKIP  openssl is not available, so no test certificate can be made")
    else:
        tls_mock = subprocess.Popen(
            [PY, str(HERE / "mock_rocketchat.py"), "--port", "0",
             "--tls-cert", str(tls[0]), "--tls-key", str(tls[1])],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
        )
        try:
            tport = re.search(r"PORT=(\d+)", tls_mock.stdout.readline()).group(1)
            turl = f"https://127.0.0.1:{tport}"
            r = run("fetch", "--kind", "rocketchat", "--url", turl, "--user", "u_alice",
                    kb=WORK / "kb-rc-tls", env=rc_env)
            check("an untrusted certificate is refused, not retried as a network error",
                  r.returncode == 2 and "--insecure" in r.stderr
                  and "CERTIFICATE_VERIFY_FAILED" in r.stderr, r.stderr[-500:])
            kb_tls = WORK / "kb-rc-tls-ok"
            r = run("fetch", "--kind", "rocketchat", "--url", turl, "--user", "u_alice",
                    "--insecure", kb=kb_tls, env=rc_env)
            check("--insecure accepts the certificate and imports",
                  r.returncode == 0 and "added      7" in r.stdout,
                  r.stdout + r.stderr[-400:])
        finally:
            tls_mock.terminate()
            try:
                tls_mock.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tls_mock.kill()

    print("case 14i: a 429 that names its wait is waited out, not failed")
    limited = subprocess.Popen(
        [PY, str(HERE / "mock_rocketchat.py"), "--port", "0", "--rate-limit", "3"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )
    try:
        lport = re.search(r"PORT=(\d+)", limited.stdout.readline()).group(1)
        lurl = f"http://127.0.0.1:{lport}"
        kb_limit = WORK / "kb-rc-limited"
        r = run("fetch", "--kind", "rocketchat", "--url", lurl, "--user", "u_alice",
                kb=kb_limit, env=rc_env)
        check("a rate-limited run still finishes", r.returncode == 0 and "added      7" in r.stdout,
              r.stdout + r.stderr[-500:])
        check("the wait the server asked for is obeyed and retried",
              "rate limited: waiting 1 s" in r.stderr, r.stderr[-600:])
        check("the total wait is reported", "waited 3 s in total" in r.stderr, r.stderr[-400:])
        with urllib.request.urlopen(f"{lurl}/__stats") as answer:
            stats = json.loads(answer.read().decode("utf-8"))
        check("the mock did rate-limit the run", stats["rate_limited"] == 3, str(stats))

        # A selected channel the account cannot see is named, not silently dropped:
        # "4 channels" instead of 5 is otherwise unexplainable.
        kb_part = WORK / "kb-rc-missing"
        r = run("fetch", "--kind", "rocketchat", "--url", lurl, "--user", "u_alice",
                "--spaces", "ROOMdba0000000002,ROOMgone0000000000", kb=kb_part, env=rc_env)
        check("a missing selected channel is named",
              r.returncode == 0 and "not visible to this account: ROOMgone0000000000" in r.stderr,
              r.stderr[-500:])
        check("the visible part of the selection still imports", "added      2" in r.stdout,
              r.stdout + r.stderr[-300:])
    finally:
        limited.terminate()
        try:
            limited.wait(timeout=5)
        except subprocess.TimeoutExpired:
            limited.kill()

    print("case 14d: a download cut short skips that file, not the import")
    broken = subprocess.Popen(
        [PY, str(HERE / "mock_jira.py"), "--port", "0", "--truncate-attachment"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )
    try:
        bport = broken.stdout.readline().strip().split("=", 1)[1]
        burl = f"http://127.0.0.1:{bport}"
        kb_broken = WORK / "kb-jira-broken"
        r = run("fetch", "--kind", "jira", "--url", burl, "--token", "test-token", kb=kb_broken)
        check("a truncated download does not stop the import",
              r.returncode == 0 and "added      4" in r.stdout, r.stdout + r.stderr[-500:])
        check("the cut file is not kept",
              not (kb_broken / "attachments" / "OPS-101" / "topology.png").exists(), "file exists")
        check("the skip is logged", "topology.png" in r.stderr and "skipped" in r.stderr,
              r.stderr[-500:])
        check("the article is still written", article(kb_broken, "OPS-101") is not None)
    finally:
        broken.terminate()
        try:
            broken.wait(timeout=5)
        except subprocess.TimeoutExpired:
            broken.kill()

    print("case 15: the skill ships the same engine")
    twins = [ROOT / "kb.py", ROOT.parent / "skill" / "scripts" / "kb.py"]
    if all(p.exists() for p in twins):
        check("skill copy matches engine/kb.py",
              twins[0].read_bytes() == twins[1].read_bytes(),
              "copy skill/scripts/kb.py from engine/kb.py")

    print("case 16: file-name rules for attachment titles")
    sys.path.insert(0, str(ROOT))
    import kb as kb_mod  # noqa: E402  (imported here so the CLI cases stay isolated)
    check("colon becomes an underscore",
          kb_mod.safe_component("image2026-2-3 21:0:24.png") == "image2026-2-3 21_0_24.png",
          kb_mod.safe_component("image2026-2-3 21:0:24.png"))
    check("windows-forbidden characters are all replaced",
          not any(ch in kb_mod.safe_component('a<b>c:d"e/f\\g|h?i*j.png') for ch in '<>:"/\\|?*'),
          kb_mod.safe_component('a<b>c:d"e/f\\g|h?i*j.png'))
    check("reserved device names are prefixed",
          kb_mod.safe_component("CON.txt") == "_CON.txt" and kb_mod.safe_component("lpt1") == "_lpt1",
          kb_mod.safe_component("CON.txt"))
    check("trailing dots and spaces are dropped",
          kb_mod.safe_component("report. . ") == "report", kb_mod.safe_component("report. . "))
    check("an empty name still yields a component", kb_mod.safe_component("   ") == "_")
    long_name = kb_mod.safe_component("x" * 300 + ".png")
    check("long names keep their extension", len(long_name) <= 120 and long_name.endswith(".png"), str(len(long_name)))

    print("case 16b: a cancelled stream keeps what it wrote and tombstones nothing")
    cancel_kb = WORK / "kb-jira"
    cancel_L = kb_mod.kb_layout(cancel_kb)
    before_rows = manifest(cancel_kb)

    def cancelled_stream():
        yield {
            "id": "OPS-900", "space": "Operations", "title": "OPS-900: written before the stop",
            "label": "OPS-900", "rel": "operations/ops-900--OPS-900.md", "url": "",
            "source_updated": "2026-01-01", "body": "# written before the stop\n\nkeep me\n",
        }
        raise kb_mod.PartialStream()

    import contextlib
    import io
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        stats = kb_mod.write_pages(cancel_kb, cancel_L, cancelled_stream(), partial=False)
    after_rows = manifest(cancel_kb)
    check("the page written before the cancel is kept", stats["added"] == 1, str(stats))
    check("its file is on disk", article(cancel_kb, "OPS-900") is not None, str(after_rows.keys()))
    check("the manifest knows it", "OPS-900" in after_rows, str(sorted(after_rows)))
    check("nothing else is tombstoned by a stopped run",
          all(after_rows[pid]["status"] == before_rows[pid]["status"]
              for pid in before_rows), str({pid: row["status"] for pid, row in after_rows.items()}))
    check("the reason is reported", "stopped early" in err.getvalue(), err.getvalue()[-300:])
    check("and the tombstone pass is explained", "stopped before the source was exhausted" in err.getvalue(),
          err.getvalue()[-300:])

    print("case 16c: a retitled page keeps its hand-maintained frontmatter")
    kb_ren = WORK / "kb-rename"
    L_ren = kb_mod.kb_layout(kb_ren)

    def renamed_page(title, rel, body):
        return {"id": "X-1", "space": "Ops", "title": title, "label": "X-1", "rel": rel,
                "url": "", "source_updated": "2026-01-01", "body": body}

    kb_mod.write_pages(kb_ren, L_ren,
                       [renamed_page("X-1: first title", "ops/x-1-first--X-1.md", "# body\n\nkeep\n")],
                       all_ids={"X-1"}, url_of=lambda p: "test:x")
    first = article(kb_ren, "X-1")
    fm, body = kb_mod.fm_parse(first.read_text(encoding="utf-8"))
    fm["status"] = "legacy"
    fm["owner"] = "anna"
    fm["notes"] = "hand note"
    first.write_text(kb_mod.fm_dump(fm) + "\n\n" + body, encoding="utf-8")

    stats = kb_mod.write_pages(
        kb_ren, L_ren,
        [renamed_page("X-1: second title", "ops/x-1-second--X-1.md", "# body\n\nkeep\n")],
        all_ids={"X-1"}, url_of=lambda p: "test:x")
    moved = article(kb_ren, "X-1")
    fm2, _ = kb_mod.fm_parse(moved.read_text(encoding="utf-8"))
    check("the rename moves the file", moved.name.startswith("x-1-second"), moved.name)
    check("the status survives the rename", str(fm2.get("status")) == "legacy", str(fm2))
    check("the owner survives the rename", str(fm2.get("owner")) == "anna", str(fm2))
    check("the note survives the rename", str(fm2.get("notes")) == "hand note", str(fm2))
    check("a rename is one changed page", stats.get("changed") == 1 and stats.get("added") == 0,
          str(stats))
    check("a rename is not a duplicate", stats.get("duplicates") == 0, str(stats))

    print("case 17: two archive files claiming one page id")
    dupes = WORK / "dupes.zip"
    make_fixture.build_duplicate_ids(dupes)
    kb7 = WORK / "kb-dupes"
    r = run("import", "--zip", str(dupes), kb=kb7)
    check("duplicate-id import exits 0", r.returncode == 0, r.stderr[-500:])
    check("the stale twin is reported", "duplicates 1" in r.stdout, r.stdout)
    survivors = list(kb7.rglob("*--900.md"))
    check("exactly one article file for the id", len(survivors) == 1, str([f.name for f in survivors]))
    check("the last written page wins", bool(survivors) and survivors[0].name.startswith("second"),
          str([f.name for f in survivors]))
    con = sqlite3.connect(str(kb7 / "kb.sqlite"))
    indexed = con.execute("SELECT count(*) FROM meta WHERE id = '900'").fetchone()[0]
    con.close()
    check("the index holds one row for the id", indexed == 1, str(indexed))

    # A hand-copied twin must not break indexing either.
    if survivors:
        shutil.copy(survivors[0], survivors[0].parent / "manual-copy--900.md")
        r = run("index", kb=kb7)
        check("index survives a duplicate id", r.returncode == 0, r.stderr[-400:])
        check("index warns about the twin", "repeat a page id" in r.stderr, r.stderr[-400:])
        con = sqlite3.connect(str(kb7 / "kb.sqlite"))
        indexed = con.execute("SELECT count(*) FROM meta").fetchone()[0]
        con.close()
        check("still one row per id after reindex", indexed == 1, str(indexed))

    print("case 18: a base packs and unpacks as a portable archive")
    meta_file = WORK / "base-meta.json"
    meta_file.write_text(json.dumps({
        "name": "Demо", "source": "api", "baseUrl": "https://confluence.example.local",
        "spaces": ["DBA"], "spacesAll": False, "locale": "ru",
    }, ensure_ascii=False), encoding="utf-8")
    (kb / "raw").mkdir(exist_ok=True)
    (kb / "raw" / "cache.bin").write_bytes(b"not part of the corpus")
    # A page may attach a markdown file: it travels with the archive but is not
    # an article and must not inflate the count.
    (kb / "attachments" / "101").mkdir(parents=True, exist_ok=True)
    (kb / "attachments" / "101" / "notes.md").write_text("# notes\n", encoding="utf-8")
    base_zip = WORK / "base.zip"
    r = run("pack", "--out", str(base_zip), "--meta", str(meta_file), "--progress", "--json")
    check("pack exits 0", r.returncode == 0, r.stderr[-400:])
    packed = json.loads(r.stdout.strip().splitlines()[-1])
    check("pack reports the articles", packed.get("articles") == 3, str(packed))
    progress = [(int(a), int(b)) for a, b in re.findall(r"^PACK (\d+)/(\d+)$", r.stderr, re.M)]
    check("pack reports byte progress", bool(progress), r.stderr[-300:])
    if progress:
        check("progress starts at zero", progress[0][0] == 0, str(progress[0]))
        check("progress ends at the total", progress[-1][0] == progress[-1][1] > 0, str(progress[-1]))
    with zipfile.ZipFile(base_zip) as zf:
        names = zf.namelist()
        payload = json.loads(zf.read("knowledge-base.json").decode("utf-8"))
        check("archive carries the format marker", payload.get("format") == "dsh-knowledge-base-base")
        check("archive carries the base url", payload["source"].get("baseUrl") == "https://confluence.example.local")
        check("archive carries no credentials", not any(
            key in payload["source"] for key in ("token", "password", "user", "auth")))
        check("archive keeps the articles", any(name.endswith("--101.md") for name in names), str(names[:5]))
        check("archive keeps the index", "kb/kb.sqlite" in names, str(names[:5]))
        check("archive keeps a markdown attachment", "kb/attachments/101/notes.md" in names, str(names[:5]))
        check("a markdown attachment is not an article", packed.get("articles") == 3, str(packed))
        check("archive leaves the export cache behind", not any(name.startswith("kb/raw/") for name in names))
        check("archive leaves v1 state behind", "kb/connection.json" not in names)
    checked = run("unpack", "--archive", str(base_zip), "--check", "--json")
    check("unpack --check exits 0", checked.returncode == 0, checked.stderr[-300:])
    summary = json.loads(checked.stdout.strip().splitlines()[-1])
    check("check reports three articles", summary.get("articles") == 3, str(summary))
    check("check names the base url", summary["source"].get("baseUrl") == "https://confluence.example.local")
    check("check writes nothing", not (WORK / "kb-check").exists())
    kb_copy = WORK / "kb-copy"
    r = run("unpack", "--archive", str(base_zip), "--json", kb=kb_copy)
    check("unpack exits 0", r.returncode == 0, r.stderr[-400:])
    check("copy has the same article count",
          "articles: 3" in run("stats", kb=kb_copy).stdout, run("stats", kb=kb_copy).stdout)
    found = run("search", "Patroni", "-n", "1", kb=kb_copy)
    check("copy is searchable after the move", "Patroni" in found.stdout, found.stdout[-300:])

    print("case 19: a hostile or foreign archive is refused")
    evil = WORK / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("knowledge-base.json", json.dumps({"format": "dsh-knowledge-base-base", "version": 1, "source": {}}))
        zf.writestr("kb/../../evil.txt", "x")
    r = run("unpack", "--archive", str(evil), "--check", "--json")
    check("path traversal is refused", '"code": "archive-unsafe"' in r.stdout, r.stdout[-300:])
    foreign = WORK / "foreign.zip"
    with zipfile.ZipFile(foreign, "w") as zf:
        zf.writestr("kb/x.md", "x")
    r = run("unpack", "--archive", str(foreign), "--check", "--json")
    check("an archive without the marker is refused", '"archive-meta-missing"' in r.stdout, r.stdout[-300:])
    wrong = WORK / "wrong.zip"
    with zipfile.ZipFile(wrong, "w") as zf:
        zf.writestr("knowledge-base.json", json.dumps({"format": "something-else", "version": 1}))
        zf.writestr("kb/x.md", "x")
    r = run("unpack", "--archive", str(wrong), "--check", "--json")
    check("a foreign format is refused", '"archive-format"' in r.stdout, r.stdout[-300:])
    r = run("unpack", "--archive", str(WORK / "nope.zip"), "--check", "--json")
    check("a missing archive is refused", '"archive-missing"' in r.stdout, r.stdout[-300:])

    print("case 19b: an archive with the earlier marker still opens")
    legacy = WORK / "legacy-base.zip"
    with zipfile.ZipFile(legacy, "w") as zf:
        zf.writestr("confluence-kb.json", json.dumps(
            {"format": "dsh-confluence-kb-base", "version": 1, "source": {"name": "Legacy"}}))
        zf.writestr("kb/dba/x--1.md", "# x\n")
    r = run("unpack", "--archive", str(legacy), "--check", "--json")
    check("the earlier marker still opens", r.returncode == 0 and '"ok": true' in r.stdout, r.stdout[-300:])

    print("case 20: pack refuses an unreadable metadata file")
    broken = WORK / "broken-meta.json"
    broken.write_text("{not json", encoding="utf-8")
    r = run("pack", "--out", str(WORK / "broken.zip"), "--meta", str(broken), "--json")
    check("broken metadata is refused", '"meta-unreadable"' in r.stdout, r.stdout[-300:])

    print("case 21: --version and the registry default source")
    r = subprocess.run([PY, str(KB_PY), "--version"], capture_output=True, text=True, encoding="utf-8")
    expected = json.loads((ROOT.parent / "package.json").read_text(encoding="utf-8"))["version"]
    check("version is printed and matches the package",
          f"kb.py {expected}" in r.stdout, r.stdout + r.stderr)
    home = WORK / "home-default"
    if home.exists():
        shutil.rmtree(home)
    shutil.copytree(kb_copy, home / "proj")
    (home / "knowledge-sources.json").write_text(json.dumps({
        "version": 2, "defaultId": "proj",
        "sources": [{"id": "proj", "root": str(home / "proj")}],
    }), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "KB_HOME"}
    env["KB_DIR"] = str(home)
    r = subprocess.run([PY, str(KB_PY), "stats"], capture_output=True, text=True,
                       encoding="utf-8", env=env)
    check("the registry default is used without --kb",
          r.returncode == 0 and "articles: 3" in r.stdout, (r.stdout + r.stderr)[-400:])
    empty_home = WORK / "home-empty"
    empty_home.mkdir(exist_ok=True)
    r = subprocess.run([PY, str(KB_PY), "stats"], capture_output=True, text=True,
                       encoding="utf-8",
                       env={**{k: v for k, v in os.environ.items() if k != "KB_HOME"},
                            "KB_DIR": str(empty_home)})
    check("without a registry the engine explains the requirement",
          r.returncode != 0 and "no knowledge base configured" in r.stderr, r.stderr[-300:])

    print("case 22: a pending stop request ends the run before any request")
    marker = WORK / "cancel-now"
    marker.write_text("stop", encoding="utf-8")
    # No server: the run must stop before contacting one at all.
    r = run("fetch", "--kind", "jira", "--url", "http://127.0.0.1:1", "--token", "test-token",
            "--cancel-file", str(marker), kb=WORK / "kb-jira-cancel")
    check("a pending stop ends the run before any request",
          r.returncode == 3 and "cancelled before contacting the server" in r.stderr,
          r.stderr[-300:])
    check("the run removes the stop request it obeyed", not marker.exists(), str(marker))
    check("and reports zeros rather than an import", "added      0" in r.stdout, r.stdout)

    print("case 23: an Obsidian folder becomes articles")
    vault = WORK / "vault"
    (vault / "Notes").mkdir(parents=True)
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "app.json").write_text("{}", encoding="utf-8")
    (vault / "Notes" / "Alpha.md").write_text(
        "---\n"
        "title: Alpha note\n"
        "updated: 2026-10-05\n"
        "tags:\n"
        "  - patroni\n"
        "  - etcd\n"
        "---\n"
        "# Alpha note\n\n"
        "See [[Beta]] and [[Notes/Gamma|the gamma note]].\n\n"
        "![[diagram.png]]\n\n"
        "[plain](../Beta.md) and `[[code-is-not-a-link]]` stay.\n\n"
        "```\n[[also-not-a-link]]\n```\n",
        encoding="utf-8")
    (vault / "Beta.md").write_text("# Beta\n\nBack to [[Alpha]].\n", encoding="utf-8")
    (vault / "Notes" / "Gamma.md").write_text("# Gamma\n\nNothing.\n", encoding="utf-8")
    (vault / "Notes" / "diagram.png").write_bytes(b"PNG")

    kb_vault = WORK / "kb-vault"
    r = run("import", "--kind", "obsidian", "--vault", str(vault), "--progress", kb=kb_vault)
    check("an Obsidian folder imports", r.returncode == 0 and "added      3" in r.stdout, r.stderr[-400:])
    vin = manifest(kb_vault)
    check("the vault-relative path is the id", "Notes/Alpha" in vin and "Beta" in vin, str(list(vin)))
    alpha_row = vin["Notes/Alpha"]
    alpha_md = (kb_vault / alpha_row["path"]).read_text(encoding="utf-8")
    check("the frontmatter title wins", "title: Alpha note" in alpha_md, alpha_md[:300])
    check("the frontmatter date is the source date", "source_updated: 2026-10-05" in alpha_md, alpha_md[:300])
    check("block-list tags survive", 'tags: ["patroni", "etcd"]' in alpha_md, alpha_md[:400])
    check("a repeated H1 is not duplicated in the body", "\n# Alpha note" not in alpha_md.split("---", 2)[2])
    check("a wikilink resolves to the article",
          vin["Beta"]["path"].rsplit("/", 1)[-1] in alpha_md, alpha_md)
    check("a wikilink alias is the label", "[the gamma note](" in alpha_md, alpha_md)
    check("a relative markdown link resolves too", alpha_md.count("beta--") >= 2, alpha_md)
    copied = list((kb_vault / "attachments").rglob("diagram.png"))
    check("an embedded file is copied into the base", len(copied) == 1, str(copied))
    check("the embed links to the copy", "../attachments/" in alpha_md, alpha_md)
    check("inline code is not rewritten", "`[[code-is-not-a-link]]`" in alpha_md, alpha_md)
    check("a fenced block is not rewritten", "[[also-not-a-link]]" in alpha_md, alpha_md)
    check("the Obsidian settings folder is not a note", ".obsidian" not in vin, str(list(vin)))
    check("the vault folder is a space", vin["Beta"]["space"] == "vault", vin["Beta"]["space"])
    check("the top folder is a space", vin["Notes/Alpha"]["space"] == "Notes", vin["Notes/Alpha"]["space"])

    r = run("inspect", "--vault", str(vault), "--json")
    info = json.loads(r.stdout.strip().splitlines()[-1])
    check("inspect counts the notes without a base",
          info.get("ok") and info.get("notes") == 3, r.stdout[-300:])
    check("inspect names the folders", {row["key"] for row in info.get("spaces", [])} == {"Notes", "vault"},
          str(info.get("spaces")))

    r = run("import", "--kind", "obsidian", "--vault", str(vault), kb=kb_vault)
    check("a vault reimport changes nothing", "unchanged  3" in r.stdout, r.stdout)
    alpha_path = kb_vault / alpha_row["path"]
    text = alpha_path.read_text(encoding="utf-8").replace("status: current", "status: legacy")
    alpha_path.write_text(text, encoding="utf-8")
    r = run("import", "--kind", "obsidian", "--vault", str(vault), kb=kb_vault)
    check("a hand-edited status survives an unchanged reimport",
          "status: legacy" in alpha_path.read_text(encoding="utf-8"), r.stdout)

    (vault / "Notes" / "Alpha.md").write_text(
        (vault / "Notes" / "Alpha.md").read_text(encoding="utf-8") + "\nNew paragraph.\n",
        encoding="utf-8")
    r = run("import", "--kind", "obsidian", "--vault", str(vault), kb=kb_vault)
    changed = alpha_path.read_text(encoding="utf-8")
    check("a changed note is rewritten", "changed    1" in r.stdout and "New paragraph." in changed, r.stdout)
    check("the hand-edited status survives the change", "status: legacy" in changed, changed[:400])

    kb_notes = WORK / "kb-vault-notes"
    r = run("import", "--kind", "obsidian", "--vault", str(vault), "--spaces", "Notes", kb=kb_notes)
    check("a folder filter narrows the run", "added      2" in r.stdout and "filtered   1" in r.stdout, r.stdout)
    check("the filtered-out note is not written", "Beta" not in manifest(kb_notes), str(list(manifest(kb_notes))))

    kb_dry = WORK / "kb-vault-dry"
    r = run("import", "--kind", "obsidian", "--vault", str(vault), "--dry-run", kb=kb_dry)
    check("an Obsidian dry run writes no articles", not list(kb_dry.rglob("*.md")),
          str(list(kb_dry.rglob("*")))[:300])
    check("an Obsidian dry run copies no attachments", not (kb_dry / "attachments").exists(),
          str(list(kb_dry.rglob("*")))[:300])

    (vault / "Notes" / "Gamma.md").unlink()
    r = run("import", "--kind", "obsidian", "--vault", str(vault), kb=kb_vault)
    gamma = manifest(kb_vault).get("Notes/Gamma", {})
    check("a note gone from the vault is tombstoned", "deprecated 1" in r.stdout, r.stdout)
    check("the tombstoned article stays", gamma.get("status") == "deprecated"
          and (kb_vault / gamma["path"]).exists(), str(gamma))

    print("case 24: an Obsidian vault in a git repository")
    git_bin = shutil.which("git")
    if not git_bin:
        print("  SKIP  git is not installed")
    else:
        basic_env = engine.git_env("", "alice", "s3cret")
        basic_header = basic_env.get("GIT_CONFIG_VALUE_0", "")
        check("a login/password pair becomes a Basic header",
              basic_header == "Authorization: Basic "
              + base64.b64encode(b"alice:s3cret").decode(), basic_header)
        token_env = engine.git_env("tok")
        token_header = token_env.get("GIT_CONFIG_VALUE_0", "")
        check("a token becomes the x-access-token Basic header",
              token_header == "Authorization: Basic "
              + base64.b64encode(b"x-access-token:tok").decode(), token_header)
        both_env = engine.git_env("tok", "alice", "s3cret")
        check("the login/password pair wins over a token",
              both_env.get("GIT_CONFIG_VALUE_0") == basic_header,
              str(both_env.get("GIT_CONFIG_VALUE_0")))
        check("no credentials means no extra header", "GIT_CONFIG_VALUE_0" not in engine.git_env())
        repo = WORK / "vault-repo"
        (repo / "Notes").mkdir(parents=True)
        (repo / "Root.md").write_text("# Root\n\nSee [[Notes/Child]].\n", encoding="utf-8")
        (repo / "Notes" / "Child.md").write_text("# Child\n\nFirst version.\n", encoding="utf-8")

        def git_cmd(*args):
            return subprocess.run([git_bin, *args], cwd=repo, capture_output=True, text=True,
                                  encoding="utf-8")

        git_cmd("init", "-q")
        git_cmd("branch", "-M", "main")
        git_cmd("add", "-A")
        git_cmd("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "init")
        kb_git = WORK / "kb-git"
        r = run("fetch", "--kind", "obsidian", "--url", str(repo), "--progress", kb=kb_git)
        check("a git vault imports", r.returncode == 0 and "added      2" in r.stdout, r.stderr[-500:])
        check("the repository is mirrored inside the base", (kb_git / "raw" / "git" / ".git").is_dir())
        gin = manifest(kb_git)
        root_md = (kb_git / gin["Root"]["path"]).read_text(encoding="utf-8")
        check("the repository commit date is the source date",
              re.search(r"source_updated: \d{4}-\d{2}-\d{2}", root_md) is not None, root_md[:300])
        check("the note links to the other note",
              gin["Notes/Child"]["path"].rsplit("/", 1)[-1] in root_md, root_md)

        (repo / "Notes" / "Child.md").write_text("# Child\n\nSecond version.\n", encoding="utf-8")
        git_cmd("add", "-A")
        git_cmd("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "change")
        r = run("fetch", "--kind", "obsidian", "--url", str(repo), kb=kb_git)
        child_md = (kb_git / gin["Notes/Child"]["path"]).read_text(encoding="utf-8")
        check("a repository update is picked up", "changed    1" in r.stdout, r.stdout)
        check("the changed note has the new body", "Second version." in child_md, child_md)
        check("the unchanged note is left alone", "unchanged  1" in r.stdout, r.stdout)

        kb_sub = WORK / "kb-git-notes"
        r = run("fetch", "--kind", "obsidian", "--url", str(repo), "--path", "Notes", kb=kb_sub)
        check("a subfolder narrows the repository", "added      1" in r.stdout, r.stdout)
        check("only the subfolder note is written", list(manifest(kb_sub)) == ["Child"],
              str(list(manifest(kb_sub))))

        r = run("inspect", "--git", str(repo), "--json")
        git_info = json.loads(r.stdout.strip().splitlines()[-1])
        check("inspect lists the repository branches",
              git_info.get("ok") and "main" in git_info.get("branches", []), r.stdout[-300:])
        r = run("inspect", "--git", str(repo), "--ref", "missing-branch", "--json")
        check("inspect reports a missing ref", r.returncode == 2 and "git-ref-missing" in r.stdout,
              r.stdout[-300:])

    print("case 25: a pending stop ends an Obsidian run before it writes")
    stop = WORK / "vault-cancel"
    stop.write_text("stop", encoding="utf-8")
    r = run("import", "--kind", "obsidian", "--vault", str(vault), "--cancel-file", str(stop),
            kb=WORK / "kb-vault-cancel")
    check("a pending stop ends the vault run",
          r.returncode == 3 and "cancelled before the vault was read" in r.stderr, r.stderr[-300:])
    check("the vault run removes the stop request", not stop.exists(), str(stop))
    check("the vault run reports zeros", "added      0" in r.stdout, r.stdout)
    check("nothing was written for a stopped vault run",
          not (WORK / "kb-vault-cancel" / "MANIFEST.jsonl").exists(),
          str(list((WORK / "kb-vault-cancel").glob("*")) if (WORK / "kb-vault-cancel").exists() else "missing"))

    print("case 26: a vault over http with a login and password or a token")
    if not git_bin:
        print("  SKIP  git is not installed")
    else:
        http_root = WORK / "git-http"
        http_root.mkdir(parents=True)
        bare = http_root / "repo.git"
        init = subprocess.run([git_bin, "init", "--bare", "-q", str(bare)],
                              capture_output=True, text=True, encoding="utf-8")
        # `git init` points HEAD at the machine's default branch (still `master`
        # on a bare runner without a global config), while the test pushes
        # `main`. Without this the clone checks out nothing and the import finds
        # no notes — it passed only where `init.defaultBranch=main` was set.
        head = subprocess.run([git_bin, "-C", str(bare), "symbolic-ref", "HEAD", "refs/heads/main"],
                              capture_output=True, text=True, encoding="utf-8")
        push = subprocess.run([git_bin, "-C", str(repo), "push", "-q", str(bare), "main"],
                              capture_output=True, text=True, encoding="utf-8")
        check("a bare repository is prepared",
              init.returncode == 0 and head.returncode == 0 and push.returncode == 0,
              (init.stderr + head.stderr + push.stderr)[-300:])
        server = subprocess.Popen(
            [PY, str(HERE / "mock_git_http.py"), "--root", str(http_root), "--port", "0"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        try:
            line = server.stdout.readline()
            match = re.search(r"PORT=(\d+)", line)
            check("the mock git http server starts", bool(match), line)
            port = int(match.group(1)) if match else 0
            url = f"http://127.0.0.1:{port}/repo.git"
            r = run("fetch", "--kind", "obsidian", "--url", url, kb=WORK / "kb-http",
                    env={"OBSIDIAN_GIT_USER": "alice", "OBSIDIAN_GIT_PASSWORD": "s3cret"})
            check("http with a login and password imports",
                  r.returncode == 0 and "added      2" in r.stdout,
                  (r.stdout + r.stderr)[-500:])
            r = run("fetch", "--kind", "obsidian", "--url", url, kb=WORK / "kb-http-token",
                    env={"OBSIDIAN_GIT_TOKEN": "tok-123"})
            check("http with a token imports",
                  r.returncode == 0 and "added      2" in r.stdout,
                  (r.stdout + r.stderr)[-500:])
            r = run("fetch", "--kind", "obsidian", "--url", url, kb=WORK / "kb-http-anon")
            check("http without credentials is a git auth failure",
                  r.returncode == 2 and "git-auth" in r.stderr, r.stderr[-300:])
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()

    print("case 27: the search stand measures itself")
    r = subprocess.run([PY, str(HERE / "fuzzy_bench.py"), "--selftest"],
                       capture_output=True, text=True, encoding="utf-8")
    check("the stand passes its selftest", r.returncode == 0, (r.stdout + r.stderr)[-600:])
    r = subprocess.run([PY, str(HERE / "fuzzy_bench.py"), "--kb", str(WORK / "kb"),
                        "--samples", "3", "--min-df", "1"],
                       capture_output=True, text=True, encoding="utf-8")
    check("the stand runs against an imported base",
          r.returncode == 0 and "recall" in r.stdout, (r.stdout + r.stderr)[-600:])

    print("case 28: a mistyped term is corrected only when asked")
    r = run("search", "--json", "pgbounser")
    check("a typo matches nothing strictly", r.returncode == 0 and '"hits": []' in r.stdout,
          (r.stdout + r.stderr)[-300:])
    r = run("search", "--fuzzy", "--reuse-index", "--json", "pgbounser")
    check("the typo is corrected with --fuzzy",
          r.returncode == 0 and "pgbouncer" in r.stdout.lower(), (r.stdout + r.stderr)[-400:])
    check("the answer says that it was corrected", "corrected" in r.stdout, r.stdout[-300:])
    con = sqlite3.connect(WORK / "kb" / "kb.sqlite")
    try:
        vocab = con.execute("select count(*) from main.vocab").fetchone()[0]
        version = con.execute("pragma user_version").fetchone()[0]
    finally:
        con.close()
    check("the index carries a vocabulary", vocab > 20, str(vocab))
    check("the index records its layout version", version == engine.FTS_VERSION, str(version))

    print()
    if failures:
        print(f"{len(failures)} FAILED: {', '.join(failures)}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
