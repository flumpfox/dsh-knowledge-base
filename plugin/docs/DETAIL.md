# Knowledge base

Builds local knowledge bases for the agent from external knowledge sources and gives it four tools over them. Several sources can be configured, each with its own base. Confluence Server / Data Center — over its REST API or from an HTML export zip on disk — is supported now, and so is Jira Server / Data Center over REST API 2 and a JQL query; Obsidian and other sources are planned. The corpus (markdown articles plus `kb.sqlite`) is produced by `kb.py`; the plugin reads it and drives imports. Both systems produce articles of one shape: a single writer lays down the file, the manifest and the index for either, so the agent's tools never learn the kind of source.

## What the agent gets

| Tool | Purpose |
|---|---|
| `kb_search` | full-text search over titles and bodies, ranked, with a snippet |
| `kb_read` | one article in full, by page id, issue key or title fragment |
| `kb_review` | the queue of articles due for re-verification |
| `kb_status` | article count, spaces, statuses, last ingest, index lag |

Every result carries `updated` (the source page's own last-modified date), `status`
(`current` / `legacy` / `deprecated`) and computed flags such as `review-due` or `8m old`.
Freshness therefore travels with the fact: the agent sees it at the moment of use.
`kb_search` and `kb_read` print `file=` as an **absolute** path. A relative link is resolved by the
app against the session workspace, and the base lives outside it, so the side panel would answer
"file not found"; the absolute path opens the article there, and the tool descriptions and the
skill tell the agent to cite it verbatim as a markdown link. Both also print `source=` — the
address of the original: for Confluence the base URL plus the page id, for Jira the base URL plus
the issue key (`/browse/<KEY>`) (a file source has none). DSH opens chat links where its own
setting says — Settings → General → “Open chat links in”: the in-app sidebar or the default
browser — so the primary source is one click away in whichever place the reader prefers.

## Settings → Knowledge base

The section sits after Plugins. The **source kind** comes first — Confluence or Jira: one base holds
the articles of one system, because a page id and an issue key share one index, one file-name
pattern and one tombstone rule. The kind is frozen as soon as the source has completed an import;
"Clear base" lifts that, exactly as it lifts the frozen base URL — except for a base restored from an
archive, whose kind and URL stay frozen for good.

For Confluence a source is one of two kinds:

- **Connect to a server** — the base URL plus one of two authentication modes:
  - **Personal access token** (`Authorization: Bearer`), for Confluence Data Center
    installations that issue tokens.
  - **User and password** (HTTP Basic), which every Confluence Server accepts.

  "Check connection" signs the request, asks the server who it is, and then lists the
  spaces that identity can read. When the server answers as an anonymous user, the page
  says the credentials were not accepted instead of showing an empty list — a Confluence
  Server that does not support tokens ignores the `Authorization: Bearer` header entirely
  and answers `200` with no spaces, which would otherwise look like an empty wiki. Both
  secrets live in the DSH credential store and are never returned to the page; the token
  and the password reach `kb.py` through the process environment, never the command line.

  The answer to the check — success with the number of spaces and who signed in, or the refusal
  text — is printed right under the button, not in the shared status line at the top. An empty form
  field means "use the stored secret": a saved password never travels back into the field, so the
  check works with an empty one. A disabled button says there what is missing — an address, a token
  or the user and password pair.
- **Export file** — the full path of a zip produced by Confluence → Space → Export → HTML.
  "Check file" validates it through `kb.py inspect`: it must exist, be non-empty, be a real zip,
  and contain page HTML. The page shows the file size, the number of candidate pages, and the
  spaces found in the archive's own `index.html`, so the space picker works the same way in both
  modes. No token is involved and none is requested.

A **Jira** source is always a server connection, with two fields that scope it:

- **JQL** — the conditions, e.g. `project = OPS AND updated >= -90d`. The import supplies its own
  `ORDER BY updated ASC`, so a second pass walks the issues in the same sequence and the progress
  bar only grows; an `ORDER BY` in the typed query is dropped.
- **Projects** — the same filtered list as spaces; ticked projects become `project in (...)`. With
  neither projects nor a JQL the import refuses to start (`error.noScope`), because the query would
  otherwise span the whole Jira. "Every visible project" drops the project restriction while the
  JQL keeps applying. Unticking a project changes the source itself: its articles are tombstoned,
  unlike a Confluence run narrowed to some spaces, whose archive still contains the rest. Adding the
  project back and running a full import restores them.

An issue becomes an article: the header carries key, type, status, priority, assignee, reporter,
labels and last update; then the description, the comments (each with its own date and author) and
a list of attachments. Attachments are downloaded into the base, images in the description point at
the local copies, and links to other issues become local links when those issues are in the same
run's result. The issue key is the article id, the project is the space, and `source_url` is
`<base URL>/browse/<KEY>`. An issue without a description still lands: its key, status and comments
are knowledge.

The space list (for Jira: the project list) has a filter over key and name, "select all filtered",
"clear selection", a selected/total counter, and the selection is saved. "All spaces, including new
ones" imports the whole server; the list stays usable and the note explains that it no longer
limits the run. The list belongs to the source, not to the page: switching sources clears it and
loads it again from that source's own server with that source's own credentials, so space keys from
one wiki never reach another. Changing the kind or the server address clears both the list and the
selection.

The schedule stores two intervals: an incremental pass (only pages and issues changed since the
last success) and a full pass (which also notices deletions). For Jira the incremental pass is the
same JQL plus `updated >= <last success date>`: it reads only the issues that changed and therefore
tombstones nothing. The Host runs them on its own hourly
timer **while the DSH app is running**: no conversation has to be open, but a closed app imports
nothing. With a file source every run re-imports the same path, which suits an export another tool
drops there.

## Moving a base between machines

Three actions work on the base itself, below the source settings:

- **Export base** asks where to save it: a folder — “Browse…” opens the system folder chooser, and a
  typed absolute path works too — and a file name, with `.zip` added when it is missing. An
  existing file is not replaced silently: the page asks with “Replace” and “Cancel”, and only
  “Replace” allows the overwrite — the pack writes a temporary file and renames it, so a failed run
  leaves the old archive untouched. Packing runs in the background: the page shows bytes done of
  total, a bar and a percentage, and “Cancel packing” stops the run and removes the partial file.
  When it finishes the page reports the full path, the article count and the size, and
  “Open folder” reveals that file in the system file manager (Explorer with the archive selected on
  Windows, Finder on macOS, the containing folder on Linux). Only the finished export's own path is
  revealed — the route takes no path from the page — and a file moved away since the run is
  reported instead of opening something else. The archive
  carries the whole corpus — articles, `MANIFEST.jsonl`, `kb.sqlite`, attachments — plus
  `knowledge-base.json` with the source name, kind, **base URL**, spaces, schedule and locale. It
  never contains credentials: they live in the DSH credential store, not in the base. `raw/` (the
  extracted export used as import input) and the v1 `connection.json` are left out; both are
  recreated when needed.
- **Import base** restores such an archive as a new source (`kb.py unpack`), with a fresh id and
  its own directory. Nothing is fetched from Confluence, so it works on a machine that cannot
  reach the server; the credentials still have to be entered there. A later import from the same
  base URL works normally — the engine diffs against the restored manifest, so it continues from
  the state the other machine left.
- **Delete the base files** removes the articles, index and attachments of one source while
  keeping its settings and credentials; the base URL unlocks. Deleting a source removes both the
  source and its files, and works even for the last source: the page then shows an empty state
  with "add source" and "import base".

A base URL is frozen once the source has imported from it: the articles carry that URL in their
front matter, so pointing the source elsewhere would make the local corpus claim a server that
never hosted it. The field is read-only with a hint; the server refuses a changed URL with
`error.baseUrlLocked`. To connect to another server, clear the base or create a new source. A
source restored from an archive is frozen permanently, because its URL is part of the archive.

## Progress and stopping

`kb.py fetch --progress` (and `kb.py import --progress`) prints
`PROGRESS <done>/<total> <space>` on stderr, one line per page; the
Host parses those lines and serves them from `GET /x-knowledge-base/sources/<id>/job` (the legacy `GET …/job` answers for the default source). The page shows pages
done of total, the space being processed, the elapsed time, and a progress bar. "Stop" asks the
engine to stop; the run ends in the `cancelled` state rather than being reported as a failure. Only a
Jira run stops at a page boundary and keeps what it wrote (see "Stages of a long run"): a Confluence
fetch or a file import is ended by the process signal, immediately, and what it had written stays but
its manifest is not written.

The denominator comes from the `totalSize` of the CQL page search. Confluence Server omits that
field on the plain content listing, so a full import counted through `/rest/api/content` alone
would show pages done and no total; the engine asks the search endpoint first and keeps the plain
listing only as a fallback for installations whose search API is restricted. When no endpoint
reports a count, the page shows pages done without a percentage instead of inventing one.

### Stages of a long run

An import has two expensive halves: listing the pages and writing the articles. The counter covers
one of them at a time, so a number alone is not enough — the page prints the stage the engine
announces as `PHASE listing|writing|indexing`: "Listing", "Writing articles", "Building the index".
Without it, a bar that reached 100% and then sat for an hour reads as a hung import, while the
engine is busy downloading attachments and writing files. A Jira run counts both halves; a Confluence
run counts the download, and while its writer works the bar stands still and only the stage label
changes.

Jira lists issues into an intermediate file and writes articles as it goes, so articles appear in
the base during the run instead of after the last network call. "Stop" writes `<base>/.cancel` — a
file, not a signal: Windows has no signal a handler can catch, because `kill` there is
TerminateProcess, and on POSIX a signal can land before the handler is installed and leave the run
looking like a crash. A Jira engine checks the marker at issue boundaries, finishes the current page,
writes the manifest, `INDEX.md` and the index for what is done, removes the marker and exits 3 — the
next run continues from there, and an attachment the base already holds at the same size is not
downloaded again. A second press kills the process at once: on Windows that means no manifest at all,
on POSIX the handler still runs the final write.

## Each run becomes an Automation task record

When an import finishes — success, failure, or stopped — the plugin writes the outcome into the
Automation tasks page: source, target, mode, start time, duration, added / changed / unchanged /
tombstoned / revived / skipped counts, result, and the error when there was one. One record is kept and
updated on later runs; it is created as a one-shot occurrence far in the future and paused
immediately, so it never delivers a message into a conversation. The report itself says it is a
report record rather than a reminder: the import is the plugin's own scheduled work, not a task
waiting to fire.

If the profile has no Automation tasks service, or the service rejects the write, the page says
so and the engine log carries the same statement. Nothing pretends the record exists.

## Several sources, one base each

Every source is one wiki or issue tracker and one knowledge base: its own directory, `kb.sqlite`,
manifest, schedule, import job and Automation task record. An import only ever touches its own base,
so a second source can never tombstone the first one's articles.

One source is the **default**: a session with no other binding searches it. A **workspace** may
instead bind an ordered set of sources, and then every tool call from a session in that workspace
reads exactly those, in that order. `kb_status` lists the configured sources, says which one is
the default and which ones the caller reached.

| Tool | With several sources |
|---|---|
| `kb_search` | searches every source of the caller's set and interleaves the per-source rankings; each hit carries `source` and `sourceName` |
| `kb_read` | finds the article in the first source of the set that has it |
| `kb_review` | one queue across the set, each item labelled with its source |
| `kb_status` | one block per source: articles, spaces, statuses, last ingest, index lag |

The `source` parameter of the three read tools restricts a call to one source id.

A tool call's card header — the only part of a call a person reads — is shown in the language
configured for the source the call targets (English or Russian), the same language the settings
page and the import reports use. The result text stays English, like every other tool result: that
is model-facing data, and translating it would change what the model receives.

Migration is silent: an existing single connection (the old `connection.json`) becomes the
default source and keeps its base directory, so articles, manifest and index stay where they are.

## Requirements

- One knowledge base directory per source (`~/.dsh/kb/<id>`; `$KB_HOME` picks the default base
  for the engine), each containing `kb.sqlite` and the article
  files. Create one with `kb.py import --zip …`, `kb.py fetch --url …` or
  `kb.py fetch --kind jira --url … --jql …`; the page can also do it.
- Python on the machine (the DSH bundled runtime is used when present) and the `kb.py` engine
  from this package's repository, or the installed `knowledge-base` skill.
- Node's built-in `node:sqlite` with FTS5, which this DSH build provides.

## Limitations, stated plainly

- Attachment titles are not always valid file names: `image 21:0:24.png` is legal in Confluence and refused by Windows. Every path component is made portable (forbidden characters become `_`, trailing dots go, reserved device names get a prefix) both when an archive is extracted and when an article links to the attachment, so the link and the file on disk keep the same spelling. Two different titles that sanitize to the same name inside one page would collide.
- The plugin needs the host's tool builder (`@deepseek-ai/dsh-tools`). A bundle linked from a checkout loads it from the running application; if neither copy is reachable, the settings page still opens and the `kb_*` tools stay off, with the reason in the Host log.
- Credentials live in the DSH credential store as one record per source, keyed `knowledge-base-tools/<id>`. The store accepts only `<scope>/<id>`; a malformed key makes the application fail to load its credentials file at startup. An earlier version wrote three-segment keys (`confluence-kb/<id>/basic`) and could crash the app; if that happened, remove the `confluence-kb/…` records from `~/.dsh/.credentials.yaml` and save the credentials again. A source id that is not a valid key segment (for example one starting with a digit) gets a stable hash slot `s-<16 hex>`.
- Nothing here reaches the source live. A page or issue changed after the last import is invisible
  until the next import, and `kb_status` reports a stale index instead of repairing it.
- An incremental pass sees part of the source and therefore never marks articles gone; a full pass,
  or an import whose query no longer matches an article, moves it to `deprecated` with a note.
- The reverse holds too: a page found in the source again leaves the tombstone — the status becomes
  `current`, the importer's note and `deprecated_on` are removed and an author's `notes` stays. That
  repairs bases hit by the 1.0.0 incremental bug, and the report gains a "Restored from tombstones"
  line.
- Jira: an empty query result is an error, not an empty base — otherwise one wrong JQL would
  tombstone every article of the source. An empty incremental window, by contrast, succeeds with
  zeros.
- Search is lexical (FTS5 prefix matching), not semantic: synonyms need a second query.
- Attachments are files on disk, not indexed text; `kb_read` returns the article body only.
- A Jira issue is one article: fields, description and comments as they read at import time. An
  issue without a description still lands, because its key, status and comments are knowledge.
- A cancelled import leaves whatever pages it already wrote; it is not rolled back.
- One failed request does not bring the import down: a truncated response (an antivirus, a proxy), a
  reset connection or a timeout is retried three times, then that attachment is skipped with a log
  line and the article is written without it. The manifest is flushed as the run goes (every 1000
  articles) and always on the way out, including a crash; when there is no manifest at all (the
  process was killed), the rows are recovered from the articles' frontmatter, so the next import
  sees them as `unchanged` instead of new.
- Stopping a Jira run is a marker file the engine checks between issues; stopping a Confluence run
  is one signal to the engine, and the plugin does not wait to confirm the process died. A second
  press always means the signal.
- Imports run one at a time per Host; a second request is refused while one is running.
- The space list is a flat, scrollable list: no virtualisation, and the page keeps it in memory.
- A page id lives in one file. An import removes a stale twin carrying the same id (reported as
  `duplicates` in the run summary), and the index keeps one row per id and warns about leftovers
  rather than failing.
- Pages with an empty body are skipped ("no content"): they stay in the wiki, not in the base.
- The run report names the source and its base; the Automation task record is one per source.
- An exported archive is not encrypted: it holds article text and attachments. It carries no
  credentials, but treat the file as the corpus it is.
- The base URL of an imported base is final; moving it to another server means importing the
  archive as a new source, not editing the old one.
