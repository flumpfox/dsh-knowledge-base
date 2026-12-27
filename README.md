# dsh-knowledge-base

Local knowledge bases for the DSH agent, built from external sources. Four kinds of source are
supported: **Confluence Server / Data Center** — over its REST API or from an HTML export zip —
**Jira Server / Data Center** over REST API 2 and a JQL query, an **Obsidian vault** — a local folder
or a git repository, with frontmatter, `[[wikilinks]]` and attachments — and a **Rocket.Chat** server
over REST API v1, where a thread becomes an article and the messages that started no thread become a
digest per channel and day.

![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)
![Version](https://img.shields.io/badge/version-1.5.0-blue.svg)
![DSH](https://img.shields.io/badge/DSH-0.4.0--rc.1-orange.svg)
![CI](https://github.com/flumpfox/dsh-knowledge-base/actions/workflows/ci.yml/badge.svg)

Russian version: [README.ru.md](README.ru.md).

![Preview](plugin/docs/preview.svg)

## What it does

- **Sources and bases.** Several sources can be configured; each owns its own directory, search
  index, schedule and import job, so one wiki never writes into another's base.
- **Default source and workspace sets.** One source is the default; a workspace may bind an
  ordered set of sources instead.
- **Several ways in.** A Confluence Server / Data Center URL with a personal access token or a user
  and password, an HTML export zip on disk, a Jira query, an Obsidian folder or a git repository, or a
  Rocket.Chat server with a personal access token and the id of the account that owns it. A
  Confluence Server that ignores the token is reported as answering anonymously instead of showing an
  empty space list.
- **A TLS switch per source.** A server whose certificate has expired or is self-signed can
  still be read: its source has an “Ignore TLS certificate errors” switch, and the connection check
  and the import follow the same choice. The traffic stays encrypted, but the server's identity is
  not verified — renewing the certificate is better.
- **Jira issues as articles.** A Jira source reads one JQL query — a few projects, a saved filter's
  conditions, or anything the account may see. An issue becomes an article: key, type, status,
  assignee, labels, description, comments, attachments and links to the issues it mentions. The
  project is the space and the issue key is the article id.
- **An Obsidian vault as articles.** The vault's folder is the source; a top-level folder is a
  space and the note's path is the article id. Frontmatter `title`/`updated`/`tags` are honoured,
  `[[wikilinks]]` and relative markdown links become links between articles, and embedded files are
  copied into `attachments/`. A vault can be a local folder or a git repository: the plugin keeps a
  shallow mirror and re-reads it on every import, with an optional token or login and password for a
  private repository.
- **A chat server as articles.** Rocket.Chat is read over REST API v1: every public channel and every
  private group the account belongs to. A thread becomes one article — the opening message gives the
  title, every reply joins the body — and the messages that started no thread become a digest per
  channel and day, with the threads started that day linked from it. Messages keep their markdown,
  uploaded files and rich attachments stay links to the server, and system messages are dropped.
- **Agent tools with provenance.** `kb_search`, `kb_read`, `kb_review` and `kb_status` return the
  article's last-modified date, status and review flags with every result, so an old fact is
  flagged instead of trusted.
- **Search that forgives a typo.** A query is a literal AND of prefix terms first; when that finds
  little, one term is corrected to the nearest word of the index vocabulary and, failing that, one
  term is dropped. Strict hits stay first, and the result says which term was corrected. On the
  project's test bases this moved the target article into the first six hits for 88–97 % of queries
  with one mistyped character, against 5 % before.
- **Scheduled imports.** Incremental and full passes; an Obsidian vault is always re-read whole, and a
  chat source reads what was posted since the last successful import. The Host imports on its own
  timer while the DSH app is running.
- **Live progress and Stop.** The engine prints page progress; the page shows pages done, the
  current space, elapsed time and a bar, and Stop ends the run as `cancelled`.
- **Portable bases.** Export a base to a `.zip` with a chosen folder and name, then import it on
  another machine without a connection to the source and keep updating it from the same origin with
  new credentials. The archive carries the source origin and never credentials.
- **A frozen origin.** Once a source has imported, its URL or Obsidian location is read-only;
  deleting the base files unlocks it, deleting the source removes them too.
- **An honest run report.** Each run writes a report into the Automation tasks page — a report,
  not a reminder.
- **Bilingual.** The settings page, reports and tool-card titles follow Russian or English.

## Requirements

- DSH Desktop `0.4.0-rc.1` (tested with `0.4.0-rc.1`).
- Python 3 for the engine; the plugin uses the runtime bundled with DSH when present.
- Node 24.22.3+ with `node:sqlite` and FTS5 — the desktop app provides it.
- Confluence Server `8.5.22` was tested; Data Center is expected to work but was not verified on a
  live instance; Confluence Cloud is not supported.
- Jira Server / Data Center REST API 2 with a personal access token or a user and password; the
  fetcher is covered against a mock of that API and has imported a self-hosted 9.12.33 instance
  (33 238 issues).
- Obsidian needs no extra software for a local folder. A git repository needs `git` on `PATH`;
  a token or a login and password are passed to git through the environment, never the command
  line. HTTP(S) and SSH remotes work; plain HTTP sends those credentials unencrypted.
- Rocket.Chat REST API v1 with a personal access token and the id of the account that owns it; the
  reader is covered against a mock of that API and has imported a self-hosted 8.9 workspace: five
  channels, 2 799 articles.
  Details: [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md).

## Install from a release

1. Download `dsh-knowledge-base-<version>.tgz` and `skill.zip` from the GitHub Releases page.
2. Unpack `skill.zip` into `%USERPROFILE%\.dsh\skills\knowledge-base\` — the plugin runs `kb.py`
   from there on every import.
3. Install the bundle: DSH → Plugins → Add plugin → choose the `.tgz` (or
   `plugin_manager install_bundle <path>`).
4. Restart the app: the plugin starts with the Host and waits for its HTTP service.
5. Settings → Knowledge base → add a source (name and id), test the connection, save, import.

## Build from source

```powershell
git clone https://github.com/flumpfox/dsh-knowledge-base.git
cd dsh-knowledge-base

npm test                 # engine cases, the plugin suite and the tooling tests
npm run check-skill      # the installed skill copy matches this checkout
npm run pack             # -> dist/flumpfox-dsh-knowledge-base-<version>.tgz
npm run check-secrets    # pre-publication scan of the tree and the package
```

For development against a live DSH profile, link `plugin/` into the profile and toggle the bundle
with `set_bundle`; the linked code reloads without a restart, client changes need a page refresh.

## Documentation

- [Plugin detail](plugin/docs/DETAIL.md) — behaviour, requirements, limitations (Russian:
  [DETAIL.ru.md](plugin/docs/DETAIL.ru.md)).
- [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) — tested versions and known exclusions.
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) — environment, layout, tests, debugging.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — components and data flow.
- [docs/DECISIONS.md](docs/DECISIONS.md) — why the design is what it is.
- [docs/FAQ.md](docs/FAQ.md) — the questions that come up in practice.
- [docs/UPGRADING.md](docs/UPGRADING.md) — moving an installation to 1.5.0.
- [CHANGELOG.md](CHANGELOG.md) — what changed per release.

## Scope and limitations

- One base per source; search is lexical (FTS5 prefix matching, plus a relax stage that corrects a
  mistyped term or drops one), not semantic.
- Nothing reaches the source live: a page, issue, note or message changed after the last import is
  invisible until the next import, and `kb_status` reports a stale index instead of repairing it.
- For Confluence, Jira and Rocket.Chat an incremental pass reads only what changed; it never marks
  the rest gone. A full pass, or an import whose query no longer matches an article, moves that
  article to `deprecated`. An Obsidian source has no incremental pass: every run reads the whole
  vault.
- A chat source has no `raw/` cache: pages go straight into the base. A full run over a narrowed
  channel selection tombstones the articles of the channels no longer selected.
- Attachments are files on disk, not indexed text. A chat import copies nothing: uploaded files and
  rich attachments stay links to the server. A channel-day is a UTC day, and one channel is read into
  memory before its threads and days are written, so a very large channel needs memory proportional
  to it. A server that rate-limits the API is read at its pace: the run waits out the delay a
  `429` names, so a large first import can take minutes rather than fail.
- An Obsidian import reads notes and embedded files; `.obsidian`, `.trash`, `.git` and dot-entries
  are not articles. A git source keeps a shallow mirror in `raw/git` inside the base, so a full
  history is not downloaded; the mirror is refreshed on every run, so a run without network access
  fails instead of reading the stale copy.
- Renaming or moving an Obsidian note changes its id: the old article becomes a tombstone and its
  hand-maintained frontmatter is not carried over.
- A Jira issue is one article: its fields, description and comments as they read at import time. An
  issue whose description is empty still lands, because its key, status and comments are knowledge.
- A chat thread is one article and a channel-day is one: the messages as they read at import time,
  with the day's threads linked, not copied.
- An exported base is not encrypted: it holds article text and attachments, no credentials.
- The in-app browser is an isolated session and does not receive the plugin's credentials; use the
  default browser for the original page, issue, note or message (Settings → General → “Open chat
  links in”).
- Confluence Cloud is out of scope: its API and authorization differ from Server / Data Center.

## License

MIT. The software is provided “as is”, without warranty; the data comes from external systems and
the user is responsible for how it is used.

## Acknowledgements

Built together with the DeepSeek Harness agent, which wrote code, tests and documentation under
the author's review.
