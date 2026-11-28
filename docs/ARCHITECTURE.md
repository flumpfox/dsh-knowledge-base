# Architecture

## Components

| Layer | Piece | Responsibility |
|---|---|---|
| Host plugin | `plugin/index.js` | registers the four tools; loads `@deepseek-ai/dsh-tools` lazily |
| Host plugin | `plugin/server.js` | routes, per-source jobs, credentials, export/import of bases |
| Host plugin | `plugin/lib/registry.js` | pure source registry: sources, default, workspace sets |
| Host plugin | `plugin/lib/core.js` | pure helpers: progress, URL, paths, dates |
| Engine | `engine/kb.py` | export/REST parsing, the shared page writer, diff, index and FTS5, portable archives |
| Client | `plugin/client.js` | the Settings → Knowledge base section |
| Skill | `skill/scripts/kb.py` | the same engine, installed under `~/.dsh/skills/knowledge-base` |

The Host never parses Confluence HTML or a Jira issue: everything in an article comes from the
engine. For the connection check and the container picker it does call the servers itself —
`/rest/api/2/myself` and `/rest/api/2/project` for Jira, `/rest/api/user/current` and
`/rest/api/space` for Confluence — and reads what the engine prints: its exit code, the
`PROGRESS`/`PHASE`/`PACK` lines on stderr and the run summary on stdout.

## One page model, two readers

The importer used to be Confluence-shaped: it walked an export and wrote articles as it went. It is
now two halves around one record — `id`, `space`, `title`, `url`, `source_updated` and a markdown
`body`:

- a **reader** fills that record — the HTML export reader (`collect_export_pages`), the Jira reader
  (`jira_page`), and later a markdown-folder reader;
- `write_pages` is the single **writer**: it diffs by content hash, keeps hand-maintained
  frontmatter, writes the file, the manifest, `INDEX.md` and the FTS index, and tombstones what
  disappeared.

That is why a new source needs no new storage rule: it has to produce pages, and the diff, the
tombstone rule, the review dates and the search behave as they already do. `partial=True` tells the
writer the run saw only part of the source (an incremental `--since` pass), so nothing is tombstoned;
`all_ids=None` without `partial` only means the writer counts the ids it saw itself instead of taking
them from the reader.

## Import flow

```mermaid
flowchart LR
  U[Settings page] -->|POST import| H[Host: startImport]
  H --> C{Credentials}
  C -->|token or user/password| E[kb.py fetch]
  E -->|Confluence| R[raw export zip + HTML reader]
  E -->|Jira| J[JQL search + issue reader]
  R --> W[write_pages]
  J --> W
  W --> B[(base: articles, manifest, sqlite)]
  E -.PROGRESS lines.-> H
  H -.GET job.-> U
  H --> T[Automation task report]
```

## Base lifecycle

```mermaid
flowchart LR
  S[Source: URL + id] --> I[Import]
  I --> B[(base)]
  B --> X[Export .zip]
  X --> N[Import on another machine]
  N --> B2[(new base, same URL)]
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
| `~/.dsh/kb/<id>/raw/` | a Confluence pull keeps `api-<stamp>.zip`; a file import leaves the extracted `<stamp>-<hash>/`; a Jira pull spools `jira-<stamp>-<pid>.jsonl` here and removes it — and an empty `raw/` — when the run ends |
| `~/.dsh/kb/<id>/.cancel` | the stop marker: written by the Host, removed by the engine or when the run ends; present only while a stop is pending |
| `~/.dsh/kb/exports/` | archives written by the export route |
| `~/.dsh/.credentials.yaml` | the DSH credential store (never in git) |
| `~/.dsh/skills/knowledge-base/` | the skill and its engine copy |

## Credentials, the base URL and the kind

- One record per source, keyed `<scope>/<id>` with scope `knowledge-base-tools`. The provider
  rejects any other shape, and a malformed key stops the app from loading its credentials file.
- The URL is frozen once a source imports: articles carry source URLs, so pointing the source
  elsewhere would make the base claim a server that never hosted it.
- A source restored from an archive keeps its URL permanently.
- The kind (Confluence or Jira) is frozen the same way and for the same reason: one base holds one
  system's ids, spaces and file-name pattern. Clearing the base lifts both freezes; an imported one
  keeps its kind and URL for good.
- A Jira pull writes pages straight into the base, so it leaves no `raw/` archive behind; a
  Confluence pull keeps the export-shaped zip it imported from.

## Failure boundaries

- The engine is a separate process: a crash or Stop ends that run, not the Host.
- Jobs are per source; a running import refuses a second one for the same source.
- Credential values live in memory only for the run and reach the engine through the environment,
  never through argv.
