# Changelog

Public releases start here. Earlier 2.x iterations were private pre-public builds and are not part
of this history (their notes live in the private repository).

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
