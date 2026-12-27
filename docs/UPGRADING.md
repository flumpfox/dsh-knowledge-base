# Upgrading

## From a pre-public 2.x build to 1.0.0

The package name, route prefix, credential scope, registry file and base layout all changed, so
there is **no automatic migration**. The base itself is not rewritten: renaming its directory keeps
every article.

1. Stop the app and back up `%USERPROFILE%\.dsh\kb` and `%USERPROFILE%\.dsh\.credentials.yaml`.
2. Rename the base directory, for example `~/.dsh/kb/confluence` → `~/.dsh/kb/<id>` (the id you will
   use, e.g. `confluence-fuzzy`). A rename on the same volume, not a copy.
3. Install the skill: copy `skill/` into `%USERPROFILE%\.dsh\skills\knowledge-base\`.
4. Install the bundle `dsh-knowledge-base-1.0.0.tgz` (or link `plugin/` for development) and make
   sure the profile's dependency and `dsh.profile.bundles` name `@flumpfox/dsh-knowledge-base`.
5. Start the app, open Settings → Knowledge base and create a source with the id you chose, the same
   base URL as before, and its spaces. The page will use `~/.dsh/kb/<id>`, which now holds the old
   articles; the article count should match the old one.
6. Enter the credentials again: 1.0.0 reads `knowledge-base-tools/<id>` and does not look at the
   old `confluence-kb-tools/...` record. Saving does not need a reachable server.
7. Do not start an import if the server is unavailable; verify the local base instead:
   `kb.py --kb ~/.dsh/kb/<id> stats` and `kb.py --kb ~/.dsh/kb/<id> search "term"`.
8. Remove the old skill directory and the old registry file once the new source works.

If you kept an exported base archive from before 1.0.0, it still opens: the old
`confluence-kb.json` / `dsh-confluence-kb-base` marker is accepted by `unpack`.

## From 1.0.0 to 1.1.0

The base format, the registry, the credential keys and the archive markers are unchanged, so there
is nothing to migrate: after the bundle is replaced and the skill is synced, the existing Confluence
sources behave as they did. Jira is a new kind of source, not a change to the old ones.

1. Replace the engine first: `npm run check-skill -- --sync` (or unpack the new `skill.zip` into
   `%USERPROFILE%\.dsh\skills\knowledge-base\`). The plugin runs the engine from there, and a
   1.1.0 Host passes `--kind jira` and `--cancel-file`; a 1.0.0 engine does not know those flags, so
   a Jira source fails with "unrecognized arguments" until the copy is replaced. A Confluence import
   keeps working: its arguments did not change.
2. Install the 1.1.0 bundle and restart the app: the Host reads its own code at startup.
3. Open Settings → Knowledge base: the sources now show a kind, already fixed to Confluence because
   the base holds articles.
4. If a scheduled incremental pass has already marked articles `deprecated` (a 1.0.0 bug, fixed in
   1.1.0), run "Full import" for that source: the pages that are still in the source return to
   `current`, and the report shows a "Restored from tombstones" line.

Bases and credentials stay where they are: no source has to be recreated and no archive re-imported.

## From 1.1.0 to 1.2.0

The base format, the registry file, the credential keys and the archive markers are unchanged:
existing Confluence and Jira sources keep working. Obsidian is a new kind of source.

1. Sync the engine first: `npm run check-skill -- --sync` (or unpack the new `skill.zip` into
   `%USERPROFILE%\.dsh\skills\knowledge-base\`). A 1.2.0 Host may pass `--kind obsidian`, `--vault`,
   `--ref` and `--path`; a 1.1.0 engine does not know them, and it ignores the
   `OBSIDIAN_GIT_USER` / `OBSIDIAN_GIT_PASSWORD` pair, so a repository that needs a login would
   fail as anonymous. Confluence and Jira arguments did not change.
2. Install the 1.2.0 bundle and restart the app.
3. Settings → Knowledge base → New source → kind “Obsidian”. For a local folder choose the vault
   folder and press “Check folder” — the top-level folders become the space picker. For a repository
   enter its HTTP(S) or SSH address, optionally a branch and a subfolder, and save a token or a
   login and password if it is private; “Check repository” lists its branches and tags.
4. Import. The run reads every `*.md` note, copies embedded files into the base and writes articles
   like any other source. The first import is a full pass; later scheduled runs re-read the whole
   vault (the folder or the updated mirror) and the diff decides what changed.

A base restored from an archive keeps the location it came with, and that location stays read-only —
create a new source to point at a vault on this machine. Clearing the base of an ordinary Obsidian
source releases its location, just like clearing a Confluence base releases its URL.

## From 1.2.0 to 1.2.1

Nothing to migrate: the base format, the registry file, the credential keys and every engine
argument are unchanged. Reinstall the bundle if you want the corrected preview image; existing
sources and bases keep working as they are.

## From 1.2.1 to 1.3.0

Search learns to relax a query that matches too little: it corrects a mistyped word, or drops one and
searches the rest, and every such answer says so in a note. The base format, the registry file, the
credential keys and the archive markers are unchanged. The search index, however, gained a vocabulary
table (layout 4), and an index built by 1.2.1 has none: a mistyped word cannot be corrected until the
index is rebuilt, and `kb_status` reports exactly that.

1. Sync the engine first: `npm run check-skill -- --sync` (or unpack the new `skill.zip` into
   `%USERPROFILE%\.dsh\skills\knowledge-base\`). A 1.3.0 Host calls `kb.py search` with `--fuzzy`,
   `--json` and `--reuse-index`; a 1.2.1 engine rejects those flags, and the tool quietly keeps its
   strict answer - no error, but no relaxation either.
2. Install the 1.3.0 bundle and restart the app if the bundle is copied rather than linked; a linked
   checkout reloads the Host module without a restart.
3. Rebuild each base: `kb.py --kb ~/.dsh/kb/<id> index`, or wait for the next import - every import
   ends with a rebuild. A 1 774-article base takes about 12 seconds, a 33 000-issue base about three
   minutes. The rebuild replaces `kb.sqlite` and is not atomic: an interrupted run leaves the base
   without an index until the command is repeated, while the articles themselves are never touched.
   A plain `kb.py search` also rebuilds a stale index before answering, so the first search after the
   upgrade can wait that long; `--reuse-index` searches what is already there.
4. Check the result with `kb_status`: a base still on the old layout prints `index layout 3: typo
   correction is off, run kb.py index`. Nothing else needs migrating.

`kb_status` also counts the searches that found nothing and the ones a correction rescued; they are
appended to `~/.dsh/kb/search-misses.jsonl` (one JSON line per search, no article text, rotated at
1 MB). Set `KB_MISS_LOG=0` to turn that record off.

## From 1.3.0 to 1.4.0

Rocket.Chat becomes a fourth source kind. Nothing about existing data changes: the base format, the
registry file, the credential keys, the archive markers and the search index layout are the same as in
1.3.0, and an existing source keeps importing as before.

1. Sync the engine: `npm run check-skill -- --sync`, or unpack the new `skill.zip` into
   `%USERPROFILE%\.dsh\skills\knowledge-base\`. A 1.4.0 Host starts a chat import with
   `kb.py fetch --kind rocketchat`; a 1.3.0 engine rejects that kind, so the run stops with an error
   instead of reading the server.
2. Install the 1.4.0 bundle and restart the app if the bundle is copied rather than linked; a linked
   checkout reloads the Host module without a restart.
3. Create a new source for the chat server and choose its channels. A base that already holds
   articles keeps its kind, so an existing Confluence, Jira or Obsidian base cannot be repointed at
   Rocket.Chat — and does not need to be cleared: a second source has its own base, schedule and job.
## From 1.4.0 to 1.4.1

A server whose TLS certificate has expired or is self-signed can be read with the source's new
**Ignore TLS certificate errors** switch. Nothing about existing data changes: the base format, the
registry file, the archive markers and the index layout are the same, and the switch is off for every
existing source.

1. Sync the engine and install the 1.4.1 bundle as usual. A 1.4.1 Host passes `--insecure` for such
   a source; the 1.4.0 engine already accepts that flag for every REST kind, so a source keeps
   working even before the engine is synced.
2. Turn the switch on only for the server that needs it, and renew its certificate when you can: with
   the switch on the traffic is still encrypted, but the server's identity is not checked.

## From 1.4.1 to 1.4.2

A Rocket.Chat server that rate-limits its API is now waited out instead of failing the import; a
selected channel that is no longer visible is named in a warning. Nothing about existing data
changes: the base format, the registry file, the archive markers and the index layout are the same.

1. Sync the engine: `npm run check-skill -- --sync`, or unpack the new `skill.zip` into
   `%USERPROFILE%\.dsh\skills\knowledge-base\`. The rate-limit handling lives in the engine, so a
   1.4.1 engine keeps failing on `429` even with a 1.4.2 Host.
2. Install the 1.4.2 bundle and restart the app if the bundle is copied rather than linked. Run the
   import again: already written articles are unchanged, and the run continues from the same place.

## From 1.4.2 to 1.5.0

1.5.0 moves the plugin to DSH 0.4.0-rc.1: `engines.dsh` is now `^0.4.0-rc.1`, and Node must be
24.22.3 or newer. DSH 0.2.x and 0.3.x are no longer accepted. Nothing about existing data changes:
the base format, the registry file, the credential keys, the archive markers, the search index
layout and the engine arguments are the same as in 1.4.2.

1. Upgrade DSH Desktop to 0.4.0-rc.1 first. The plugin is refused on older DSH versions.
2. Sync the engine: `npm run check-skill -- --sync`, or unpack the new `skill.zip` into
   `%USERPROFILE%\.dsh\skills\knowledge-base\`. The engine version is bumped to 1.5.0 to match the
   release; its arguments did not change.
3. Install the 1.5.0 bundle and restart the app if the bundle is copied rather than linked.
4. Open Settings → Knowledge base: workspace source sets keep working. The plugin now reads a
   workspace's main directory from its default environment, because DSH 0.4 removed
   `Workspace.path`; no data has to be recreated.

If you need to stay on DSH 0.2.x or 0.3.x, stay on plugin 1.4.2.

## From an earlier 1.x release

Pull the repository, run `npm test` and `npm run pack`, install the new bundle and restart the app
when the package name or the bundle row changed. Bases and sources stay where they are.

## Rolling back

Before upgrading, keep the previous `.tgz` and a bundle snapshot of the repository: the project's
private history uses tags for exactly this. A rollback reinstalls the previous bundle; the data
directory is untouched unless the format changed (it did once, at 1.0.0 — see above). The search index
changed with 1.3.0, but it is derived: an older engine rebuilds it on the next import or `kb.py index`,
and articles, sources and credentials are never affected.
