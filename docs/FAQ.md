# FAQ

## An article link opened “file not found”

The link was relative (`projects/a.md`). The app resolves a relative link against the session
workspace, and the knowledge base lives under `~/.dsh/kb`, outside it. Tool results now print an
absolute `file=` path; cite that one. An answer written before the fix keeps its broken link — ask
again to get a working one.

## The app failed to start after I saved a login

The credential store accepts exactly `<scope>/<id>`. An earlier version wrote three-segment keys
(`confluence-kb/<source>/basic`), which made the provider fail to load its file and stopped the whole
application at startup. 1.0.0 keeps one record per source under `knowledge-base-tools/<id>`. If an
old key is still in `~/.dsh/.credentials.yaml`, remove the `confluence-kb/…` records and save the
credentials again.

## Why can't I change the base URL?

The source has already imported from it, and the articles carry that URL. Editing it would make the
local base claim a server that never hosted the content. Delete the base files to unlock the field,
or create a new source for another server. A source restored from an archive stays frozen. An
Obsidian folder or repository follows the same rule (`error.locationLocked`), because a note
records its `file://` or repository address.

## Where is my knowledge base?

`%USERPROFILE%\.dsh\kb\<id>\`, where `<id>` is the source id; the registry is
`%USERPROFILE%\.dsh\kb\knowledge-sources.json`. The default source's directory also answers to
`KB_HOME` if you set it for the engine.

## Why is the exported archive so large?

It carries the articles, the index and every attachment. The extracted export used as import input
(`raw/`) is left out. A real base of 1734 pages was about 1 GB with attachments.

## Why does the export count differ from the settings page?

Attachments may include markdown files; they travel in the archive but are not articles. The count
now excludes them, so both numbers agree.

## Can I restore a base exported before 1.0.0?

Yes. Archives with the earlier `confluence-kb.json` / `dsh-confluence-kb-base` marker are still
accepted by `unpack`; an archive written by 1.0.0 uses `knowledge-base.json`.

## Can Jira be imported?

Yes, since 1.1.0. A Jira source reads one JQL query (or a set of projects) and turns every issue into
an article: the issue key is the id, the project is the space, the description and comments are
markdown, attachments are files next to the article. With neither projects nor a JQL the import
refuses to start: the query would span the whole Jira.

## Can I import an Obsidian vault?

Yes, since 1.2.0. Point the source at the folder Obsidian opens as a vault, or at its git repository
(with an optional branch, subfolder, and a token or a login and password for a private one). Each
`*.md` note becomes an article:
the vault-relative path is the id, a top-level folder is the space, a frontmatter `title`/`updated`/
`tags` is honoured, `[[wikilinks]]` and relative markdown links become links between articles, and
`![[image.png]]` is copied into `attachments/`. `.obsidian`, `.trash` and `.git` are ignored. A link to
a note that is not part of the run is left as written; it is not silently turned into text.

## Can I import Rocket.Chat channels?

Yes, since 1.4.0. A Rocket.Chat source is the server address, the id of the account that owns a
personal access token, and the token itself. It reads every public channel and every private group
that account belongs to; `--spaces` (or the channel picker on the settings page) narrows the run to
room ids or channel names, with or without `#`.

A thread becomes one article — the opening message is the id, its first line the title, and every
reply joins the body. The messages that started no thread become a digest per channel and UTC day,
id `<roomId>-<YYYY-MM-DD>`, with the threads started that day linked from it. Message text keeps its
markdown, system messages are dropped, and an incremental pass (`--since`) never tombstones.

Three limits are worth knowing. A chat import downloads no files: uploaded files and rich
attachments stay links to the server, so a chat base holds no files and an offline reader cannot
open them. A channel-day is a UTC day, not a local one, so a message near midnight can land in the
neighbouring digest. And one channel is read into memory before its threads and days are written, so
a channel of hundreds of thousands of messages needs memory proportional to it.

## The import is running, the bar reached 100%, and it does not finish. Is it hung?

No. A run has two expensive halves — listing the pages and writing the articles. The counter shows
the half that is running, and the stage is printed next to the bar: "Listing", "Writing articles",
"Building the index". The second half restarts the counter because it counts different units. If the
stage does not change for an hour, press Stop: the articles already written stay, and the manifest
and index are saved.

## Why is an article marked "deprecated" while its page still exists?

That is how the 1.0.0 incremental pass behaved: it saw only what changed and marked everything else
`deprecated`. 1.1.0 fixes that, and a page found in the source becomes `current` again on the next
pass — a full import is enough. The report will show a "Restored from tombstones" line.

## Why doesn't the in-app browser log in with the plugin's credentials?

The browser tab is an isolated Chromium session with its own cookies, and it rejects URLs that
contain a login and password; the Host cannot inject headers into it. Use the default browser for
the original page (Settings → General → “Open chat links in”), where your session already exists.

## Why is Confluence Cloud not supported?

Cloud uses a different authorization flow and a different REST surface. The plugin targets Server
and Data Center; Cloud would be a separate adapter.

## Why was a second import refused?

Imports run one at a time per source. Wait for the running job or stop it; another source can import
in parallel.

## Why does a Jira import refuse to start?

A Jira source needs a project selection or a JQL (`error.noScope`): without one the query would read
the whole instance. Tick projects, write a JQL, or tick "Every visible project".

## My JQL matched nothing — is the base broken?

No. A full query with no result is refused as an error precisely so that one wrong JQL cannot
tombstone every article of the source; an incremental pass with nothing new is a success with zeros.

## Where are the credentials stored?

In the DSH credential store (`%USERPROFILE%\.dsh\.credentials.yaml`), one record per source, never
in the base, never in an exported archive, never in git. The run passes them to the engine through
the environment.

## `kb_status` says "index layout 3: typo correction is off" — what now?

That base was indexed by a release before 1.3.0, so its index carries no vocabulary and search still
works, but literally: a mistyped word is not corrected. Rebuild the base with
`kb.py --kb ~/.dsh/kb/<id> index`, or simply start an import — every import ends with a rebuild. It
takes seconds on a small base and a few minutes on a large one, and the articles themselves are never
touched. Until then the base answers strictly, so nothing is broken.

## The server's certificate has expired — can I still import?

Yes, if you accept the risk. Open the source and tick **Ignore TLS certificate errors**: the
"Check connection" button and the import then accept the certificate, and the page warns while the
box is on. From the CLI the same choice is `kb.py fetch … --insecure`. The traffic stays encrypted,
but the server's identity is no longer verified, so this is for an internal host you trust — renew
or reissue the certificate and turn the switch back off.

## The import stopped with HTTP 429 "too many requests" — what now?

The articles already written stay. Since 1.4.2 the reader waits out the delay the server names and
retries, then keeps a wider spacing, so a big first import is slow but completes; the waits appear in
the job log as `rate limited: waiting N s`. If the server still refuses, run the import again, import
fewer channels at a time, or start with an incremental pass — it asks only for what was posted since
the last success.
