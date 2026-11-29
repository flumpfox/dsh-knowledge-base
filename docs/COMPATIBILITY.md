# Compatibility

“Tested” means a real import, search, read, export and update in that environment — not a code
review.

## Confluence

| Confluence | Authentication tested | Status |
|---|---|---|
| Server 8.5.22 — the deployment the plugin was built against | user and password (Basic) | tested: 1734 pages in 24 spaces, full and incremental |
| Server 8.x REST shape — the mock in `engine/tests` | token and user/password, paging, CQL, attachments, 401/403 | tested |
| Server 7.x–9.x | Basic or a token | expected, not verified |
| Data Center with personal access tokens | Bearer | expected; Bearer is covered by the mock, no live Data Center was tried |
| Confluence Cloud | — | not supported: different API and authorization |
| HTML export from Server 8.x | — | tested, including a legacy windows-1251 export |

## Jira

| Jira | Authentication tested | Status |
|---|---|---|
| REST API 2 — the mock in `engine/tests/mock_jira.py` | token and user/password, search paging, `expand=renderedFields`, attachments, 401 | tested |
| Server / Data Center 8.x–9.x | token (Bearer) or Basic | expected, not verified on a live instance |
| Jira Cloud | — | not supported: another API (`/rest/api/3`, ADF) and authorization |

The mock answers only the JQL it implements and returns `400` for the rest, so a test cannot pass on
a query the mock silently ignored.

## Obsidian

| Vault | Status |
|---|---|
| A local folder of `*.md` notes | tested: notes, top-level folders as spaces, frontmatter, block-list tags, `[[wikilinks]]` and aliases, embeds, markdown links, reimport, tombstone |
| A git repository, local address | tested: shallow clone, update after a commit, subfolder import, branch inspection |
| A hosted repository over HTTP(S) | tested against the authenticated smart-HTTP mock in `engine/tests` with a login/password and with a token; a live GitHub/GitLab private repository was not tried |
| SSH address | expected; uses the machine's own git and SSH setup, no credentials from the plugin |
| `git` requirement | git 2.56 on Windows used in tests; any git with `--depth`, `fetch` and `ls-remote` is expected to work |
| A vault inside a synced folder (OneDrive, Dropbox, Syncthing) | expected: the plugin only reads, and skips sync metadata such as `.stfolder` |

Notes are read as UTF-8 (a BOM is tolerated); a note larger than 8 MB is reported and skipped, because
a file that size is not a note. Obsidian-specific syntax without a markdown meaning (Dataview,
Templater, block references) is preserved as text.

## Authentication

- Jira has no anonymous answer to `/rest/api/2/myself`: a token it does not accept is a `401`, and
  the plugin shows `error.authRejected` instead of an empty project list.
- Basic (user and password) works on every Server and Data Center installation.
- A token works only where the server accepts `Authorization: Bearer`. A Server without token
  support answers anonymously, and the plugin reports `error.authRejected` instead of an empty
  space list.
- Anonymous access is refused with a clear error before an import starts.

## Agent platform

| Component | Tested | Requirement |
|---|---|---|
| DSH Desktop | 0.2.2-rc.5 (also rc.3 earlier) | `>=0.2.2-rc.1 <0.3.0` |
| Electron | 44.7 | bundled with DSH |
| Node | 24.21.0 | `>=22.5.0` (`node:sqlite`) |
| Python | 3.12.14 (DSH runtime) | 3.12 tested; older versions are checked in CI |
| Operating system | Windows 10/11 x64 for the app; Ubuntu 24.04/22.04 for the engine and plugin suites in CI | Windows tested; Linux is exercised by the engine and plugin suites in CI; macOS expected, not verified |

## Reporting a problem

Include the output of `kb_status`, the plugin version, `kb.py --version`, `git --version` for an
Obsidian repository, the server version — Confluence or Jira — from its About page, the
authentication mode, and the steps you took. Do not paste tokens or passwords, and remove a private
repository address if it is sensitive; a screenshot of the settings page is enough.
