# Knowledge base

Builds local knowledge bases for the agent from external knowledge sources and gives it four tools over them. Several sources can be configured, each with its own base. Confluence Server / Data Center — over its REST API or from an HTML export zip on disk — is supported, and so are Jira Server / Data Center over REST API 2 and a JQL query, an Obsidian vault as a local folder or a git repository, and Rocket.Chat over REST API v1. The corpus (markdown articles plus `kb.sqlite`) is produced by `kb.py`; the plugin reads it and drives imports. Every source produces articles of one shape: a single writer lays down the file, the manifest and the index for all of them, so the agent's tools never learn the kind of source.

## What the agent gets

| Tool | Purpose |
|---|---|
| `kb_search` | full-text search over titles and bodies, ranked, with a snippet |
| `kb_read` | one article in full, by page id, issue key or title fragment |
| `kb_review` | the queue of articles due for re-verification |
| `kb_status` | article count, spaces, statuses, last ingest, index lag and layout, logged misses |

Every result carries `updated` (the source page's own last-modified date), `status`
(`current` / `legacy` / `deprecated`) and computed flags such as `review-due` or `8m old`.
Freshness therefore travels with the fact: the agent sees it at the moment of use.
`kb_search` and `kb_read` print `file=` as an **absolute** path. A relative link is resolved by the
app against the session workspace, and the base lives outside it, so the side panel would answer
"file not found"; the absolute path opens the article there, and the tool descriptions and the
skill tell the agent to cite it verbatim as a markdown link. Both also print `source=` — the
address of the original: for Confluence the base URL plus the page id, for Jira the base URL plus
the issue key (`/browse/<KEY>`), and for an Obsidian note a `file://` address or the repository's
blob address. DSH opens chat links where its own
setting says — Settings → General → “Open chat links in”: the in-app sidebar or the default
browser — so the primary source is one click away in whichever place the reader prefers.

## How a query is answered

`kb_search` sends every word of the query as a prefix, joined by AND, and ranks with `bm25`
(title weight 8, body 1). That is the `strict` stage: it is literal, and one wrong word — a typo,
an inflection the prefix cannot cover — returns nothing at all.

When the strict stage fills fewer than `limit` hits, the plugin asks the engine for a relaxed
answer (`kb.py search --fuzzy --json --reuse-index`) and appends what it adds:

1. **Correction.** One term at a time is replaced by words one edit away in the index vocabulary
   (a character deleted, inserted, replaced or swapped), the most frequent candidates first.
2. **Dropping.** If no correction lands, one term is dropped and the rest are searched again.

Strict hits always stay first; relaxed ones fill the remaining slots and never displace them. The
result carries a `note` such as `search was relaxed: wiki: corrected "patrny" to "patroni"`, so the
model knows its query was not taken literally and can rephrase.

The correction reads the `vocab` table that `kb.py index` and every import write into the index
(layout version 4). An index built by an older release has no vocabulary: it answers strictly, and
the relaxations start working after the next import or `kb.py index`. The engine call runs with
`--reuse-index`, so a tool call never starts a rebuild of a large base.

Measured on a 1 774-article and a 33 238-article base with one character mistyped in one of three
words, the share of queries whose target article is in the first six hits goes from 5 % (strict) to
88 % and 97 % (relaxed). Synonyms and a query in another language are not covered: that is a
different search, not a relaxation.

An empty answer, and an answer that only a correction produced, is appended to `search-misses.jsonl`
in the knowledge-base home (`~/.dsh/kb`, or `KB_DIR`): one JSON line with the query, the sources, the
number of hits and the time — never article text. The file stays on this machine, rotates to `.old`
at 1 MB, and a failed write never changes the answer; `KB_MISS_LOG=0` turns it off. `kb_status`
counts the entries, and names an index whose layout predates the vocabulary:
`index layout 3: typo correction is off, run kb.py index`.

## Settings → Knowledge base

The section is a Settings entry (order 20). The **source kind** comes first — Confluence, Jira, Obsidian or
Rocket.Chat: one base holds the articles of one system, because a page id, an issue key, a note path
and a chat id share one index, one file-name pattern and one tombstone rule. The kind is frozen as
soon as the source has completed an import; "Clear base" lifts that, exactly as it lifts the frozen
base URL — except for a
base restored from an archive, whose kind and origin stay frozen for good.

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

A server may present an expired or self-signed certificate. The **Ignore TLS certificate errors**
checkbox under the address lets the connection check and the import accept it: the traffic stays
encrypted, but the server is not authenticated, and the page repeats that warning while the box is
ticked. The choice is saved with the source and travels with an exported base, so a restored base
keeps working against the same server.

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

An **Obsidian** source comes in two transports:

- **Local folder** — the folder Obsidian opens as a vault. "Check folder" inspects it through
  `kb.py inspect --vault`: the folder must exist and contain at least one `*.md` note; the page shows
  the note count and the top-level folders. "Browse…" opens the system folder chooser.
- **Git repository** — an HTTP(S) or SSH address, an optional branch or tag (empty means the default
  branch) and an optional subfolder when the vault is not at the repository root. "Check repository"
  runs `git ls-remote` and lists branches and tags; a missing branch, a missing `git` and a refusal by
  the remote are separate errors. A private repository takes either a token or a login
  and password pair (an app password / personal access token works as the password), stored in the
  DSH credential store like a Confluence secret; it reaches `git` through the environment and never
  appears in the address, the process list or an error message. The pair wins when both are saved.
  “Save credentials” stores only the secret and does not save the source: a vault path, repository
  address, branch or subfolder you typed is kept by “Save settings” or by starting an import.
  An SSH address uses the machine's own SSH key instead. Plain HTTP is accepted for an internal
  server but sends those credentials unencrypted, and the page warns about it. The repository is not re-cloned on
  every run: the base keeps a shallow mirror in `raw/git` and fetches the same ref, so a force-push
  is picked up and removed files disappear.

A note becomes an article: the **vault-relative path without `.md`** is the id, a **top-level folder**
is the space, and notes at the vault root belong to a space named after the vault. A frontmatter
`title` wins over the first heading, which wins over the file name; `updated` (or `modified`/`date`)
becomes `source_updated`, and `tags` become the article's tags. A first heading that repeats the title
is not duplicated. `[[wikilinks]]`, `[[note|alias]]`, `[[note#heading]]`, `![[file.png]]` and
relative markdown links are resolved to articles of the same run, embedded files are copied into
`attachments/<article token>/`, and links inside fenced blocks and inline code are left alone. A link
to a note outside the selected folders, a missing note or an ambiguous same-name note stays exactly as
written — the import never invents a destination. `.obsidian`, `.trash`, `.git`, `.stfolder` and
dot-entries are not articles; a note larger than 8 MB is reported and skipped.

A **Rocket.Chat** source is always a server connection, with one transport — no file/folder choice and
no bearer/basic choice:

- **Base URL** — the server address, e.g. `https://chat.example.local`.
- **User ID** — the id of the account that owns the token, not its login name (Rocket.Chat shows it
  under Administration → Users). It is public registry data, not a secret, and is saved with the
  source.
- **Personal access token** — created under Administration → My account → Personal Access Tokens,
  stored in the DSH credential store with Save and Delete buttons like any other source secret, and
  never returned to the page.

"Check connection" calls `/api/v1/me` to learn who signed in and then lists the channels the account
can read — every public channel and every private group it is a member of — with their message
counts. A rejected token pair is reported as a refusal, not as zero channels: Rocket.Chat answers a
bad pair with `401`, and there is no anonymous answer that could be mistaken for an empty server. The
channel picker is the same list as the space picker — filter, "select all filtered", "clear
selection", the selected/total counter — plus "All visible channels, including new ones", and the
selection is saved as room ids, so renaming a channel cannot silently repoint it at another room.

A thread becomes an article: the id is the opening message `_id`, the title its first line minus
markup, and the body the opening message plus every reply, each a `### <time> · <author>
(@username)` block. The messages that started no thread become one article per channel and UTC day,
id `<roomId>-<YYYY-MM-DD>`, title `<channel> <date>`, with the threads started that day linked under
`Threads` rather than copied into it. Space is `#<channel>`, `source_url` is
`<server>/channel/<name>?msg=<message id>` (`/group/<name>` for a private group), and
`source_updated` is the last reply for a thread and the day for a digest. Uploaded files and rich attachments are not downloaded — they stay links to the
server — and system messages (join, leave, archive, the other room events) are skipped.

Both import buttons exist for a chat source: the incremental one sends `--since` = the date of the
last successful import, and a full one re-reads the selected history. The kind and the base URL
freeze once the base holds articles, exactly as for the other server sources: clear the base — or
create a new source — to change them. The Automation task record names the kind "Rocket.Chat", and an
exported base carried elsewhere keeps its type, base URL, user id and selected channels. The errors
the page localizes are `error.rcMissing` (no user id or token saved), `error.rcUserMissing` (the user
id field is empty), `error.rcNoChannels` (no channel selected), and the engine's own `error.rcAuth`,
`error.rcHttp` and `error.rcEmpty`.

The space list (for Jira: the project list; for an Obsidian folder: its top-level folders; for
Rocket.Chat: the channel list) has a filter over key and name, "select all filtered", "clear
selection", a selected/total counter, and the selection is saved. "All spaces, including new ones" imports the
whole server or vault; the list stays usable and the note explains that it no longer limits the run. The list belongs to the source, not to
the page: switching sources clears it and loads it again from that source's own server or folder, so
space keys from one wiki never reach another. Changing the kind or the server address clears both the
list and the selection. A git repository is imported whole: its folders are known only after a clone,
which is the import itself; use the optional subfolder field to narrow it.

The schedule stores two intervals: an incremental pass (only pages, issues and messages changed since
the last success) and a full pass (which also notices deletions). For Jira the incremental pass is the
same JQL plus `updated >= <last success date>`: it reads only the issues that changed and therefore
tombstones nothing. For Rocket.Chat the incremental pass sends `--since <last success date>`, which
becomes the history's `oldest` bound: it reads only what was posted since and tombstones nothing,
while a full pass re-reads the selected history and tombstones the articles of channels no longer
selected. An empty incremental window is a success with zeros; an empty full run is refused as
`rc-empty`. The Host runs them on its own hourly timer **while the DSH app is running**: no conversation has to be open, but a closed app imports
nothing. With a file source every run re-imports the same path, which suits an export another tool
drops there. An Obsidian folder or repository works the same way: one interval, a whole-source pass,
and the diff decides what actually changed. The schedule control labels it "Import every, days" and
does not show the incremental/full pair, which has no meaning for a source that is always read whole.

## Moving a base between machines

Three actions work on the base itself, below the source settings:

- **Export base** asks where to save it: a folder — “Browse…” opens the system folder chooser, and a
  typed absolute path works too — and a file name, with `.zip` added when it is missing. An
  existing file is not replaced silently: the page asks with “Replace” and “Cancel”, and only
  “Replace” allows the overwrite — the pack writes a temporary file and renames it, so a failed run
  leaves the old archive untouched. Packing runs in the background: the page shows bytes done of
  total, a bar and a percentage, and “Cancel packing” stops the run, removes the partial temporary
  file and keeps the previous archive in place. A pack that finishes just as the stop arrives is
  reported as done, not cancelled.
  When it finishes the page reports the full path, the article count and the size, and
  “Open folder” reveals that file in the system file manager (Explorer with the archive selected on
  Windows, Finder on macOS, the containing folder on Linux). Only the finished export's own path is
  revealed — the route takes no path from the page — and a file moved away since the run is
  reported instead of opening something else. The archive
  carries the whole corpus — articles, `MANIFEST.jsonl`, `kb.sqlite`, attachments — plus
  `knowledge-base.json` with the source name, kind, origin (base URL, vault folder or repository,
  and for a chat source its user id and selected channels), spaces, schedule and locale. It
  never contains credentials: they live in the DSH credential store, not in the base. `raw/` (the
  extracted export used as import input) and the v1 `connection.json` are left out; both are
  recreated when needed.
- **Import base** restores such an archive as a new source (`kb.py unpack`), with a fresh id and
  its own directory. Nothing is fetched from the source, so it works on a machine that
  cannot reach the server; the credentials still have to be entered there. A later import from the
  same origin works normally — the engine diffs against the restored manifest, so it continues from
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
An Obsidian folder or repository follows the same rule with `error.locationLocked`. A Rocket.Chat
base URL freezes the same way, and so does the kind, so moving the source to another chat server
means clearing the base or creating a new source.

## Progress and stopping

`kb.py fetch --progress` (and `kb.py import --progress`) prints
`PROGRESS <done>/<total> <space>` on stderr, one line per page; the
Host parses those lines and serves them from `GET /x-knowledge-base/sources/<id>/job` (the legacy `GET …/job` answers for the default source). The page shows pages
done of total, the space being processed, the elapsed time, and a progress bar. "Stop" asks the
engine to stop; the run ends in the `cancelled` state rather than being reported as a failure. A
Jira, Obsidian or Rocket.Chat run stops at a page boundary and keeps what it wrote (see "Stages of a
long run"): a Confluence fetch or a file import is ended by the process signal, immediately, and what
it had written stays but its manifest is not written.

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
import and an Obsidian vault count the reading half, and while the writer works the bar stands still
and only the stage label changes. A Rocket.Chat run counts the messages of the selected channels,
channel by channel; the counter is approximate on a chat day, because a hidden reply counted in the
room's `msgs` is read through the thread endpoint.

Jira lists issues into an intermediate file and writes articles as it goes, so articles appear in
the base during the run instead of after the last network call. A Rocket.Chat run reads one channel
into memory and then writes its threads and days, so those articles appear when that channel is done.
An Obsidian run reads the notes,
then writes them one by one; the stop marker is checked between notes while reading and between
pages while writing. "Stop" writes `<base>/.cancel` — a file, not a signal: Windows has no signal a
handler can catch, because `kill` there is TerminateProcess, and on POSIX a signal can land before
the handler is installed and leave the run looking like a crash. A Jira engine checks the marker at
issue boundaries, an Obsidian engine at note and page boundaries, and a Rocket.Chat engine between
messages and channels; each finishes the current page,
write the manifest, `INDEX.md` and the index for what is done, remove the marker and exit 3 — the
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

Every source is one wiki, issue tracker or chat server and one knowledge base: its own directory,
`kb.sqlite`, manifest, schedule, import job and Automation task record. An import only ever touches
its own base, so a second source can never tombstone the first one's articles.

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

- DSH Desktop `0.4.0-rc.1` (the plugin declares `engines.dsh` `^0.4.0-rc.1`) and Node `24.22.3`
  or newer.
- One knowledge base directory per source (`~/.dsh/kb/<id>`; `$KB_HOME` picks the default base
  for the engine), each containing `kb.sqlite` and the article
  files. Create one with `kb.py import --zip …`, `kb.py fetch --url …`,
  `kb.py fetch --kind jira --url … --jql …`, `kb.py import --kind obsidian --vault …`,
  `kb.py fetch --kind obsidian --url <git address>` or
  `kb.py fetch --kind rocketchat --url … --user … --spaces …`; the page can also do it.
- Python on the machine (the DSH bundled runtime is used when present) and the `kb.py` engine
  from this package's repository, or the installed `knowledge-base` skill.
- `git` on `PATH` only for an Obsidian repository source; a local vault folder needs nothing extra.
- Node's built-in `node:sqlite` with FTS5, which this DSH build provides.

## Limitations, stated plainly

- Attachment titles are not always valid file names: `image 21:0:24.png` is legal in Confluence and refused by Windows. Every path component is made portable (forbidden characters become `_`, trailing dots go, reserved device names get a prefix) both when an archive is extracted and when an article links to the attachment, so the link and the file on disk keep the same spelling. Two different titles that sanitize to the same name inside one page would collide.
- The plugin needs the host's tool builder (`@deepseek-ai/dsh-tools`). A bundle linked from a checkout loads it from the running application; if neither copy is reachable, the settings page still opens and the `kb_*` tools stay off, with the reason in the Host log.
- Credentials live in the DSH credential store as one record per source, keyed `knowledge-base-tools/<id>`. The store accepts only `<scope>/<id>`; a malformed key makes the application fail to load its credentials file at startup. An earlier version wrote three-segment keys (`confluence-kb/<id>/basic`) and could crash the app; if that happened, remove the `confluence-kb/…` records from `~/.dsh/.credentials.yaml` and save the credentials again. A source id that is not a valid key segment (for example one starting with a digit) gets a stable hash slot `s-<16 hex>`.
- Nothing here reaches the source live. A page, issue, note or chat message changed after the last
  import is invisible until the next import, and `kb_status` reports a stale index instead of
  repairing it.
- An incremental pass sees part of the source and therefore never marks articles gone; a full pass,
  or an import whose query no longer matches an article, moves it to `deprecated` with a note.
- The reverse holds too: a page found in the source again leaves the tombstone — the status becomes
  `current`, the importer's note and `deprecated_on` are removed and an author's `notes` stays. That
  repairs bases hit by the 1.0.0 incremental bug, and the report gains a "Restored from tombstones"
  line.
- Jira: an empty query result is an error, not an empty base — otherwise one wrong JQL would
  tombstone every article of the source. An empty incremental window, by contrast, succeeds with
  zeros.
- A Rocket.Chat import downloads nothing: uploaded files and rich attachments stay links to the
  server, so a chat base holds no files and an offline reader cannot open them. A channel-day is a
  UTC day, so a message near midnight can belong to the neighbouring digest. One channel is read
  into memory before its threads and days are written, so a channel of hundreds of thousands of
  messages needs memory proportional to it. A server that rate-limits the API is read at its
  pace: the run waits out the delay a `429` names, so a large first import can take minutes
  while the job log shows the waits.
- A full Rocket.Chat run narrowed to fewer channels tombstones the articles of the channels no
  longer selected; the next full run with them ticked restores them. A thread whose opening message
  is outside an incremental window is fetched separately, so the window costs one request per such
  thread.
- Search is lexical (FTS5 prefix matching) with a relaxation for a mistyped or inflected term, not
  semantic: synonyms and another language need a second query.
- Attachments are files on disk, not indexed text; `kb_read` returns the article body only.
- An Obsidian source is read whole on every run: a folder from disk, a repository from its shallow
  mirror. The first import downloads depth 1 of one branch; later runs fetch the same ref. A huge
  history is never downloaded, but a repository with a very large working tree is still read fully.
- Obsidian-specific features without a markdown meaning (Dataview, Templater, block references) are
  preserved as text; a `[[link]]` that does not resolve to a note in the same run stays as written.
- The location of an Obsidian source is frozen once the base holds articles, and permanently for an
  imported base. To import another vault, create another source.
- A vault folder and an export file must be absolute paths; the page refuses a relative one, which
  would otherwise resolve against the DSH application directory.
- Renaming or moving a note changes its id (the vault-relative path): the old article is tombstoned
  and hand-maintained frontmatter (`owner`, `notes`, `review_after`, `pin`) is not carried to the new
  article. Rename before the first import, or move the article's frontmatter by hand afterwards.
- A note larger than 8 MB is reported in the skipped list and not written: a file that size is not a
  note, and the article would not be readable.
- A Jira issue is one article: fields, description and comments as they read at import time. An
  issue without a description still lands, because its key, status and comments are knowledge.
- A cancelled import leaves whatever pages it already wrote; it is not rolled back.
- One failed request does not bring the import down: a truncated response (an antivirus, a proxy), a
  reset connection or a timeout is retried three times, then that attachment is skipped with a log
  line and the article is written without it. The manifest is flushed as the run goes (every 1000
  articles) and always on the way out, including a crash; when there is no manifest at all (the
  process was killed), the rows are recovered from the articles' frontmatter, so the next import
  sees them as `unchanged` instead of new.
- Stopping a Jira, Obsidian or Rocket.Chat run is a marker file the engine checks between pages;
  stopping a Confluence run is one signal to the engine, and the plugin does not wait to confirm the
  process died. A second press always means the signal.
- Imports run one at a time per source; a second request for the same source is refused while it
  runs, and another source can import in parallel.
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
