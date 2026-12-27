# Changelog

Public releases start here. Earlier 2.x iterations were private pre-public builds and are not part
of this history (their notes live in the private repository).

## 1.5.0 — 2026-12-27

### Changed

- **DSH 0.4.0-rc.1 support.** The plugin now requires DSH `^0.4.0-rc.1` and Node `>=24.22.3`.
  A workspace's directory is read from its default environment
  (`workspaceRegistry.environments.mainDirectory`), because `Workspace.path` was removed in
  DSH 0.4.0-alpha.1.

## 1.4.2 — 2026-11-30

### Fixed

- **A rate-limited Rocket.Chat no longer fails the import.** A `429` from the API used to end the
  run with `rc-http` after three quick retries, even though the server had named its own wait ("you
  must wait 56 seconds"). The reader now waits exactly the delay a `429` asks for, reads it from the
  body or `Retry-After`, retries the request (up to five waits for one request), and afterwards keeps
  a spacing of that delay divided by eight, so a long channel is read at the server's pace. The waits
  are printed as `rate limited: waiting N s` and summed up at the end; a persistent refusal names the
  account's rate limit and suggests fewer channels or an incremental pass. Requests are also spaced
  0.2 s apart by default.
- **A selected channel the account cannot see is named.** A saved room id that is no longer visible
  (a channel left, a room deleted) used to disappear silently, which turned "five channels selected"
  into "channels: 4" with no explanation. The run now prints which ids or names were not visible and
  imports the rest.
- **`429` handling in the shared HTTP layer.** The engine no longer retries a `429` with 1 s and 2 s
  sleeps behind the caller's back; it reports the status and the `Retry-After` header, and each
  reader decides. Confluence and Jira keep their retry behaviour.

- **A chat hit links to its message, not to a wiki page.** `kb_search` built the `source=` address of
  every hit from the article id and the base URL, which for Rocket.Chat produced a Confluence
  `viewpage.action?pageId=…` link. A hit now takes the `source_url` its article carries in
  frontmatter — the same value `kb_read` prints — and a chat article without one yields no link
  instead of an invented address.

### Tests

- A mock that answers the first history requests with `429` (wait 1 s, `Retry-After`), proving the
  import waits, retries and finishes with all seven articles; a selection with one invisible channel,
  proving the warning names it and the visible part imports.

## 1.4.1 — 2026-11-30

### Added

- **A per-source TLS switch.** A server whose certificate had expired or was self-signed made every
  REST source unusable: the check failed with a generic "cannot reach", and the import died with it.
  A server source now has an **Ignore TLS certificate errors** checkbox; the connection check and the
  import follow the same choice, and the page warns while it is on. The flag is saved with the source
  and travels in an exported base, so a restored base keeps working against the same server.
- **`--insecure` now names itself.** A rejected certificate used to surface as "cannot reach …
  CERTIFICATE_VERIFY_FAILED" after three retries; the engine reports it as a rejected TLS
  certificate, says that `--insecure` accepts it, and does not retry. It covers Confluence, Jira and
  Rocket.Chat alike.

### Changed

- A source from an earlier release reads as verification on: the field is absent, and absent means
  off.

### Tests

- A self-signed certificate generated at run time (openssl) proves both directions: without the
  switch the check is refused, with it the channel list and an import work — in the engine suite and
  through the Host routes.

## 1.4.0 — 2026-11-30

### Added

- **Rocket.Chat as a fourth source kind.** `kb.py fetch --kind rocketchat --url URL --user <user id>
  --token <personal access token>` reads a Rocket.Chat server over REST API v1: every public channel
  (`/api/v1/channels.list`) and every private group the account is a member of
  (`/api/v1/groups.list`). The token pair travels in `X-Auth-Token` and `X-User-Id`; the token may
  also come from `ROCKETCHAT_TOKEN` and the user id from `ROCKETCHAT_USER_ID`, and there is no
  basic-auth mode. `--spaces` takes room ids or channel names, with or without `#` (ids are
  case-sensitive, names are not), and `--list-spaces` prints `<room id>\t#<name>` and exits.
- **A thread is an article, and so is a channel-day.** A thread keeps its opening message `_id` as
  the id, the first line of that message as the title, and the opening message plus every reply as
  the body; replies hidden from the channel history are read through
  `/api/v1/chat.getThreadMessages`, and a thread whose opening message fell outside an incremental
  window is recovered with `/api/v1/chat.getMessage`. The messages that started no thread become one
  digest per channel and UTC day, id `<roomId>-<YYYY-MM-DD>`, title `<channel> <date>`, with the
  threads started that day linked under a `Threads` section. Space is `#<channel>`, `source_url` is
  `<server>/channel/<name>?msg=<message id>` (`/group/<name>` for a private group), and `source_updated` is the last reply for a thread and
  the day for a digest. Messages keep their markdown and each one is a
  `### <time> · <author> (@username)` block; system messages are skipped, and uploaded files and
  rich attachments become links to the server — nothing is downloaded.
- **An incremental chat pass.** `--since YYYY-MM-DD` becomes the history `oldest` bound
  (`<date>T00:00:00.000Z`, inclusive): a partial run never tombstones and an empty incremental
  window succeeds with zeros, while an empty full run is refused as `rc-empty`, and a full run over
  a narrowed channel selection tombstones the articles of the channels no longer selected. The
  engine's codes are `rc-auth` (401/403), `rc-http` and `rc-empty`, and no `raw/` cache is kept —
  pages go straight into the base.
- **The settings page gained the kind.** Rocket.Chat has one transport and one auth mode: a base
  URL, a user id (public registry data, not a secret) and a personal access token in the DSH
  credential store with Save and Delete buttons. "Check connection" calls `/api/v1/me` and lists the
  channels with their message counts, reporting a rejected token pair as a refusal rather than zero
  channels. The channel picker is the space picker — filter, select all filtered, clear selection,
  "All visible channels, including new ones" — and the selection is saved as room ids. Both import
  modes exist for a chat source: the incremental one sends `--since` = the date of the last
  successful import. The localized errors are `error.rcMissing`, `error.rcUserMissing`,
  `error.rcNoChannels`, `error.rcAuth`, `error.rcHttp` and `error.rcEmpty`; the Automation task
  record names the kind "Rocket.Chat", and a portable archive carries the type, base URL, user id and
  selected channels.
- **Tests.** A mock Rocket.Chat server (`engine/tests/mock_rocketchat.py`) with a public channel, a
  private group, a hidden thread reply, a file upload and a system message; engine cases for threads
  and digests, `--list-spaces`, `--spaces` by name, an incremental and an empty incremental window, a
  narrowed selection, a rejected token and a missing user id; plugin route and registry cases for the
  kind, the user id, the channel list, the import job and the frozen kind.

## 1.3.0 — 2026-11-29

### Added

- **A search that forgives a typo or an unexpected word form.** A query still starts as a literal AND
  of prefix terms; when that fills fewer hits than asked for, the engine replaces one term with the
  nearest word in the index (one edit away, the most frequent first) and, if that finds nothing, drops
  one term. Strict hits keep their order, relaxed ones fill the rest, and the answer carries a note
  naming what was corrected. On the project's test bases this moved the target article into the first
  six hits for 88 % and 97 % of queries built from real articles with one mistyped character, against
  5 % before; `engine/tests/fuzzy_bench.py` holds the procedure and the numbers.
- **A term vocabulary in the index** (`vocab(term, freq)`), built in one pass with the FTS table: about
  5 MB, +1.8 %, on a 33 000-article base, and a correction costs five indexed lookups instead of a
  pass over 245 000 terms.
- **`kb_status` reports the index layout and the logged search misses.**
- **A local record of searches that found nothing.** An empty answer, and an answer that only a
  correction rescued, is appended to `search-misses.jsonl` next to the registry: one JSON line with
  the query, the sources, the hit count and the time, never article text. It rotates at 1 MB, and
  `KB_MISS_LOG=0` turns it off.
- **`kb.py search --fuzzy --json --reuse-index`**, the shape the plugin uses for a relaxed answer.

### Changed

- **The index layout is 4.** An index built by 1.2.x carries no vocabulary, so search answers strictly
  there until the base is rebuilt by the next import or `kb.py index`, and `kb_status` says so. The
  index is derived, so nothing else migrates — see [docs/UPGRADING.md](docs/UPGRADING.md).
- `kb.py search` prints a `note:` line when the answer was relaxed.
- The plugin asks the engine only when the strict answer is thin, and appends the relaxed hits after
  the strict ones instead of re-ranking them.

## 1.2.1 — 2026-11-29

### Fixed

- **The preview diagram shows Obsidian as a supported source.** The image still labelled it
  "planned" and the footer said "Jira and Obsidian planned". Only `plugin/docs/preview.svg`
  changed: the engine, the settings page and the base format are identical to 1.2.0.

## 1.2.0 — 2026-11-29

### Added

- **Obsidian as a third source kind.** A vault is read as a folder of markdown notes: the note's
  vault-relative path (without `.md`) is the article id, a top-level folder is the space, and the
  root notes belong to a space named after the vault. Frontmatter `title`, `updated` (or
  `modified`/`date`) and `tags` are honoured; a repeated first heading is not duplicated.
  `[[wikilinks]]`, `[[note|alias]]`, `[[note#heading]]`, `![[file.png]]` and relative markdown
  links are resolved to articles of the same base, embedded files are copied into
  `attachments/<token>/`, and links inside fenced blocks and inline code are left alone. `.obsidian`,
  `.trash`, `.git` and dot-entries are not articles.
- **A vault may be a local folder or a git repository.** `kb.py import --kind obsidian --vault DIR`
  reads a folder; `kb.py fetch --kind obsidian --url GIT_URL [--ref main] [--path notes]` keeps a
  shallow mirror in `<base>/raw/git` and re-reads it on every run, so a force-push is picked up and
  removed files disappear. `git` is needed only for the repository mode; HTTP(S) and SSH addresses
  both work, and a plain `http://` address is accepted for an internal server with a warning that its
  credentials travel unencrypted. A token, or a login and password pair, for a private repository
  travels through the environment, never through a command line or the URL. Both modes share one
  credential record per source, like Confluence.
- `kb.py inspect --vault DIR` and `--git URL [--ref]`: check a vault or a repository without a
  base — notes and folders, branches and tags, a missing ref, missing git, authentication failure.
- The settings page gains the kind, the folder picker, the repository fields (address, branch, sub
  folder, token or login and password), and per-kind check/import labels. The location of a base that already
  holds articles is read-only, like a Confluence base URL, and unlocks when the base is cleared;
  an imported base keeps its origin for good.
- Obsidian sources are scheduled like a file source: a due run re-reads the whole source, and the
  diff decides what actually changed.

### Fixed

- **Saving a token or a password no longer resets the form.** “Save credentials” reloaded the whole
  source from the registry, so a kind, repository address or vault path the user had just typed was
  replaced by the saved defaults — most visibly on a fresh source, which jumped back to Confluence.
  It now updates only the credential flags and leaves unsaved edits alone.
- **Block lists in YAML frontmatter are read.** `tags:` followed by `  - one` lines used to parse
  as an empty scalar, so every tag written that way was lost.
- **A note consisting only of its title heading is not empty.** The duplicate-heading cleanup
  removed the whole body of a one-line note, and the writer then skipped it as "empty after
  render"; the heading is kept when nothing else is left.
- **The import report names the vault or repository** through the source's target instead of an
  empty dash for a source with no base URL.
- **Deleting a base no longer fails on POSIX.** The cleanup replaced a directory's mode with
  write-only before removing it, which left the directory untraversable; it now adds write
  permission to the existing mode. On Windows the read-only git objects are still cleared.
- **The schedule editor now saves.** The page sent `incrementalDays`/`fullDays` at the top level
  while `POST /sources/:id` read only `schedule`, so a changed interval silently reverted. The page
  now sends `schedule`, and the route accepts both shapes.
- **A cancelled export no longer deletes the archive it was replacing.** Only the engine's temporary
  file is removed; a pack that finished before the stop landed is reported as done.
- **Two simultaneous import requests start one engine.** A per-source claim covers the credential
  and identity checks, so a second request cannot spawn a writer against the same manifest and index.
- **The page refreshes a source after its run.** Counts, the last-run panel and the locked fields were
  stale until a reload, so Export and Clear stayed disabled after the first import.
- **Git transport helpers are refused.** `ext::…` and `fd::…` execute the command they name; the
  Host and the engine now reject them as a repository address, including an address restored from an
  archive.
- **An ambient git credential is not forwarded by “Check repository”.** The Host strips
  `OBSIDIAN_GIT_*`, `CONFLUENCE_*` and `JIRA_*` from its own environment before adding the
  credentials this source resolved.
- **Deleting a source removes the files before the registry row** and reports a locked folder instead
  of leaving an orphan base that a later source with the same id would inherit.
- **A vault folder named `raw` or `attachments` is namespaced**, and article scanning compares paths
  inside the base, so such articles are indexed and exported.
- **One unreadable embedded file no longer aborts an Obsidian import**, and `--dry-run` copies no
  attachments. A relative vault or export path is refused by the Host instead of resolving against
  the application directory.

### Known limitations

- Renaming or moving an Obsidian note changes its id (the vault-relative path): the old article is
  tombstoned and its hand-maintained frontmatter is not carried to the new one.

## 1.1.0 — 2026-11-29

### Added

- **Jira Server / Data Center as a second source kind.** A source reads one JQL query, or a set of
  projects; an issue becomes an article: key, type, status, priority, assignee, reporter, labels,
  description, comments, attachments. Attachments are downloaded into the base and links to other
  issues become local links when those issues are in the same run's result. The issue key is the article id, the project is the space, and
  `source_url` is `<base URL>/browse/<KEY>`. The agent keeps the same four tools and the same
  provenance, without knowing the kind of source.
- A source-kind choice in the settings page; the kind is frozen once a source has imported and is
  released together with the base — except for a base restored from an archive, which keeps its kind
  and URL for good.
- `kb.py fetch --kind jira --url … [--jql …] [--spaces KEY,…] [--since …]`, a REST API 2 mock and
  end-to-end engine tests (`engine/tests/mock_jira.py`).
- `npm run check-skill` — compares the installed skill copy with this checkout: the plugin runs that
  copy, and after an engine change it stays old until someone syncs it. `--sync` repairs it,
  `--skill-dir` checks another directory, and a machine without the skill (CI) is not a failure.

### Fixed

- **An incremental pass no longer tombstones articles.** It saw only what changed while the diff ran
  against the whole base: the first scheduled run marked nearly everything `deprecated` and hid it
  from search. A partial pass now says so and leaves the rest alone.
- An empty incremental window is a success with zeros, not "no pages found in archive".
- Jira: an empty query result is an error rather than a reason to empty the base; an empty
  incremental window is a success.
- **Articles that are still in the source come back from the tombstone.** A 1.0.0 incremental
  pass could mark everything it did not ask for as `deprecated`, and nothing brought those
  articles back. A page found in the source is `current` again, its tombstone date and the
  importer's own note are removed (an author's `notes` is left alone), and the report gains a
  "Restored from tombstones" line. A full import is enough.
- **A truncated download no longer kills an import.** `IncompleteRead` from an antivirus or a proxy
  escaped every handler in `_http` and ended a run after 25 344 written articles. A cut response, a
  reset connection and a timeout are now network failures: three attempts, then that attachment is
  skipped with a log line and the article is written without it.
- **The manifest no longer disappears with a crash.** It is flushed as the run goes (every 1000
  articles) and always on the way out, exceptions included; when there is no manifest at all (the
  process was killed), the rows are recovered from the articles' frontmatter, so the next import sees
  them as `unchanged` instead of rewriting 25 000 files.
- **A long import no longer looks hung.** A run has two expensive halves — listing the pages and
  writing the articles — and the counter covered only the first: the bar reached 100% and then sat
  for an hour while the engine downloaded attachments and wrote files. The engine now announces its
  stage as `PHASE listing|writing|indexing`, and the page shows it next to the bar. A Jira run
  counts both halves; a Confluence run counts the download, and while its writer works the bar stands
  still and only the label changes. Jira spools the listing to a file on disk and writes articles as it
  goes, so memory does not grow with the source, articles appear during the run, and "Stop" finishes
  the current page, writes the manifest and the index and leaves the base consistent. The stop is
  requested through a marker file, because Windows has no signal a handler can catch — `kill` there
  is TerminateProcess, which is what used to lose the whole progress; a second press kills the
  process at once. Only the Jira path reads the marker: a Confluence import is still ended by the
  signal, immediately. An attachment the base already holds at the same size is not downloaded again.
- **An unscoped query is no longer refused by a real Jira.** The default was the relative period
  `created >= -36500d`, and Jira's period parser takes at most four digits: it answered `Date value
  '-36500d' for field 'created' is invalid`. The default is now the literal date
  `created >= "1970-01-01"`, which has no digit limit and covers every issue. The mock repeats Jira's
  limit, so that value is caught by a test instead of by a live server.
- **A query Jira refuses is reported as the query.** A `400` from `/search` now prints the
  `errorMessages` sentence ("Jira refused the query: …") instead of the whole JSON with the URL and
  field list.
- **"Check connection" with saved credentials no longer asks to save them again.** The page sent its
  form state as it stands, and a stored password is never part of that state — so the field arrived
  empty; the Host then read an empty string as "nothing is saved" (`??` instead of `||`). An empty
  field now means "use the stored secret", and the client stops sending empty values at all.
- **The connection answer sits next to the button.** The message (refusal or success) used to go to
  the shared status line at the top of the page, far from the button that was pressed; it is printed
  right below it now, and a disabled button says there what is missing — an address, a token or the
  user and password pair.
- **The space list no longer travels between sources.** It was filled only by "Check connection" and
  stayed on screen when another source was selected, so a Jira server could sit next to Confluence
  spaces, and that selection could be saved. The list now belongs to the source: switching clears it
  and loads it from that source's own server with its own credentials, and changing the kind or the
  server address clears both the list and the selection.

## 1.0.0 — 2026-11-19

First public release: the plugin is now **dsh-knowledge-base**.

### Added

- Local knowledge bases for the agent built from external sources. Confluence Server / Data
  Center is supported now — over its REST API (a personal access token or user and password) or
  from an HTML export zip; Jira, Obsidian and other sources are planned.
- Several sources, each with its own base, its own schedule and its own import job. One source is
  the default; a workspace may bind an ordered set of sources instead.
- Four tools — `kb_search`, `kb_read`, `kb_review`, `kb_status` — with provenance on every
  result: the article's last-modified date, status and review flags travel with the fact.
- Settings → Knowledge base: a source list where the first source is created with a name and an
  id of your choice, a connection test, a space picker, the schedule, live progress with Stop,
  the last run, and workspace sets.
- Portable base archives: export asks for a folder and a file name, shows byte progress, can be
  cancelled, offers “Open folder”, and asks before replacing an existing file. The archive
  carries the base URL but never credentials; import it on another machine and keep updating it
  from the same server with new credentials.
- A source's base URL becomes read-only once it has imported from it; deleting the base files
  unlocks it, deleting a source removes its files too.
- An honest record per run in the Automation tasks page: a report, not a reminder.
- Bilingual UI (ru/en); tool card titles follow the language of the source they target.
- Cross-platform tooling: `npm test`, `npm run pack`, `tools/check-secrets.mjs`, and a Python
  launcher for the skill that works on Windows, macOS and Linux.

### Changed

- The package is `@flumpfox/dsh-knowledge-base` (previously a local-only name); routes moved to
  `/x-knowledge-base`, the credential scope to `knowledge-base-tools`, the registry to
  `knowledge-sources.json`, sources to `~/.dsh/kb/<id>`, and the skill to `knowledge-base`.
- The engine resolves the default base from the registry when `--kb` is omitted, and
  `kb.py --version` reports its version.
- Portable archives are written as `knowledge-base.json` with `"format": "dsh-knowledge-base-base"`;
  archives with the earlier `confluence-kb.json` / `dsh-confluence-kb-base` marker still open.

### Upgrade

- From a pre-public 2.x build: no automatic migration. See `docs/UPGRADING.md` — rename the base
  directory, recreate the source, re-enter the credentials.
