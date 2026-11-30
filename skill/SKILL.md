---
name: knowledge-base
description: "Search and cite the knowledge bases (markdown corpora under ~/.dsh/kb/<id>) before answering questions about internal infrastructure, PostgreSQL/Patroni, networking, hosts, or runbooks. Sources are Confluence (HTML exports or the REST API), Jira (REST API 2 with JQL), Obsidian vaults (a local folder or a git repository), and Rocket.Chat (REST API v1: threads and channel-day digests). Also covers importing, exporting and auditing the bases."
whenToUse: "The question may be answered by an internal wiki article (infrastructure, databases, deployment procedures, hostnames, ports, limits, runbooks), or the user asks to import, refresh, or review the knowledge base."
---

# Knowledge base

Russian translation of this document: [SKILL.ru.md](SKILL.ru.md).

A local markdown corpus built from external sources — Confluence HTML exports or its REST API, Jira
issues over REST API 2 and a JQL query, an Obsidian vault (a local folder or a git repository), and
Rocket.Chat channels over REST API v1. One article per page, issue, note, chat thread or channel-day,
with provenance and freshness metadata in the frontmatter.

- Root: one directory per source, `~/.dsh/kb/<id>` (Windows: `C:\Users\<user>\.dsh\kb\<id>`). `--kb` picks one; without it the engine uses `KB_HOME`, else the registry default, else explains that no base is configured.
- `INDEX.md` — generated table of contents by space.
- `scripts/kb.py` — `import`, `inspect`, `fetch`, `search`, `get`, `audit`, `stats`, `index`, `pack`, `unpack`; `--version` prints the engine version. Run it through `scripts/kb.ps1` on Windows or `scripts/kb` elsewhere; both find a working Python.
- `MANIFEST.jsonl` — one row per page: hash, dates, signals. Diffing lives here, not in the article.

Resolve `scripts/…` against this skill's base directory.

## Which base an answer comes from

Several sources may be configured, each its own base (`~/.dsh/kb/<id>`). The tools resolve the caller's workspace: a workspace with a bound
set searches exactly those sources, otherwise the default one. Every hit says which source it came
from; `kb_status` lists the sources, the default and what the caller reached. The CLI below takes
one base at a time through `--kb`, so point it at the directory of the source you mean.

## Answering from the base

When the `dsh-knowledge-base` plugin is installed, its tools are the primary path: `kb_search`,
`kb_read`, `kb_review`, `kb_status`. They return provenance with every hit, so no extra rule is
needed to see staleness. Use the CLI below when the plugin is absent, or for maintenance.

1. **Search before answering**; never recall an internal fact from memory when the base can
   hold it: `pwsh -File <skill>/scripts/kb.ps1 search "patroni etcd"`.
   FTS5 with prefix matching: 2–4 distinctive terms, Russian or English, no quotes needed.
   The search already corrects one mistyped term and, failing that, drops one; if it returns nothing,
   change the words rather than repeating the same query.
2. **Read the frontmatter of every hit** before trusting the body. Four fields decide:
   - `status` — `current` is usable; `legacy`/`deprecated` is history, say so explicitly.
   - `source_updated` — when the page itself last changed (`unknown` means nobody knows).
   - `ingested` — when this export was taken.
   - `review_after` — the date after which the article is due for re-verification.
3. **Read 1–3 whole articles**, not snippets, when the answer is procedural. Use `get <id>`.
4. **Cite what you used** in the answer: article title or `id` + `source_updated`. Link the article
   with the **absolute** `file=` path the tool prints (e.g. `[07. Статистика](C:/Users/me/.dsh/kb/confluence-fuzzy/projects/07-...md)`).
   A relative path is resolved against the session workspace, and the base lives outside it, so the
   app would answer "file not found"; the absolute path opens the article in the side panel.
   The tool also prints `source=` — the original page, the Jira issue (`/browse/<KEY>`), the vault
   file, the repository blob, or a Rocket.Chat message (`<server>/channel/<name>?msg=…`, or `/group/<name>` for a private group). Include
   that link too, so the reader can open the source (DSH opens
   chat links where Settings → General → "Open chat links in" says: the in-app sidebar or the default
   browser).

## Freshness rules (non-negotiable)

Split what you are about to say into durable and volatile:

- **Durable**: why a decision was made, architecture rationale, trade-offs, failure modes,
  conceptual explanations. Age matters little; an old rationale is still valid reasoning.
- **Volatile**: exact versions, IP addresses, hostnames, ports, paths, credentials, quotas,
  limits, UI steps, command flags. These rot silently and look authoritative while wrong.

Rules:

- A volatile fact from an article whose `source_updated` is older than ~6 months, or `unknown`,
  or whose `status` is not `current` — do **not** state as present tense. Either verify it live
  (a command, a config file, `--version`) or phrase it as "по состоянию на <date>, в статье
  <id> указано …" and flag it as possibly outdated.
- Prefer a live check over the wiki whenever the check is cheap. The wiki records intent at a
  point in time; the machine records the present.
- If two articles disagree, prefer the newer `source_updated` and mention the conflict instead
  of silently choosing.
- Deprecated articles stay in the base on purpose (tombstones). Use them to explain history and
  to warn about removed things, never as the current procedure.

## Project overrides

Before answering in a project, check for `<project>/.dsh/kb-overlay.md`. It pins
project-specific facts ("here PostgreSQL 18, not 16", "different addresses") and **wins over
the base**. When an overlay contradicts an article, say which one you followed.

## Maintaining the base

Import a new export (idempotent, safe to run repeatedly):

```
pwsh -File <skill>/scripts/kb.ps1 import --zip <path> --base-url https://confluence.example
```

Or pull straight from the Confluence REST API (Server/Data Center), all visible spaces:

```
pwsh -File <skill>/scripts/kb.ps1 fetch --url https://confluence.example --space-type all
```

The token is read from `CONFLUENCE_TOKEN` (or `JIRA_TOKEN` / `OBSIDIAN_GIT_TOKEN` /
`ROCKETCHAT_TOKEN` below); keep it there rather than on the command line, where a process list, shell
history and the agent's own tool call keep it. A Rocket.Chat user id is not a secret and travels as
`--user` (or `ROCKETCHAT_USER_ID`).

An internal server whose certificate has expired or is self-signed needs `--insecure` on
`fetch`; the settings page stores the same switch per source. The certificate is then not
verified — use it only for a host you trust, and renew the certificate when you can.

A Confluence **Server** that does not support personal access tokens ignores
`Authorization: Bearer` and answers as an anonymous user with an empty space list. Use Basic
auth there instead — the user name is a flag, the password comes from the environment:

```
$env:CONFLUENCE_PASSWORD = '...'
pwsh -File <skill>/scripts/kb.ps1 fetch --url http://confluence.example:8090 \
    --user your.name --space-type all
```

`fetch` writes an export-shaped archive from the API and runs the same importer, so within one
base an API pull and a file import diff against each other. Different *sources* keep different
bases (see "Which base an answer comes from"), so they never diff against one another. Useful flags: `--spaces KEY1,KEY2`,
`--since 2026-11-01` (only pages changed after a date), `--list-spaces`, `--no-attachments`,
`--save-zip <file>` to keep what was pulled.

### Jira

Jira issues come from the same `fetch` with `--kind jira`: `--url` is the Jira address, `--spaces`
takes project keys and `--jql` the conditions. The import supplies its own `ORDER BY updated ASC`,
so a typed `ORDER BY` is not needed. Credentials come from `JIRA_TOKEN` / `JIRA_PASSWORD` (or the
`CONFLUENCE_*` names, whichever is convenient):

```
pwsh -File <skill>/scripts/kb.ps1 fetch --kind jira --url https://jira.example \
    --spaces OPS --jql 'status != Closed'

pwsh -File <skill>/scripts/kb.ps1 fetch --kind jira --url https://jira.example --list-spaces
```

An issue becomes an article: the key is the id, the project is the space, `source_url` is
`<url>/browse/<KEY>`. Description and comments arrive as markdown, attachments are downloaded into
the base, and links to other issues resolve to local links when those issues are in the same run's
result.
An incremental pass is the same query plus `updated >= <last success date>`; it never tombstones,
and an empty result of such a pass is a success. An empty result of a **full** query is an error:
otherwise one wrong JQL would empty the base.

### Obsidian

A vault is a folder of `*.md` notes. Point `import --kind obsidian` at the folder, or
`fetch --kind obsidian` at a git repository (a shallow mirror is kept in `<base>/raw/git` and
fetched on each run):

```
pwsh -File <skill>/scripts/kb.ps1 import --kind obsidian --vault C:\Users\me\Notes

pwsh -File <skill>/scripts/kb.ps1 fetch --kind obsidian \
    --url https://github.com/owner/vault.git --ref main --path notes
```

The note's vault-relative path without `.md` is the id, a top-level folder is the space, and
frontmatter `title`/`updated`/`tags` are honoured. `[[wikilinks]]` and relative markdown links
resolve to other articles of the same run; `![[file.png]]` is copied into `attachments/`. A link to a
note outside the run stays as written. `.obsidian`, `.trash`, `.git` and dot-entries are not articles.
An Obsidian source is always read whole: `--spaces FOLDER` narrows a run, but there is no `--since`,
and the diff decides what changed. A private HTTP(S) repository takes a token from
`OBSIDIAN_GIT_TOKEN` (or `--token`), or a login and password from `OBSIDIAN_GIT_USER` /
`OBSIDIAN_GIT_PASSWORD` — never from the URL. An SSH address uses the machine's SSH key.

Before importing, a vault can be checked without touching the base:

```
pwsh -File <skill>/scripts/kb.ps1 inspect --vault <folder> [--json]
pwsh -File <skill>/scripts/kb.ps1 inspect --git <repository> [--ref <branch>] [--json]
# A private repository: OBSIDIAN_GIT_TOKEN or OBSIDIAN_GIT_USER/OBSIDIAN_GIT_PASSWORD in the env.
```

Before importing, an archive can be checked without touching the base:

```
pwsh -File <skill>/scripts/kb.ps1 inspect --zip <path> [--json]
```

It reports the size, the number of page HTML files, and the spaces found in each
`index.html`, with stable error codes (`file-missing`, `file-empty`, `file-not-zip`,
`file-no-pages`). `import --spaces KEY` narrows a multi-space archive; pages of the other
spaces are still counted as present, so narrowing never tombstones them. For Obsidian, `--vault`
reports notes and top-level folders, and `--git` reports branches and tags (a missing ref, missing
`git` and refused credentials have their own codes).

Both `import` and `fetch` accept `--progress`, which prints
`PROGRESS <done>/<total> <space>` lines on stderr, one per page (the space may be absent
while it is still unknown), and `PHASE listing|writing|indexing` marks the stage of a long run. The
DSH settings page parses exactly those formats; keep them stable.

- Unchanged pages are left byte-identical, so hand-added notes survive.
- Changed pages are regenerated from the export; frontmatter fields `status`, `tags`, `notes`,
  `owner`, `review_after`, `pin` are preserved.
- Pages missing from the new export are tombstoned (`status: deprecated`, `deprecated_on`), never deleted.
- Afterwards run `audit` to see the review queue, and `stats` for counts.

With the plugin installed, Settings → Knowledge base drives the same engine: it stores the
source (server URL + token, an export path, a vault folder or a repository with its ref and optional
subfolder, or a chat server with its user id and channels), the selected spaces, and the schedule,
shows live progress with a Stop button, and records each run in the Automation tasks page.

### Rocket.Chat

Rocket.Chat comes from the same `fetch` with `--kind rocketchat`: `--url` is the server address,
`--user` the id of the account that owns the token, and `--token` the personal access token. The
token may also come from `ROCKETCHAT_TOKEN`, the user id from `ROCKETCHAT_USER_ID`. The pair travels
in `X-Auth-Token` / `X-User-Id`; there is no basic-auth mode.

```
pwsh -File <skill>/scripts/kb.ps1 fetch --kind rocketchat --url https://chat.example \
    --spaces ops,dba-team

pwsh -File <skill>/scripts/kb.ps1 fetch --kind rocketchat --url https://chat.example --list-spaces
```

Without `--spaces` every public channel and every private group the account belongs to is read.
`--list-spaces` prints `<room id>\t#<name>` one per line and exits; `--spaces` takes room ids or
channel names, with or without `#` — ids are case-sensitive, names are not.

A thread becomes an article: the id is the opening message `_id`, the title its first line minus
markup, the body the opening message plus every reply. The messages that started no thread become
one digest per channel and **UTC** day, id `<roomId>-<YYYY-MM-DD>`, with a `Threads` section linking
the threads started that day. The space is `#<channel>`, `source_url` is
`<server>/channel/<name>?msg=<message id>` (`/group/<name>` for a private group), and `source_updated` is the last reply for a thread and
the day for a digest.

`--since YYYY-MM-DD` is an incremental pass: it becomes the history's `oldest` bound, reads only
what was posted since, and never tombstones; an empty window is a success. An empty **full** run is
refused (`rc-empty`) so one wrong selection cannot empty the base, and a full run narrowed to fewer
channels tombstones the articles of the channels that are no longer selected. Failures carry
`rc-auth` (a wrong user id or a revoked token), `rc-http` and `rc-empty`.

Messages keep their markdown; each one is a `### <time> · <author> (@username)` block, and
join/leave/archive events are dropped. Uploaded files and rich attachments are **not** downloaded:
they stay links to the server, so the base holds no chat files and the original is one click away.
One channel is read into memory before its threads and days are written, so a channel of hundreds of
thousands of messages needs memory proportional to it.

### Moving a base to another machine

```pwsh
pwsh -File <skill>/scripts/kb.ps1 pack --out base.zip --meta meta.json
pwsh -File <skill>/scripts/kb.ps1 unpack --archive base.zip --check --json
pwsh -File <skill>/scripts/kb.ps1 --kb <dest> unpack --archive base.zip --json
```

The archive holds the articles, `MANIFEST.jsonl`, `kb.sqlite`, attachments and a
`knowledge-base.json` with the source name, kind, origin (base URL, vault folder or repository, and
a chat source's user id and channels), spaces and schedule. It never holds credentials. Archives with the earlier `confluence-kb.json` /
`dsh-confluence-kb-base` marker still open. `pack --progress` prints `PACK <done>/<total>`.
`unpack --check` validates without writing; a restored base keeps updating from the
same origin with whatever credentials the new machine stores. The settings page does both
(Export base / Import base) and freezes the origin of an imported base — another server or vault is a
new source, not an edit.

Reviewing an article after a check:

- Body edits are lost on the next reimport — record conclusions in frontmatter instead:
  `review_after: 2027-01-01`, `notes: "проверено на pg01 2026-11-20, версия 17.2"`.
- Mark superseded content `status: legacy` and point `superseded_by: <id>` rather than deleting it.

## Limits

- Attachments (diagrams, PDFs, ini files) live in `attachments/<pageId>/` — `attachments/<KEY>/` for
  a Jira issue, `attachments/<note token>/` for an Obsidian note — as files, not as indexed text;
  open them by path when an article references them. A chat import downloads nothing: uploaded files
  and rich attachments stay links to the server.
- A chat channel-day is a UTC day, not the reader's local day; near midnight a message can belong to
  the neighbouring digest.
- One chat channel is read into memory before its articles are written: a very large channel needs
  memory proportional to it, and that is the practical limit of a chat import.
- An Obsidian `[[link]]` that did not resolve to a note in the same import stays exactly as written;
  do not treat it as a link to an article of the base.
- Macros with no exported preview (Jira, drawio source, include) appear as placeholders such as
  `*[Jira macro not exported]*`. Say the data is absent rather than inventing it.
- The search index is derived; `kb.py index` rebuilds it if `kb.sqlite` is missing or stale, and
  an index of layout 3 (before 1.3.0) has no vocabulary, so typo correction is off until a rebuild.
- One `id` is one file. An import deletes a stale twin carrying the same id (the summary counts it
  as `duplicates`) and the index keeps one row per id, warning about leftovers instead of failing.
- Attachment titles are made portable: `image 21:0:24.png` becomes `image 21_0_24.png` both on
  disk and in the link an article carries.
- Pages with an empty body are skipped ("no content") and stay out of the base.
