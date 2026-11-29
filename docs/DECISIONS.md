# Decisions

Short records of choices that are easy to undo by accident. Each one says what was decided, why,
and what it costs to change.

### Credential keys are exactly `<scope>/<id>`

The DSH credential store accepts only two segments and fails to load its file when one is malformed.
The plugin keeps **one record per source**, key `knowledge-base-tools/<id>`, with the auth kind in
the payload. Three-segment keys once crashed the application at startup; changing this shape means
migrating every stored record.

### The tool builder is loaded lazily

A linked bundle resolves imports from the checkout, not from the profile, so
`@deepseek-ai/dsh-tools` is not on its module path. It is imported first as a normal package, then
from the running application's `app.asar`. Without the fallback the plugin failed to start with
`ERR_MODULE_NOT_FOUND`.

### The Host injects `webServer`

Routes are registered in `apply`, and at startup the HTTP carrier may not be ready when the row
activates. Declaring `inject: ['tools', 'webServer']` makes activation wait for it; before that the
routes silently did not exist.

### Cross-origin writes follow DSH's rule

A write with no browser markers (`Origin`/`Referer`) is allowed — the desktop shell and local tools
send none. A browser page always sends its own origin, so a foreign origin and `Origin: null` are
refused with `error.crossOrigin`. A stricter rule broke every write from the app itself.

### Progress has a documented contract

The engine prints `PROGRESS <done>/<total> <space>` on stderr for imports, `PHASE
listing|writing|indexing` for the stage and `PACK <done>/<total>` in bytes for packing; the Host parses
exactly these lines and the page prints the stage next to the bar. Changing a format breaks the page
and the tests together.

### A base URL freezes after import

Articles carry the URL they came from, so editing the URL after content exists would make the base
lie about its origin. The field becomes read-only, the Host refuses a change with
`error.baseUrlLocked`, and clearing the base of an ordinary source lifts the freeze.

### Deleting the last source is allowed

An empty registry is a real state, not a corrupt one: the page shows an empty state and the first
source is created explicitly. The engine and the tools handle "no sources" without falling back to
a guessed default.

### Export writes a temporary file and renames it

A failed or cancelled pack must never destroy the previous archive. The engine writes `<name>.tmp`
and replaces the target on success; cancel removes the temporary file.

### Article count excludes attachment `.md`

A page may attach a markdown file; it travels in the archive but is not an article. Counting every
`.md` made the export report 1742 instead of 1734.

### Tool results cite absolute file paths

The app resolves a relative link against the session workspace, and the base lives elsewhere, so a
relative path opens nothing. Tools print absolute forward-slash paths, and the descriptions and the
skill require citing them verbatim.

### The in-app browser gets no plugin credentials

The browser tab is an isolated Chromium session with its own partition, and it rejects URLs that
carry credentials; the Host cannot inject headers into it. Opening the original page in the default
browser is the supported route.

### The engine resolves the default base from the registry

`--kb` wins; with none, the engine reads `$KB_DIR` (or `~/.dsh/kb`) `knowledge-sources.json` and
uses the default source; with neither it explains that no base is configured instead of guessing a
path.

### The archive format keeps the old marker readable

Archives are written as `knowledge-base.json` / `dsh-knowledge-base-base`, but
`confluence-kb.json` / `dsh-confluence-kb-base` still opens, so a base exported before the rename
can be restored. Dropping the old marker later is a deliberate breaking change.

### One page writer for every source

The importer was Confluence-shaped: it parsed HTML and wrote articles as it went. Jira does not fit
that: its data comes from REST. Parsing and writing are therefore split: a source reader fills a
page record (`id`, `space`, `title`, `url`, `source_updated`, markdown `body`), and `write_pages`
diffs by hash, keeps hand-maintained frontmatter, writes the file, the manifest, `INDEX.md` and the
FTS index, and tombstones what disappeared. A new source is a new reader; the storage rule, review
dates and search stay untouched. Folding the writer back into the importer would break the third
source.

### A partial pass never tombstones

An incremental run sees only what changed while the diff runs against the whole base. The first
version compared the base with that partial slice and marked everything else `deprecated` — search
went empty after the first scheduled run. `write_pages` now takes `all_ids=None`, skips the tombstone
pass and says so in the log. A full pass, and an import whose query no longer matches an article,
still mark it `deprecated`; otherwise a deletion would never be noticed.

### The source kind is frozen with the base

A Confluence page id and a Jira issue key share the index, the file-name pattern and the tombstone
rule; mixing them in one base yields ambiguous links. The kind is frozen as soon as the base holds
articles (and permanently for an imported base), the Host refuses a change with `error.kindLocked`,
and clearing the base lifts the freeze exactly as it lifts the URL freeze.

### An empty Jira result is an error; an empty incremental window is not

A full JQL that matches nothing would tombstone every article of the source, so the run refuses with
exit 3 and writes nothing. An incremental `--since` window that matches nothing writes no article,
tombstones nothing and exits 0 with zeros in the report. Two empty results that look alike must not
behave alike.

### A stop is a marker file, not only a signal

Windows has no signal a handler can catch: `kill` there is TerminateProcess, which loses the manifest
and the index. The Host writes `<base>/.cancel`, the engine checks it at page boundaries, writes the
manifest, `INDEX.md` and the FTS index for what is done, removes the marker and exits 3; a second
press kills the process outright. The first press deliberately sends no signal: on POSIX one can land
before the engine installs its handler, and then the run ends with code null — a crash, not a cancel. The Jira and
Obsidian paths read the marker; a Confluence run is still ended by the signal.

### A page found in the source is not deprecated

The tombstone pass marks what the source no longer returns. If a page *is* returned, a stale
`deprecated` from an earlier run is lifted: the status goes back to `current`, the importer's note and
`deprecated_on` are removed, an author's `notes` stays, and the run reports it as `revived`. That is
also the repair path for bases hit by the 1.0.0 incremental bug.

### `partial=True` skips the tombstone pass, `all_ids=None` does not

The writer marks as gone what it did not see in the source, and it distinguishes two different kinds
of "not everything": `partial=True` means the run looked at only part of the source (an incremental
`--since` pass), and the tombstone pass is skipped; `all_ids=None` without `partial` only means the
writer collects the ids itself instead of taking them from the reader, and the pass runs as usual.
Confusing the two either tombstones half a base after an incremental run or never notices a deletion.

### A vault note is identified by its path, stored under a hash

An Obsidian note's natural identity is its vault-relative path without `.md`: it is unique, it is what
Obsidian itself links by, and it survives a retitle (the file name changes, the path does not). That
path contains slashes, and an article file name cannot, so the file carries `slug--<sha1(path)[:10]>.md`
and the readable id stays in the frontmatter and in the index. Using the title as the id would make a
retitle look like a deletion plus an addition; using a random uuid would make the base unreadable.

### An unresolved Obsidian link is left exactly as written

The reader resolves `[[target]]` only against the notes written by this run. A link to a note outside
the selected folders, a missing note or an ambiguous same-name note stays as `[[target]]`: the base
shows that the link exists, and nothing pretends it points somewhere. Rewriting it to plain text or to
a guessed path would silently destroy information.

### A git vault is a shallow mirror, not a fresh clone

`raw/git` is cloned with `--depth 1 --single-branch` once and then fetched and reset: re-cloning on
every import would re-download the history and fail on a large vault, while a shallow mirror can be
force-pushed and cleaned of removed files. The mirror lives inside the base, so it is not exported and
never becomes a second source of truth. A token or login/password pair reaches git through
`GIT_CONFIG_*` and `OBSIDIAN_GIT_*` in the environment: `-c http.extraHeader=…` would put the secret
in a process list, and a credential in the URL would put it in the registry and in logs.

### An Obsidian location freezes like a base URL

An article records where it came from, so changing the folder or the repository after an import would
make the base claim a vault that never produced it. The location is read-only while the base holds
articles, unlocks when the base is cleared, and stays frozen for an imported base — the same rule as a
Confluence base URL, with `error.locationLocked` instead of `error.baseUrlLocked`.
