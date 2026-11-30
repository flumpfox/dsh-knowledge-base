# Architecture

## Components

| Layer | Piece | Responsibility |
|---|---|---|
| Host plugin | `plugin/index.js` | registers the four tools; loads `@deepseek-ai/dsh-tools` lazily |
| Host plugin | `plugin/server.js` | routes, per-source jobs, credentials, export/import of bases |
| Host plugin | `plugin/lib/registry.js` | pure source registry: sources, default, workspace sets |
| Host plugin | `plugin/lib/core.js` | pure helpers: progress, URL, paths, dates |
| Engine | `engine/kb.py` | export/REST/vault/chat parsing, the shared page writer, git mirror, diff, the FTS index with its term vocabulary, portable archives |
| Client | `plugin/client.js` | the Settings → Knowledge base section |
| Skill | `skill/scripts/kb.py` | the same engine, installed under `~/.dsh/skills/knowledge-base` |

The Host never parses Confluence HTML, a Jira issue, an Obsidian note or a chat transcript:
everything in an article comes from the engine. For the connection check and the container picker it
does call the servers
itself — `/rest/api/2/myself` and `/rest/api/2/project` for Jira, `/rest/api/user/current` and
`/rest/api/space` for Confluence, `/api/v1/me` plus `/api/v1/channels.list` and
`/api/v1/groups.list` for Rocket.Chat — and for an Obsidian source it asks the engine to inspect a
folder or a repository (`kb.py inspect --vault`, `--git`). It reads what the engine prints: its exit
code, the `PROGRESS`/`PHASE`/`PACK` lines on stderr and the run summary on stdout.

## One page model, four readers

The importer used to be Confluence-shaped: it walked an export and wrote articles as it went. It is
now two halves around one record — `id`, `space`, `title`, `url`, `source_updated` and a markdown
`body`:

- a **reader** fills that record — the HTML export reader (`collect_export_pages`), the Jira reader
  (`jira_page`), the Obsidian reader (`read_vault_note` plus `VaultLinks` for links and embeds), and
  the two chat readers (`rc_thread_page` for a thread, `rc_digest_page` for a channel-day);
- `write_pages` is the single **writer**: it diffs by content hash, keeps hand-maintained
  frontmatter, writes the file, the manifest, `INDEX.md` and the FTS index, and tombstones what
  disappeared.

An Obsidian id is the vault-relative note path, which contains slashes, so the reader gives the
article file a short hash token instead and keeps the readable path in the frontmatter. Its body is
already markdown: the reader only resolves links — `[[wikilinks]]` and relative markdown links to
articles of the same run — and copies embedded files into `attachments/<token>/`. A link target that
is not written in this run is left exactly as written, so an import never invents a destination.

A chat reader works the other way round: the server already speaks markdown, so a thread keeps its
opening message id and a channel-day gets the id `<roomId>-<YYYY-MM-DD>`, and both bodies are
assembled from message blocks as they were written. Nothing is downloaded — uploads and rich
attachments stay links to the server — so a chat import writes files and never a second copy of a
file.

That is why a new source needs no new storage rule: it has to produce pages, and the diff, the
tombstone rule, the review dates and the search behave as they already do. `partial=True` tells the
writer the run saw only part of the source (an incremental `--since` pass), so nothing is tombstoned;
`all_ids=None` without `partial` only means the writer counts the ids it saw itself instead of taking
them from the reader.

## Import flow

```mermaid
flowchart LR
  U[Settings page] -->|POST import| H[Host: startImport]
  H --> C{Source kind}
  C -->|Confluence API| E[kb.py fetch]
  C -->|Confluence/ file| F[kb.py import --zip]
  C -->|Jira| J[kb.py fetch --kind jira]
  C -->|Obsidian folder| V[kb.py import --kind obsidian --vault]
  C -->|Obsidian git| G[kb.py fetch --kind obsidian + shallow mirror]
  C -->|Rocket.Chat| K[kb.py fetch --kind rocketchat]
  E --> R[raw export zip + HTML reader]
  J --> I[JQL search + issue reader]
  V --> O[vault reader]
  G --> O
  K --> P[channel history + thread/digest reader]
  R --> W[write_pages]
  I --> W
  O --> W
  P --> W
  W --> B[(base: articles, manifest, sqlite)]
  E -.PROGRESS lines.-> H
  H -.GET job.-> U
  H --> T[Automation task report]
```

## Base lifecycle

```mermaid
flowchart LR
  S[Source: origin + id] --> I[Import]
  I --> B[(base)]
  B --> X[Export .zip]
  X --> N[Import on another machine]
  N --> B2[(new base, same origin)]
  B2 --> U[Update with new credentials]
  U --> B2
  B --> D[Delete base files]
  D --> S
```

## Data on disk

| Path | Content |
|---|---|
| `~/.dsh/kb/knowledge-sources.json` | registry: sources, the default one, workspace sets |
| `~/.dsh/kb/<id>/` | one base: article files, `MANIFEST.jsonl`, `kb.sqlite`, `attachments/` |
| `~/.dsh/kb/<id>/raw/` | a Confluence pull keeps `api-<stamp>.zip`; a file import leaves the extracted `<stamp>-<hash>/`; a Jira pull spools `jira-<stamp>-<pid>.jsonl` here and removes it — and an empty `raw/` — when the run ends; a Rocket.Chat pull writes straight into the base and leaves nothing here; an Obsidian git source keeps its shallow working mirror in `raw/git/` between runs |
| `~/.dsh/kb/<id>/.cancel` | the stop marker: written by the Host, removed by the engine or when the run ends; present only while a stop is pending |
| `~/.dsh/kb/exports/` | archives written by the export route |
| `~/.dsh/.credentials.yaml` | the DSH credential store (never in git) |
| `~/.dsh/skills/knowledge-base/` | the skill and its engine copy |

## Credentials, the base URL and the kind

- One record per source, keyed `<scope>/<id>` with scope `knowledge-base-tools`. The provider
  rejects any other shape, and a malformed key stops the app from loading its credentials file.
- The URL is frozen once a source imports: articles carry source URLs, so pointing the source
  elsewhere would make the base claim a server that never hosted it. A Rocket.Chat base URL freezes
  the same way.
- An Obsidian folder or repository is frozen the same way (`error.locationLocked`): a note's
  `source_url` is a `file://` address or a repository blob address. Clearing the base lifts the
  freeze; an imported base keeps its origin.
- A source restored from an archive keeps its URL permanently.
- The kind (Confluence, Jira, Obsidian or Rocket.Chat) is frozen the same way and for the same
  reason: one base
  holds one system's ids, spaces and file-name pattern. Clearing the base lifts both freezes; an
  imported one keeps its kind and origin for good.
- A Jira or Rocket.Chat pull writes pages straight into the base, so it leaves no `raw/` archive
  behind; a
  Confluence pull keeps the export-shaped zip it imported from; an Obsidian git pull keeps only a
  shallow mirror, and a folder pull keeps nothing.
- A repository token or login and password pair is one credential record, exactly like a Confluence
  secret; it reaches `git` through `GIT_CONFIG_*` and `OBSIDIAN_GIT_*` in the environment and never
  appears in argv or in an error message.

## Failure boundaries

- The engine is a separate process: a crash or Stop ends that run, not the Host.
- Jobs are per source; a running import refuses a second one for the same source.
- Credential values live in memory only for the run and reach the engine through the environment,
  never through argv.
