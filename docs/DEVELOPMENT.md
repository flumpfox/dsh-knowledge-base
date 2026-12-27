# Development

How to work on the repository itself: the environment, the layout, the tests, and the loops for
running it against a live profile.

## Environment

- DSH Desktop `0.4.0-rc.1`; the Host plugin runs inside the app, so the Electron/Node versions come
  from DSH (tested: Electron 44.11.5, Node 24.22.3).
- Python 3 for the engine. The plugin prefers the runtime bundled with DSH, then `python3`/`python`.
  `KB_PYTHON` overrides the choice for tests and for the plugin.
- Node 24.22.3+ is required by the tools (`node:sqlite`); the desktop app provides it.
- Windows, macOS and Linux are supported by the scripts; Windows 10/11 is the tested platform.

## Repository layout

| Path | What it is |
|---|---|
| `engine/kb.py` | the engine: import, fetch, search, audit, export/import of a base |
| `engine/tests/` | fixtures, Confluence/Jira/Rocket.Chat/git-HTTP mocks, the end-to-end engine cases |
| `plugin/` | the DSH bundle: tools, routes, settings page, locales |
| `skill/` | the skill installed into `~/.dsh/skills/knowledge-base` |
| `tools/` | repository scripts: tests, packaging, the secret check |
| `docs/` | public documentation; `private/` holds maintainer-only documents |
| `dist/` | built packages (ignored) |

## Tests

```powershell
npm test                  # engine cases, the plugin suite and the tooling tests
npm run test:engine       # engine only
npm run test:plugin       # plugin only
npm run test:tools        # repository tooling only
npm run check-skill       # does the installed skill copy match this checkout?
npm run pack              # build dist/flumpfox-dsh-knowledge-base-<version>.tgz
npm run check-secrets     # scan tracked files and the package
```

The plugin tests spawn the real engine and the mock, so they need Python. They isolate themselves
with `KB_DIR` (a temporary home) and never touch `~/.dsh/kb`; the engine tests use `KB_HOME` or an
explicit `--kb`. The Obsidian git cases create a local repository and skip themselves when `git` is
not on `PATH`; they leave read-only git objects under `engine/tests/_work`, whose reset is tolerant
of that on Windows.

**The installed skill copy.** The plugin resolves the engine in this order: `KB_ENGINE`,
`~/.dsh/skills/knowledge-base/scripts/kb.py`, then the copy in this checkout. On a machine where the
skill is installed the installed copy wins, and nothing updates it: after an engine change the plugin
keeps running the old code until someone copies it over. `npm run check-skill` compares `skill/` with
the installed directory (and `engine/kb.py` with `skill/scripts/kb.py`) and fails on any difference;
`npm run check-skill -- --sync` copies this checkout over the installation, and `--skill-dir <path>`
checks another directory. A machine without the skill installed is not, by itself, a failure: the run says "not installed" and
exits 0 — but a `skill/scripts/kb.py` that differs from `engine/kb.py` still fails, installed or not,
and CI runs that check in its tooling job.

## Search stand

`engine/tests/fuzzy_bench.py` measures retrieval, not correctness: a query is built
from an article's own words with one character mistyped, and the stand asks whether
that article lands in the first `--limit` hits. It runs five stages — `strict` (the
literal expression), `drop` (the mistyped term removed), `correct` (the term
replaced by the nearest vocabulary words), `rrf` (the last two fused) and `product`
(the shipped `search_con()` from `engine/kb.py`) — and prints recall@N, MRR, the
share of empty results and latency per stage.

```powershell
npm run bench -- --kb ~/.dsh/kb/fuzzy-jira
npm run bench -- --kb ~/.dsh/kb/fuzzy-jira --save engine/tests/_bench/fuzzy-jira.json
npm run bench -- --kb ~/.dsh/kb/fuzzy-jira --cases engine/tests/_bench/fuzzy-jira.json --json
```

Cases come from `--seed` (default 42) and `--samples` (default 300), so one base
gives one list. Freeze that list with `--save` before comparing two
implementations, then replay it with `--cases`: the `stages` block of the JSON is
deterministic, the `timing_ms` block is not. `engine/tests/_bench` is ignored by
git and is not cleared by the test run, which is where a set frozen from a real
base belongs — its page ids are not for publication.

The stand knows which word the case mistyped; the product does not. `drop` and
`correct` are therefore an upper bound for a stage that has to guess, and a stage
that tries every term, or fuses more lists, must be measured against these numbers
instead of being assumed equal to them.

`npm run bench -- --selftest` builds a six-article base and proves that a mistyped
term is corrected, that the frozen file round-trips and that the metrics add up;
the engine suite runs the same check as case 27.

## Running against a live profile

1. In `~/.dsh/profiles/<profile>/package.json`, keep a link dependency to `plugin/` and add the
   package name to `dsh.profile.bundles`; run `pnpm install` in the profile.
2. Toggle the bundle with `set_bundle` after Host changes; a linked module reloads without a
   restart. Client changes need a page refresh (the packaged app has no refresh shortcut; restart
   or use DevTools).
3. Renaming the package or changing its row id needs an app restart, because the loader reads the
   profile at startup.

Never pass a directory or a `link:` spec to `plugin_manager install_bundle`: it expects a package
name or a `.tgz`, and a directory is treated as a package named after the folder. One such attempt
left the linked checkout empty; restore it with `git checkout -- plugin` and use the profile
`package.json` plus `pnpm install` instead.

Data lives outside the repository: `KB_DIR` (default `~/.dsh/kb`) holds `knowledge-sources.json`,
one directory per source and `exports/`.

## Debugging

- The Host log gets plugin warnings, including the `dsh-tools` fallback and route-registration
  failures.
- `GET /x-knowledge-base/sources` and `/sources/<id>/state` describe the registry and the source;
  `lastRejectedWrite` explains a refused cross-origin write.
- An import's `job` carries the last 200 engine lines; `kb.py --version` identifies the engine, and
  `kb.py inspect --zip` validates an export without touching a base; `inspect --vault DIR` and
`inspect --git URL` do the same for an Obsidian folder or repository (the git check is
`git ls-remote`, so it needs the network but never clones).
- A source's base directory can be checked directly: `kb.py --kb <dir> stats` and
  `kb.py --kb <dir> search "term"`.
- `~/.dsh/kb/search-misses.jsonl` (or the same name under `KB_DIR`) collects the searches that
  found nothing and the ones only a correction answered: one JSON line each, no article text,
  rotated to `.old` at 1 MB. `kb_status` reports the count.

## Release loop

1. Bump the version in `plugin/package.json`, the root `package.json`, `engine/kb.py`
   (`VERSION`, then copy the file to `skill/scripts/kb.py`), both README badges and both
   changelogs; `npm run check-skill` proves the two engine copies agree.
2. `npm test` and `npm run check-secrets` must be green.
3. Tag `vX.Y.Z` in the private repository.
4. Publish the snapshot: `node private/tools/publish.mjs --tag vX.Y.Z` writes the tag's tracked
   files (without `private/`) into the public working copy; push `main` and the tag there. The
   public release workflow on that tag builds the `.tgz`, `skill.zip` and `SHA256SUMS` and attaches
   them to the GitHub Release, which is what users download.
5. Install the release on a clean profile before announcing it.

## Restoring on a new machine

Install DSH, clone the repository, put `skill/` into `~/.dsh/skills/knowledge-base`, install the
bundle, then create the source and enter the credentials. Details and the pre-1.0 migration:
[docs/UPGRADING.md](UPGRADING.md).
