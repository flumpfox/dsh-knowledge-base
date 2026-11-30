#!/usr/bin/env python3
"""External knowledge sources -> markdown knowledge base.

Confluence HTML export, Confluence REST API, Jira REST API 2 and Obsidian vaults
(a local folder, or a git repository mirror) all land in one corpus through the
same writer.

Stdlib only (git is an external command, used only for an Obsidian git source).
Commands:
  import  --zip FILE [--kb DIR] [--base-url URL] [--spaces KEYS] [--progress] [--dry-run]
  import  --kind obsidian --vault DIR [--kb DIR] [--spaces KEYS] [--progress] [--dry-run]
  inspect --zip FILE | --vault DIR | --git URL [--ref REF] [--json]
  fetch   --url URL --token TOKEN [--spaces KEYS] [--since DATE] [--progress] [--save-zip FILE]
  fetch   --kind obsidian --url GIT_URL [--ref REF] [--path SUBDIR] [--progress]
  index   [--kb DIR]
  search  QUERY... [--kb DIR] [-n 10] [--space S] [--status S] [--fuzzy] [--json] [--reuse-index]
  get     ID [--kb DIR]
  audit   [--kb DIR] [--stale] [--json] [--months N]
  stats   [--kb DIR]
  pack    --out FILE [--meta FILE] [--json]      portable base archive
  unpack  --archive FILE [--check] [--json]      restore a portable base archive

`--progress` prints `PROGRESS <done>/<total> <space>` lines on stderr, one per
page; it is the contract the DSH plugin parses and the tests assert.

The base directory holds:
  INDEX.md              generated table of contents
  MANIFEST.jsonl        one row per imported page (diffing source of truth)
  <space>/<slug>--<id>.md
  attachments/<pageid>/...
  raw/<stamp>/          extracted export (input archive)
  kb.sqlite             search index (derived, rebuildable)
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import http.client
import json
import os
import posixpath
import re
import shutil
import signal
import sqlite3
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

try:  # Cyrillic output on legacy Windows consoles
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# --------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------

VERSION = "1.4.2"

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}

# tags whose end may be implied by the next start tag
AUTO_CLOSE = {
    "li": ("li",),
    "p": ("p",),
    "td": ("td", "th"),
    "th": ("td", "th"),
    "tr": ("tr", "td", "th"),
    "option": ("option",),
    "dt": ("dt", "dd"),
    "dd": ("dt", "dd"),
}

# block-level start tags that terminate an open <p>
BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
    "li", "main", "nav", "ol", "p", "pre", "section", "table", "ul",
}

INLINE_TAGS = {
    "a", "br", "code", "strong", "b", "em", "i", "span", "img", "s", "del",
    "sup", "sub", "mark", "u", "time", "label", "font", "input",
}

NOISE_IDS = {    "breadcrumb-section", "footer", "comments-section", "comment-section",
    "page-metadata", "navigation", "header", "sidebar", "search",
    "action-menu", "editPageLink", "comments", "likes-and-labels",
    "page-history", "content-metadata", "labels-section",
}

NOISE_CLASS_RE = re.compile(
    r"(?<![a-z-])(toc-macro|childpages-macro|breadcrumbs?|page-metadata|"
    r"ia-|aui-header|navigation|footer|comments?-section|hidden|screen-reader-only|"
    r"assistive|editor-inline-comment|inline-comment-marker|"
    r"confluence-anchor-link|anchor-link)(?![a-z-])",
    re.I,
)

# macros that are containers, not documents
SKIP_MACRO_RE = re.compile(
    r"(toc-macro|childpages-macro|children-macro|page-index|recently-updated|"
    r"contentbylabel|blog-posts|popular-labels|spaces-list)", re.I)

INFO_RE = re.compile(r"confluence-information-macro-(note|warning|information|tip|info)", re.I)
INFO_LABEL = {"note": "NOTE", "warning": "WARNING", "information": "NOTE",
              "tip": "TIP", "info": "NOTE"}

DATE_PATTERNS = [
    re.compile(r"(\d{4})-(\d{2})-(\d{2})"),
    re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})"),
]

RU_MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "май": 5, "мая": 5, "июн": 6,
    "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}
EN_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

FM_PRESERVE = ("status", "owner", "review_after", "tags", "notes",
               "supersedes", "superseded_by", "volatile", "pin")

#: The note the tombstone pass writes. A page that is back in the source gets this
#: text removed; any other note is the author's and stays.
GONE_NOTES = (
    "Source page no longer present in the export.",
    "Source issue no longer matches the query.",
    "Source note no longer present in the vault.",
)

#: Folders an Obsidian vault treats as tooling, not as notes. `.obsidian` holds
#: settings and plugins, `.trash` is the deleted bin, the rest belong to version
#: control or other tools; none of them is a knowledge article.
VAULT_SKIP_DIRS = {
    ".obsidian", ".trash", ".git", ".hg", ".svn", ".stfolder", ".stversions",
    "node_modules", "__pycache__", ".venv", "venv",
}

#: A note bigger than this is not a note: reading it would stall the import and
#: the body would not fit a useful article. Such files are reported and skipped.
VAULT_MAX_NOTE_BYTES = 8 * 1024 * 1024

#: `[[target|alias]]`, `[[target#heading]]`, `![[image.png]]`, and the markdown
#: `[text](path)` / `![alt](image.png "title")` form, in one pass so a rewritten
#: wikilink is never read back as a markdown link.
VAULT_LINK_RE = re.compile(
    r"(?P<embed>!?)\[\[(?P<wiki>[^\]\n]+?)\]\]"
    r"|(?P<bang>!?)\[(?P<text>[^\]\n]*)\]\(\s*(?P<href>[^()\s]+)(?:\s+\"(?P<title>[^\"]*)\")?\s*\)"
)

# bump when the search index layout or its text preprocessing changes
FTS_VERSION = 4

SIGNAL_PATTERNS = {
    "ipv4": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    "version": re.compile(r"\b\d+\.\d+(?:\.\d+)?\b"),
    "url": re.compile(r"https?://[^\s)\]]+"),
    "path": re.compile(r"(?<!\w)(?:/(?:etc|var|opt|usr|home|srv)/[\w./-]+)"),
}

SAFE_SCALAR = re.compile(r"^(?![-?:,\[\]{}#&*!|>'\"%@`\s])[^:#\[\]{}\",]*$")
SAFE_KEY = re.compile(r"^[a-z][a-z0-9_]*$")


# --------------------------------------------------------------------------
# machine-readable progress (stderr contract, see --progress)
# --------------------------------------------------------------------------

PROGRESS_PREFIX = "PROGRESS "


class Progress:
    """Emit `PROGRESS <done>/<total> <space>` lines on stderr when enabled.

    The format is part of the CLI contract: the DSH plugin parses exactly these
    lines to drive its progress bar and is covered by tests, so keep the prefix,
    the order of the fields, and one line per page. `total` counts pages: HTML
    files in an archive, the `totalSize` of the CQL page search for `fetch`.

    `total` may be 0 when the server reports no `totalSize`; readers then show
    a count without a percentage instead of inventing a denominator.
    """

    def __init__(self, enabled: bool = False, total: int = 0, space: str = "") -> None:
        self.enabled = bool(enabled)
        self.total = max(int(total or 0), 0)
        self.done = 0
        self.space = space or ""

    def start(self, total: int, space: str = "") -> None:
        self.total = max(int(total or 0), 0)
        self.done = 0
        self.space = space or ""
        self.emit()

    def tick(self, space: str | None = None, done: int | None = None) -> None:
        self.done = int(done) if done is not None else self.done + 1
        if space is not None:
            self.space = space
        self.emit()

    def finish(self) -> None:
        """Close the run: a listing that completed consumed every page it counted."""
        if self.total and self.done != self.total:
            self.done = self.total
            self.emit()

    def emit(self) -> None:
        if not self.enabled:
            return
        line = f"{PROGRESS_PREFIX}{self.done}/{self.total}"
        if self.space:
            line += f" {self.space}"
        print(line, file=sys.stderr, flush=True)


NO_PROGRESS = Progress(False)

# --------------------------------------------------------------------------
# cancellation
# --------------------------------------------------------------------------

#: Set by the SIGTERM handler. A long import finishes the page it is on, writes
#: the manifest for everything already on disk and exits; a second signal kills
#: the process the old way.
CANCEL = threading.Event()

#: A file the Host creates to ask for a stop. Signals do not exist on Windows —
#: `kill` there is TerminateProcess, which no handler can intercept — so the
#: cross-platform way to stop a run is to look for this file between pages.
CANCEL_FILE: Path | None = None


class PartialStream(RuntimeError):
    """Raised inside a page iterator when a cancel stops the run before the end."""


def cancelled() -> bool:
    if CANCEL.is_set():
        return True
    return bool(CANCEL_FILE is not None and CANCEL_FILE.exists())


def clear_cancel_file() -> None:
    """Remove the stop request this run obeyed, so the next one is not stopped by it."""
    if CANCEL_FILE is None:
        return
    try:
        CANCEL_FILE.unlink()
    except OSError:
        pass


def install_cancel_handler(cancel_file: str | Path | None = None) -> None:
    """Make a run stoppable without losing what it already wrote.

    The Host asks for a stop in whichever way the platform allows: by creating a
    marker file, and on POSIX also with SIGTERM. Either way the run stops at the
    next page boundary, writes the manifest, `INDEX.md` and the FTS index for what
    is done, and reports itself as cancelled. On Windows a signal would kill the
    process outright, before any of that could happen, which is why the marker
    exists.
    """
    global CANCEL_FILE
    if cancel_file:
        CANCEL_FILE = Path(cancel_file)

    def handler(signum, frame):
        if CANCEL.is_set():
            raise SystemExit(130)
        CANCEL.set()
        print("cancel requested: stopping after the current page", file=sys.stderr, flush=True)

    try:
        signal.signal(signal.SIGTERM, handler)
    except (ValueError, OSError, AttributeError):
        # Not the main thread, or a platform without SIGTERM: the marker still works.
        pass


def phase(name: str) -> None:
    """Announce the stage of a long run: `PHASE <name>` on stderr.

    The Host shows it next to the progress bar, because a bar that reached its
    total while articles are still being written reads as a hung import.
    """
    print(f"PHASE {name}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# tiny YAML subset (frontmatter only)
# --------------------------------------------------------------------------

def yaml_scalar(v) -> str:
    s = str(v)
    if s == "":
        return '""'
    if SAFE_SCALAR.match(s) and s.lower() not in ("null", "true", "false", "yes", "no", "on", "off"):
        return s
    return json.dumps(s, ensure_ascii=False)


def fm_dump(data: dict) -> str:
    lines = ["---"]
    for k, v in data.items():
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            lines.append(f"{k}: [" + ", ".join(json.dumps(str(x), ensure_ascii=False) for x in v) + "]")
        else:
            lines.append(f"{k}: {yaml_scalar(v)}")
    lines.append("---")
    return "\n".join(lines)


def fm_parse(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    head = text[3:end]
    body = text[end + 4:]
    data = {}
    lines = head.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if not SAFE_KEY.match(k):
            continue
        if v.startswith("["):
            try:
                data[k] = [str(x) for x in json.loads(v)]
            except Exception:
                data[k] = [x.strip().strip('"') for x in v.strip("[]").split(",") if x.strip()]
        elif v.startswith('"'):
            try:
                data[k] = json.loads(v)
            except Exception:
                data[k] = v.strip('"')
        elif v == "":
            # Obsidian writes lists in block form far more often than inline:
            # `tags:` followed by `  - one` lines. Read them, or every tag is lost.
            items = []
            while index < len(lines):
                item = lines[index].strip()
                if not item:
                    index += 1
                    continue
                match = re.match(r"^-\s+(.+)$", item)
                if not match:
                    break
                items.append(match.group(1).strip().strip('"').strip("'"))
                index += 1
            data[k] = items if items else ""
        else:
            data[k] = v
    return data, body.lstrip("\n")


# --------------------------------------------------------------------------
# DOM
# --------------------------------------------------------------------------

class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs=None, parent=None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children = []
        self.parent = parent

    def get(self, name, default=""):
        return self.attrs.get(name) or default

    @property
    def cls(self) -> str:
        return (self.attrs.get("class") or "").strip()

    def __repr__(self):
        return f"<{self.tag} {self.cls or self.get('id')}>"


class DomParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.stack = [self.root]
        self.open_tags = ["#root"]

    def handle_starttag(self, tag, attrs):
        # HTML allows omitting </li>, </p>, </td>; Confluence exports rely on it.
        # A block element always terminates an open paragraph, and a new list item
        # or table cell terminates the previous one.
        if len(self.stack) > 1 and self.stack[-1].tag == "p" and tag in BLOCK_TAGS:
            self.stack.pop()
        for implied in AUTO_CLOSE.get(tag, ()):
            if len(self.stack) > 1 and self.stack[-1].tag == implied:
                self.stack.pop()
                break
        node = Node(tag, {k: (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag in VOID:
            return
        self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag, {k: (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse_html(text: str) -> Node:
    p = DomParser()
    p.feed(text)
    p.close()
    return p.root


def find_all(node, pred, limit=100000):
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        if not isinstance(n, str):
            if pred(n):
                out.append(n)
            stack.extend(reversed(n.children))
    return out[:limit]


def find_first(node, pred):
    for n in find_all(node, pred, limit=20000):
        return n
    return None


def text_of(node) -> str:
    parts, stack = [], [node]
    while stack:
        n = stack.pop()
        if isinstance(n, str):
            parts.append(n)
        elif n.tag == "br":
            parts.append("\n")
        else:
            stack.extend(reversed(n.children))
    return "".join(parts)


def has_ancestor(node, tags):
    p = node.parent
    while p is not None:
        if p.tag in tags:
            return True
        p = p.parent
    return False


def to_html(node) -> str:
    if isinstance(node, str):
        return node.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    attrs = "".join(f' {k}="{v}"' for k, v in node.attrs.items() if k not in ("style",))
    inner = "".join(to_html(c) for c in node.children)
    if node.tag in VOID:
        return f"<{node.tag}{attrs}>"
    return f"<{node.tag}{attrs}>{inner}</{node.tag}>"


# --------------------------------------------------------------------------
# renderer: DOM -> markdown
# --------------------------------------------------------------------------

def dedent_block(raw: str) -> str:
    """Remove the common indentation HTML formatting adds to preformatted text."""
    lines = raw.replace("\r\n", "\n").replace("\xa0", " ").split("\n")
    indents = [len(ln) - len(ln.lstrip(" ")) for ln in lines if ln.strip()]
    cut = min(indents) if indents else 0
    return "\n".join(ln[cut:] if ln.strip() else "" for ln in lines)


class Renderer:
    def __init__(self, id_map: dict, page_id: str, attachments: dict, page_rel: str = "",
                 origin: str = "confluence"):
        self.id_map = id_map          # source page id -> relative md path
        self.page_id = page_id
        self.page_rel = page_rel      # this article's path inside the KB
        self.attachments = set(attachments)  # absolute-ish member names
        self.used_attachments = set()
        # Scheme of the placeholder a link that has no local counterpart keeps:
        # `confluence:pageId=…` for a wiki page, `jira:/browse/…` for an issue.
        self.origin = origin

    # ---- helpers -------------------------------------------------------
    def is_noise(self, n: Node) -> bool:
        if n.tag in ("script", "style", "noscript", "meta", "link", "head"):
            return True
        if n.get("id").lower() in NOISE_IDS:
            return True
        if SKIP_MACRO_RE.search(n.cls) or SKIP_MACRO_RE.search(n.get("id")):
            return True
        if NOISE_CLASS_RE.search(n.cls):
            return True
        style = n.get("style").replace(" ", "").lower()
        if "display:none" in style:
            return True
        return False

    @staticmethod
    def norm(text: str) -> str:
        return re.sub(r"\s+", " ", text)

    def raw(self, n) -> str:
        return "".join(c if isinstance(c, str) else (c if c.tag != "br" else "\n")
                       for c in [n]) if isinstance(n, str) else text_of(n)

    # ---- inline --------------------------------------------------------
    def inline(self, node) -> str:
        parts = []
        for ch in node.children:
            parts.append(self.inline_node(ch))
        return "".join(parts)

    def inline_node(self, n) -> str:
        if isinstance(n, str):
            return self.norm(n)
        t = n.tag
        if t == "br":
            return "  \n"
        if self.is_noise(n):
            return ""
        if t == "code":
            code = self.norm_preserve(n)
            if not code:
                return ""
            return "`" + code + "`"
        if t in ("strong", "b"):
            inner = self.inline(n).strip()
            return f"**{inner}**" if inner else ""
        if t in ("em", "i"):
            inner = self.inline(n).strip()
            return f"*{inner}*" if inner else ""
        if t in ("del", "s", "strike"):
            inner = self.inline(n).strip()
            return f"~~{inner}~~" if inner else ""
        if t in ("sup", "sub"):
            inner = self.inline(n).strip()
            return f"^{inner}^" if t == "sup" else f"~{inner}~"
        if t == "a":
            return self.link(n)
        if t == "img":
            return self.image(n)
        if t == "input":
            return ""
        if t == "time":
            inner = self.inline(n).strip()
            return inner or n.get("datetime")
        return self.inline(n)

    @staticmethod
    def norm_preserve(n) -> str:
        return text_of(n).strip().replace("\n", " ")

    def link(self, n: Node) -> str:
        text = self.inline(n).strip()
        href = n.get("href").strip()
        cls = n.cls.lower()
        if "confluence-userlink" in cls or "user-mention" in cls:
            return f"@{text}" if text else ""
        if "status-macro" in cls or "aui-lozenge" in cls:
            return f"`{text}`" if text else ""
        if not href or href.startswith("#") or href.lower().startswith("javascript"):
            return text
        target = self.resolve_href(href)
        if not text:
            text = target
        return f"[{text}]({target})"

    def resolve_href(self, href: str) -> str:
        # An absolute address is already usable: keep it. Rewriting one used to turn
        # a wiki link into `confluence:/browse/…`, and a Jira link in a wiki page into
        # a placeholder that nothing resolves.
        if href.startswith(("http://", "https://", "mailto:")):
            return href
        m = re.search(r"pageId=(\d+)", href)
        pid = m.group(1) if m else None
        if not pid:
            m = re.search(r"(?<!\d)(\d{3,})\.html?$", href)
            pid = m.group(1) if m else None
        if pid and pid != self.page_id:
            rel = self.id_map.get(pid)
            if rel:
                return self.rel_link(rel)
            return f"{self.origin}:pageId={pid}"
        if pid == self.page_id:
            return ""
        # A Jira issue key is the page id of a Jira source, so an issue link
        # becomes a local link the same way a wiki page link does.
        issue = re.search(r"/browse/([A-Za-z][A-Za-z0-9_]*-\d+)", href)
        if issue:
            key = issue.group(1)
            if key == self.page_id:
                return ""
            rel = self.id_map.get(key)
            return self.rel_link(rel) if rel else f"{self.origin}:/browse/{key}"
        if href.startswith("/"):
            # server-side action links (createpage.action, download attachments…)
            # have no local counterpart; mark instead of pretending they resolve
            return f"{self.origin}:" + href
        return href

    def rel_link(self, target_rel: str) -> str:
        # links stay correct even when spaces live in different directories
        start = str(PurePosixPath(self.page_rel).parent) if self.page_rel else "."
        try:
            return posixpath.relpath(target_rel, start=start)
        except ValueError:
            return target_rel

    def image(self, n: Node) -> str:
        src = n.get("src").strip()
        alt = self.norm(n.get("alt") or n.get("title") or "").strip()
        if not src:
            return alt
        clean = src.split("?")[0]        # /download/attachments/1/x.png?version=2
        low = clean.lower()
        if "emoticon" in n.cls.lower() or "icons/" in low:
            return alt
        m = re.search(r"(?:^|/)(?:download/)?(?:attachments|thumbnails)/([A-Za-z0-9._-]+)/(.+)$", clean,
                      re.I)
        if m:
            pid = m.group(1)
            # Confluence URL-encodes the title in the src ("%3A" for a colon) and
            # the file on disk is the sanitized form of the decoded name.
            raw_name = urllib.parse.unquote(PurePosixPath(m.group(2)).name)
            name = safe_component(raw_name)
            self.used_attachments.add(f"{pid}/{name}")
            return f"![{alt}](../attachments/{pid}/{name})"
        if low.startswith(("http://", "https://")):
            return f"![{alt}]({src})"
        if low.startswith("data:"):
            return f"*[inline image omitted]*"
        return f"![{alt}]({src})"

    # ---- blocks --------------------------------------------------------
    def block(self, node) -> str:
        if isinstance(node, str):
            txt = self.norm(node).strip()
            return txt
        if self.is_noise(node):
            return ""
        t = node.tag

        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            inner = self.inline(node).strip()
            return f"{'#' * int(t[1])} {inner}" if inner else ""

        if t == "p":
            inner = self.inline(node).strip()
            return inner

        if t in ("ul", "ol"):
            return self.render_list(node)

        if t == "pre":
            return self.render_pre(node)

        if t == "table":
            return self.render_table(node)

        if t == "blockquote":
            inner = self.blocks(node)
            return "\n".join("> " + ln if ln else ">" for ln in inner.splitlines())

        if t == "hr":
            return "---"

        if t == "img":
            img = self.image(node)
            return img

        if t == "details":
            return self.render_details(node)

        if t == "div" or t == "section" or t == "article" or t == "main":
            return self.render_div(node)

        if t == "a":
            return self.link(node)

        if t in ("span", "code", "strong", "b", "em", "i", "s", "del",
                 "sup", "sub", "time", "label", "button", "font", "u", "mark"):
            inner = self.inline(node).strip()
            return inner

        if t == "iframe":
            src = node.get("src")
            return f"*[embedded: {src}]*" if src else ""

        # unknown element: keep its children
        return self.blocks(node)

    def blocks(self, node) -> str:
        out = []
        for ch in node.children:
            s = self.block(ch)
            if s and s.strip():
                out.append(s.strip("\n"))
        return "\n\n".join(out)

    # ---- div macros ----------------------------------------------------
    def render_div(self, n: Node) -> str:
        cls = n.cls
        # Mermaid diagrams keep their source only in a hidden element; the rendered
        # image needs a licence. Preserving the source text is the only way to keep it.
        if "mermaid" in cls:
            src = find_first(n, lambda x: "mermaid-content" in x.cls)
            raw = dedent_block(text_of(src if src is not None else n).strip("\n"))
            if not raw.strip():
                return ""
            fence = "```"
            while fence in raw:
                fence += "`"
            return f"{fence}mermaid\n{raw}\n{fence}"

        m = INFO_RE.search(cls)
        if m:
            kind = INFO_LABEL.get(m.group(1).lower(), "NOTE")
            title_node = find_first(n, lambda x: "title" in x.cls.split())
            title = self.inline(title_node).strip() if title_node else ""
            body_node = find_first(n, lambda x: "macro-body" in x.cls) or n
            body = self.blocks(body_node)
            label = f"[!{kind}]"
            head = f"> {label}" + (f" {title}" if title else "")
            lines = [head]
            for ln in body.splitlines():
                lines.append("> " + ln if ln.strip() else ">")
            return "\n".join(lines)

        if INFO_RE.search(cls) or "aui-message" in cls:
            body = self.blocks(n)
            return self.to_callout("NOTE", "", body)

        if "expand-container" in cls:
            return self.render_details(n)

        if "code" in cls.split() or "preformatted" in cls:
            pre = find_first(n, lambda x: x.tag == "pre")
            if pre is not None:
                return self.render_pre(pre)

        if "panel" in cls.split():
            title_node = find_first(n, lambda x: "panelHeader" in x.cls or "title" in x.cls.split())
            title = self.inline(title_node).strip() if title_node else ""
            body_node = find_first(n, lambda x: "panelContent" in x.cls) or n
            body = self.blocks(body_node)
            head = f"**{title}**" if title else ""
            return "\n\n".join(x for x in (head, body) if x)

        if "jira-issue" in cls or "jiraissues" in cls:
            return "*[Jira macro not exported]*"

        if "drawio" in cls or "gliffy" in cls:
            body = self.blocks(n)
            return body or "*[diagram macro without preview]*"

        if "include" in cls and "macro" in cls:
            body = self.blocks(n)
            return body

        return self.blocks(n)

    def to_callout(self, kind: str, title: str, body: str) -> str:
        head = f"> [!{kind}]" + (f" {title}" if title else "")
        lines = [head]
        for ln in body.splitlines():
            lines.append("> " + ln if ln.strip() else ">")
        return "\n".join(lines)

    def render_details(self, n: Node) -> str:
        ctrl = find_first(n, lambda x: "expand-control-text" in x.cls or "summary" in x.cls)
        title = self.inline(ctrl).strip() if ctrl else (n.get("data-title") or "Details")
        content = find_first(n, lambda x: "expand-content" in x.cls or x.tag == "details")
        if content is not None and content is not n:
            body = self.blocks(content)
        else:
            body = self.blocks(n)
        if not body.strip():
            return ""
        return f"<details>\n<summary>{title}</summary>\n\n{body}\n\n</details>"

    # ---- lists ---------------------------------------------------------
    def render_list(self, n: Node, depth: int = 0) -> str:
        ordered = n.tag == "ol"
        lines = []
        idx = 1
        for li in n.children:
            if isinstance(li, str):
                continue
            if li.tag != "li":
                continue
            marker = f"{idx}." if ordered else "-"
            idx += 1
            indent = "  " * depth
            prefix = f"{indent}{marker} "
            checkbox = find_first(li, lambda x: x.tag == "input" and x.get("type").lower() == "checkbox")
            checked = False
            if "checked" in li.attrs or (checkbox is not None and "checked" in checkbox.attrs):
                checked = True
            body_parts, nested = [], []
            for ch in li.children:
                if isinstance(ch, str):
                    if ch.strip():
                        body_parts.append(self.norm(ch))
                    continue
                if ch.tag in ("ul", "ol"):
                    nested.append(ch)
                elif ch.tag == "input":
                    continue
                else:
                    s = self.block(ch)
                    if s.strip():
                        body_parts.append(s.strip())
            text = " ".join(body_parts).strip()
            text = re.sub(r"\s+", " ", text)
            if checkbox is not None:
                prefix = f"{indent}- [{'x' if checked else ' '}] "
            if not text and not nested:
                continue
            lines.append(prefix + text)
            for sub in nested:
                sub_md = self.render_list(sub, depth + 1)
                if sub_md.strip():
                    lines.extend(sub_md.splitlines())
        return "\n".join(lines)

    # ---- code ----------------------------------------------------------
    def code_lang(self, pre: Node) -> str:
        params = pre.get("data-syntaxhighlighter-params")
        if params:
            m = re.search(r"brush:\s*([A-Za-z0-9+#-]+)", params)
            if m:
                return m.group(1).lower()
        lang = pre.get("data-code-lang") or pre.get("lang")
        if lang:
            return lang.lower()
        code = find_first(pre, lambda x: x.tag == "code")
        if code is not None:
            m = re.search(r"language-([A-Za-z0-9+#-]+)", code.cls, re.I)
            if m:
                return m.group(1).lower()
        m = re.search(r"(?:syntaxhighlighter|code)-([a-z]{2,12})", pre.cls, re.I)
        if m:
            return m.group(1).lower()
        return ""

    def render_pre(self, n: Node) -> str:
        raw = text_of(n)
        raw = dedent_block(raw.replace("\r\n", "\n").replace("\xa0", " "))
        raw = raw.strip("\n")
        if not raw.strip():
            return ""
        fence = "```"
        while fence in raw:
            fence += "`"
        lang = self.code_lang(n)
        return f"{fence}{lang}\n{raw}\n{fence}"

    # ---- tables --------------------------------------------------------
    def table_rows(self, n: Node):
        rows = []
        for tr in find_all(n, lambda x: x.tag == "tr"):
            if has_ancestor(tr, {"table"}) and tr.parent is not None and tr.parent.parent is not n:
                # nested table row
                if not any(a is n for a in self._ancestors(tr)):
                    continue
            cells = []
            for c in tr.children:
                if isinstance(c, str) or c.tag not in ("td", "th"):
                    continue
                cells.append(c)
            if cells:
                rows.append((tr, cells))
        return rows

    @staticmethod
    def _ancestors(n):
        out, p = [], n.parent
        while p is not None:
            out.append(p)
            p = p.parent
        return out

    def render_table(self, n: Node) -> str:
        rows = self.table_rows(n)
        if not rows:
            return ""
        complex_table = False
        for tr, cells in rows:
            for c in cells:
                if c.get("colspan") not in ("", "1") or c.get("rowspan") not in ("", "1"):
                    complex_table = True
                if find_first(c, lambda x: x.tag in ("table", "pre", "div")):
                    complex_table = True
        if complex_table:
            return to_html(n)

        def cell_text(c: Node) -> str:
            kids = [ch for ch in c.children if not isinstance(ch, str)]
            # A cell holding only inline markup must stay one line, otherwise
            # "code, code, code" turns into a column of <br> fragments.
            if all(k.tag in INLINE_TAGS for k in kids):
                txt = self.inline(c)
            else:
                txt = self.blocks(c)
            txt = txt.replace("|", "\\|")
            txt = re.sub(r"\s*\n+\s*", "<br>", txt.strip())
            return txt

        grid = [[cell_text(c) for c in cells] for _, cells in rows]
        width = max(len(r) for r in grid)
        grid = [r + [""] * (width - len(r)) for r in grid]
        header = grid[0]
        body = grid[1:]
        out = ["| " + " | ".join(header) + " |",
               "| " + " | ".join("---" for _ in header) + " |"]
        for r in body:
            out.append("| " + " | ".join(r) + " |")
        return "\n".join(out)


def read_html_file(path: Path) -> str:
    """Decode an exported page, honouring its declared charset.

    Old exports are windows-1251 more often than one would like, and a wrong
    guess turns every Cyrillic title into replacement characters.
    """
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "replace")
    probe = raw[:2048].decode("ascii", "ignore").lower()
    m = re.search(r'charset\s*=\s*["\']?([\w-]+)', probe)
    enc = m.group(1) if m else "utf-8"
    try:
        return raw.decode(enc, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


# --------------------------------------------------------------------------
# page discovery / metadata
# --------------------------------------------------------------------------

def meta_content(dom: Node, name: str) -> str:
    for m in find_all(dom, lambda x: x.tag == "meta"):
        if m.get("name").lower() == name.lower():
            return m.get("content").strip()
    return ""


def canonical_url(dom: Node) -> str:
    for link in find_all(dom, lambda x: x.tag == "link" and "canonical" in x.get("rel").lower()):
        href = link.get("href").strip()
        if href:
            return href
    return ""


def content_root(dom: Node):
    for pred in (
        lambda x: x.get("id") == "main-content",
        lambda x: "wiki-content" in x.cls,
        lambda x: x.get("id") == "content",
        lambda x: x.tag == "body",
    ):
        found = find_first(dom, pred)
        if found is not None:
            return found
    return dom


def _iso(y, mo, d) -> str:
    try:
        return dt.date(int(y), int(mo), int(d)).isoformat()
    except (ValueError, TypeError):
        return ""


def parse_date_text(raw: str) -> str:
    """Find a date in the free-form 'last modified' sentence of an export."""
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", raw)
    if m and _iso(*m.groups()):
        return _iso(*m.groups())
    m = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", raw)
    if m:
        d, mo, y = m.groups()
        if _iso(y, mo, d):
            return _iso(y, mo, d)
    m = re.search(r"([А-Яа-яЁё]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})", raw)
    if m:
        mo = RU_MONTHS.get(m.group(1).lower()[:3])
        if mo and _iso(m.group(3), mo, m.group(2)):
            return _iso(m.group(3), mo, m.group(2))
    m = re.search(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})", raw)
    if m:
        mo = EN_MONTHS.get(m.group(1).lower()[:3])
        if mo and _iso(m.group(3), mo, m.group(2)):
            return _iso(m.group(3), mo, m.group(2))
    return ""


def find_date(dom: Node) -> str:
    for t in find_all(dom, lambda x: x.tag == "time" and x.get("datetime")):
        found = parse_date_text(t.get("datetime"))
        if found:
            return found
    for node in find_all(dom, lambda x: x.get("id") in ("page-metadata", "content-metadata")
                         or "page-metadata" in x.cls or "last-modified" in x.cls):
        raw = text_of(node)
        lower = raw.lower()
        for marker in ("last modified", "последнее изменение", "изменён", "изменен", "обновлено"):
            idx = lower.find(marker)
            if idx >= 0:
                found = parse_date_text(raw[idx:])
                if found:
                    return found
        found = parse_date_text(raw)
        if found:
            return found
    return ""


def slugify(text: str, limit: int = 70) -> str:
    s = text.lower().replace("ё", "е")
    s = re.sub(r"[^\w\s.-]", "", s, flags=re.UNICODE)
    s = re.sub(r"[\s_.]+", "-", s).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return (s[:limit].rstrip("-") or "page")


def space_slug(name: str) -> str:
    s = re.sub(r"[^\w\s.-]", "", (name or "").lower(), flags=re.UNICODE)
    s = re.sub(r"[\s_.]+", "-", s).strip("-")
    s = s or "unsorted"
    # These two names are the base's own directories (raw input, attachments);
    # a source with such a space would write articles where the index and the
    # exporter never look.
    if s in ("raw", "attachments"):
        s = f"space-{s}"
    return s


def signal_counts(text: str) -> dict:
    out = {}
    for name, pat in SIGNAL_PATTERNS.items():
        n = len(pat.findall(text))
        if n:
            out[name] = n
    return out


# --------------------------------------------------------------------------
# KB paths
# --------------------------------------------------------------------------

def dsh_home() -> Path:
    """DSH's knowledge-base home: `KB_DIR`, else `~/.dsh/kb`."""
    env = os.environ.get("KB_DIR")
    if env:
        return Path(env)
    home = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
    return home / ".dsh" / "kb"


def default_kb() -> Path:
    """The base used when `--kb` is omitted.

    `KB_HOME` wins (tests and scripts use it); otherwise the registry's default
    source; otherwise a clear error instead of a guessed path.
    """
    env = os.environ.get("KB_HOME")
    if env:
        return Path(env)
    home = dsh_home()
    try:
        data = json.loads((home / "knowledge-sources.json").read_text(encoding="utf-8"))
    except Exception:
        data = None
    if isinstance(data, dict):
        default_id = str(data.get("defaultId") or "")
        if default_id:
            for source in data.get("sources") or []:
                if isinstance(source, dict) and str(source.get("id") or "") == default_id:
                    return home / default_id
    raise SystemExit(
        "kb.py: no knowledge base configured. Pass --kb, or create a source in "
        "Settings → Knowledge base."
    )


def kb_layout(kb: Path) -> dict:
    return {
        "kb": kb,
        "index": kb / "INDEX.md",
        "manifest": kb / "MANIFEST.jsonl",
        "db": kb / "kb.sqlite",
        "attachments": kb / "attachments",
        "raw": kb / "raw",
    }


def load_manifest(path: Path) -> dict:
    data = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("id"):
                data[str(row["id"])] = row
    return data


def write_manifest(path: Path, rows: dict):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for rid in sorted(rows, key=lambda x: (rows[x].get("space", ""), rows[x].get("path", ""))):
            f.write(json.dumps(rows[rid], ensure_ascii=False, sort_keys=True) + "\n")
    tmp.replace(path)


# --------------------------------------------------------------------------
# import
# --------------------------------------------------------------------------

# Windows forbids these in a file name; the same characters are unsafe for a
# portable corpus on every platform, so one rule serves both.
UNSAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10)),
}


def safe_component(name: str, fallback: str = "_") -> str:
    """A single path component every supported filesystem accepts.

    Confluence happily keeps `image 21:0:24.png` as an attachment title, and a zip
    made from those pages carries the colon through — `open()` then fails with
    EINVAL on Windows. The same rule is applied when extraction writes a member
    and when a rendered article links to that attachment, so the link and the file
    on disk keep the same spelling.
    """
    cleaned = UNSAFE_NAME_RE.sub("_", str(name)).strip()
    cleaned = cleaned.rstrip(". ")
    if not cleaned:
        return fallback
    stem = cleaned.split(".", 1)[0].lower()
    if stem in RESERVED_NAMES:
        cleaned = "_" + cleaned
    if len(cleaned) > 120:
        head, dot, ext = cleaned.rpartition(".")
        if dot and 0 < len(ext) <= 12:
            cleaned = head[:120 - len(ext) - 1] + "." + ext
        else:
            cleaned = cleaned[:120]
    return cleaned or fallback


def fs_path(path: Path) -> str:
    """An openable path, escaping the 260-character limit on Windows."""
    text = str(path)
    if os.name == "nt" and len(text) > 240 and not text.startswith("\\\\?\\"):
        return "\\\\?\\" + os.path.abspath(text)
    return text


def remove_tree(path: Path) -> None:
    """Remove a tree even when git made its objects read-only.

    Windows keeps a read-only attribute on `.git/objects` files, and `rmtree` then
    fails with EPERM halfway through: a deleted source would leave its mirror in
    the knowledge-base directory. Clear the attribute and retry per entry.
    """
    if not path.exists():
        return

    def force(func, target, _exc):
        try:
            # Add write permission instead of replacing the mode: a directory
            # needs its execute bit, and replacing the mode with S_IWRITE alone
            # would make it untraversable on POSIX.
            current = os.stat(target).st_mode
            os.chmod(target, current | stat.S_IWUSR | stat.S_IREAD)
            func(target)
        except OSError:
            pass

    shutil.rmtree(path, onerror=force)


def extract_zip(zip_path: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        members = zf.infolist()
        for m in members:
            name = m.filename
            if name.endswith("/"):
                continue
            # Exports may contain absolute or traversing paths ("/", "../x");
            # keep every entry inside the destination.
            parts = [p for p in PurePosixPath(name.replace("\\", "/")).parts
                     if p not in ("", ".", "..", "/")]
            if not parts:
                continue
            # Attachment titles are not necessarily valid file names; both the
            # archive we generate and an archive a user made may carry them.
            parts = [safe_component(part) for part in parts]
            target = dest.joinpath(*parts)
            if not str(target.resolve()).startswith(str(root)):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(m) as src, open(fs_path(target), "wb") as out:
                shutil.copyfileobj(src, out)
        # remember per-member timestamps for pages without metadata
        stamps = {}
        for m in members:
            if m.filename.lower().endswith(".html"):
                stamps[PurePosixPath(m.filename).name] = dt.datetime(*m.date_time).date().isoformat()
    (dest / ".zipstamps.json").write_text(json.dumps(stamps), encoding="utf-8")
    return dest


def export_root(extracted: Path) -> Path:
    if (extracted / "index.html").exists():
        return extracted
    dirs = [p for p in extracted.iterdir() if p.is_dir()]
    if len(dirs) == 1 and (dirs[0] / "index.html").exists():
        return dirs[0]
    return extracted


def space_from_html(text: str) -> tuple[str, str]:
    """Read the space key and name from one export `index.html` (Key/Name table)."""
    try:
        dom = parse_html(text)
    except Exception:
        return "", ""
    key = name = ""
    for tr in find_all(dom, lambda x: x.tag == "tr"):
        cells = [c for c in tr.children if not isinstance(c, str) and c.tag in ("th", "td")]
        if len(cells) >= 2:
            label = re.sub(r"\s+", " ", text_of(cells[0])).strip().lower()
            value = re.sub(r"\s+", " ", text_of(cells[1])).strip()
            if label == "key":
                key = value
            elif label == "name":
                name = value
    return key, name


def export_space(root: Path) -> tuple[str, str]:
    """Read the space key and name from the export's index.html (Key/Name table)."""
    idx = root / "index.html"
    if not idx.exists():
        return "", ""
    try:
        return space_from_html(read_html_file(idx))
    except Exception:
        return "", ""


def export_space_map(root: Path) -> dict[str, str]:
    """Map every space key in the export to its display name.

    A multi-space export keeps one `index.html` per space folder; the root
    `index.html` describes only the first. Used to accept a space key on the
    command line while articles store the human-readable space name.
    """
    found: dict[str, str] = {}
    try:
        candidates = [root / "index.html", *root.rglob("index.html")]
    except OSError:
        return found
    for idx in candidates:
        if not idx.is_file():
            continue
        try:
            key, name = space_from_html(read_html_file(idx))
        except Exception:
            continue
        if key and key not in found:
            found[key] = name or key
    return found


def recover_manifest(kb: Path) -> dict:
    """Rebuild manifest rows from the articles themselves.

    A run can die before it writes `MANIFEST.jsonl` — a hard kill, a full disk —
    and the next import would then treat every article as new and rewrite it.
    Frontmatter carries what a row needs (id, title, space, source URL, both
    dates, status and the body hash), so the rows are reconstructed and the next
    diff is a diff again.
    """
    rows: dict[str, dict] = {}
    for md in sorted(iter_articles(kb)):
        try:
            fm, body = fm_parse(md.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        pid = str(fm.get("id") or "")
        if not pid or pid in rows:
            continue
        digest = str(fm.get("content_hash") or "") or \
            hashlib.sha256(body.rstrip("\n").encode("utf-8")).hexdigest()[:16]
        rows[pid] = {
            "id": pid,
            "title": str(fm.get("title") or ""),
            "space": str(fm.get("space") or ""),
            "path": md.relative_to(kb).as_posix(),
            "source_url": str(fm.get("source_url") or ""),
            "source_updated": str(fm.get("source_updated") or "unknown"),
            "zip_stamp": "",
            "ingested": str(fm.get("ingested") or ""),
            "hash": digest,
            "status": str(fm.get("status") or "current"),
            "signals": signal_counts(body),
        }
    if rows:
        print(f"manifest missing: recovered {len(rows)} rows from the articles", file=sys.stderr)
    return rows


def page_rel(space: str, title: str, pid: str) -> str:
    """Stable path of one article inside the base: a space folder, title and id."""
    return f"{space_slug(space)}/{slugify(title)}--{pid}.md"


def collect_export_pages(root: Path, raw_dir: Path, space_key: str, space_name: str,
                         base_url: str, stamps: dict, progress: Progress):
    """Read every page of an extracted export into the shared page record.

    The record — `id`, `space`, `title`, `url`, `source_updated`, `label` and a
    markdown `body` — is the only thing the writer needs, so a REST adapter that
    fills it directly lands in exactly the same base. The HTML export produces
    the body separately: a page may link to any other page, and every relative
    path has to be resolved before rendering.
    """
    html_files = [p for p in root.rglob("*.html")
                  if p.name.lower() not in ("index.html", "toc.html")]
    html_files.sort(key=lambda p: str(p))
    # A page is one HTML file: that is the denominator the progress bar shows.
    progress.start(len(html_files), space_key or space_name)

    pages, skipped = [], []
    for hp in html_files:
        try:
            dom = parse_html(read_html_file(hp))
        except Exception as exc:
            skipped.append((hp.name, f"parse error: {exc}"))
            progress.tick()
            continue
        cr = content_root(dom)
        body_probe = text_of(cr).strip()
        if not body_probe or len(body_probe) < 10:
            skipped.append((hp.name, "no content"))
            progress.tick()
            continue
        pid = meta_content(dom, "ajs-page-id")
        if not pid:
            # "<title>_<id>.html" in newer exports, bare "<id>.html" in older ones
            m = re.search(r"(?<!\d)(\d{3,})\.html?$", hp.name)
            pid = m.group(1) if m else hashlib.sha1(hp.name.encode()).hexdigest()[:10]
        space = (meta_content(dom, "ajs-space-name") or space_name
                 or (root.name if root != raw_dir else "unsorted"))
        progress.tick(space)

        title = ""
        tt = find_first(dom, lambda x: x.get("id") == "title-text")
        if tt is not None:
            title = re.sub(r"\s+", " ", text_of(tt)).strip()
        if not title:
            h1 = find_first(cr, lambda x: x.tag == "h1")
            if h1 is not None:
                title = re.sub(r"\s+", " ", text_of(h1)).strip()
        if not title:
            t = find_first(dom, lambda x: x.tag == "title")
            title = re.sub(r"\s+", " ", text_of(t)).strip() if t else hp.stem
            title = re.split(r"\s+[-–|]\s+", title)[0].strip()
        # the export prefixes page titles with the space name: "Projects : Title"
        for prefix in (space_name, space_key, space):
            if prefix and title.startswith(prefix + " : "):
                title = title[len(prefix) + 3:].strip()
        if not title:
            title = hp.stem
        pages.append({
            "path": hp, "dom": dom, "root": cr, "id": pid, "space": space,
            "title": title or hp.stem, "label": hp.name,
            "url": canonical_url(dom) or (f"{base_url.rstrip('/')}/pages/viewpage.action?pageId={pid}"
                                          if base_url else ""),
            # Only a date printed inside the page counts. A zip timestamp is the
            # export date, not the page date, so it is kept separately.
            "source_updated": find_date(dom),
            "zip_stamp": stamps.get(hp.name, ""),
        })
    return pages, skipped


def export_page_body(page: dict, id_map: dict) -> str:
    """Markdown body of one HTML-export page, with links resolved by `id_map`."""
    renderer = Renderer(id_map, page["id"], set(), page["rel"])
    body = renderer.blocks(page["root"]).strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    # markdown-macro pages repeat the page title as a leading H1
    head, sep, rest = body.partition("\n")
    if head.startswith("# ") and sep:
        same = re.sub(r"\s+", " ", head[2:]).strip().lower() == \
               re.sub(r"\s+", " ", page["title"]).strip().lower()
        if same:
            body = rest.lstrip("\n")
    return body


def copy_export_attachments(root: Path, kb: Path) -> None:
    """Copy an archive's attachment folders into the base, once per file."""
    for att_dir in root.rglob("attachments"):
        if not att_dir.is_dir():
            continue
        for src in att_dir.rglob("*"):
            if not src.is_file():
                continue
            rel = Path("attachments") / src.relative_to(att_dir)
            dst = kb / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                shutil.copy2(src, dst)


# --------------------------------------------------------------------------
# Obsidian vault reader
#
# A vault is a folder of markdown notes. Notes are the pages, a top-level folder
# is the space, the vault-relative path (without `.md`) is the id. The reader
# fills the same page record Confluence and Jira fill, so diffing, tombstones,
# frontmatter preservation and the search index work unchanged. What is specific
# to Obsidian is the body: `[[wikilinks]]`, `![[embeds]]` and relative markdown
# links point at other notes or at files in the vault, and the base holds neither
# of them under the original path. They are resolved to articles of the same base
# and copied into `attachments/<id>/`, exactly like a Confluence attachment.
# --------------------------------------------------------------------------

def stable_token(value: str, length: int = 10) -> str:
    """A short, filesystem-safe token derived from a stable string."""
    return hashlib.sha1(str(value).encode("utf-8")).hexdigest()[:length]


def vault_space(rel_noext: str, vault_name: str) -> str:
    """Top-level folder of a note is its space; a root note belongs to the vault."""
    head, sep, _ = rel_noext.partition("/")
    return head if sep else (vault_name or "vault")


def vault_page_rel(space: str, title: str, pid: str) -> str:
    """Stable article path for a vault note.

    The id is the vault-relative path and may contain slashes, so the file name
    keeps only a token for it: the title stays readable, the id lives in the
    frontmatter and in the index.
    """
    return f"{space_slug(space)}/{slugify(title, 60)}--{stable_token(pid)}.md"


def scan_vault(root: Path) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]]]:
    """Every markdown note and every other file of a vault.

    Tooling folders (`.obsidian`, `.trash`, `.git`, …) and dot-entries are not
    notes. Files are collected because a note may embed any of them.
    """
    notes: list[tuple[Path, str]] = []
    files: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name for name in dirnames
            if not name.startswith(".") and name.lower() not in VAULT_SKIP_DIRS
        )
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = Path(dirpath) / name
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                continue
            if name.lower().endswith(".md"):
                notes.append((path, rel))
            else:
                files.append((path, rel))
    return notes, files


def note_title(fm: dict, body: str, stem: str) -> str:
    """Frontmatter title, else the first heading, else the file name."""
    raw = fm.get("title")
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    title = re.sub(r"\s+", " ", str(raw or "")).strip()
    if title:
        return title
    for line in body.splitlines():
        match = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if match:
            return re.sub(r"\s+", " ", re.sub(r"[*_`]", "", match.group(1))).strip() or stem
    return stem


def note_date(fm: dict, fallback: str) -> str:
    """The date the note says it was changed, else the source's own date."""
    for key in ("updated", "modified", "last_modified", "lastmod", "updated_at",
                "date", "created"):
        value = fm.get(key)
        if value in (None, ""):
            continue
        found = parse_date_text(str(value))
        if found:
            return found
    return fallback


def _note_list(fm: dict, keys: tuple[str, ...]) -> list[str]:
    for key in keys:
        if key not in fm:
            continue
        raw = fm.get(key)
        values = raw if isinstance(raw, (list, tuple)) else re.split(r"[,\s]+", str(raw))
        out: list[str] = []
        for value in values:
            text = str(value).strip().lstrip("#").strip()
            if text and text not in out:
                out.append(text)
        if out:
            return out[:50]
    return []


def read_vault_note(path: Path, rel: str, vault_name: str, fallback_date: str = "") -> dict:
    """Read one note into the shared page record (body filled later by the links)."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    if len(raw.encode("utf-8", "replace")) > VAULT_MAX_NOTE_BYTES:
        raise ValueError(f"note is larger than {VAULT_MAX_NOTE_BYTES // (1024 * 1024)} MB")
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    fm, body = fm_parse(text)
    rel_noext = rel[:-3] if rel.lower().endswith(".md") else rel
    title = note_title(fm, body, PurePosixPath(rel).stem)
    default_date = fallback_date
    if not default_date:
        try:
            default_date = dt.date.fromtimestamp(path.stat().st_mtime).isoformat()
        except OSError:
            default_date = ""
    return {
        "id": rel_noext,
        "space": vault_space(rel_noext, vault_name),
        "title": title,
        "label": rel,
        "url": "",
        "source_updated": note_date(fm, default_date),
        "tags": _note_list(fm, ("tags", "tag")),
        "aliases": _note_list(fm, ("aliases", "alias")),
        "body": body,
        "rel": "",
    }


def _escape_label(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _relative_link(target_rel: str, article_rel: str) -> str:
    start = posixpath.dirname(article_rel) or "."
    return posixpath.relpath(target_rel, start)


class VaultLinks:
    """Resolve a note's links against the notes and files of one import.

    Only the notes selected for this run are link targets: linking to a note the
    base does not hold would create a dead link. Unresolved Obsidian markup is
    left exactly as written, so an import never invents a destination.
    """

    def __init__(self, kb: Path, pages: list[dict], files: list[tuple[Path, str]],
                 dry_run: bool = False):
        self.kb = kb
        self.dry_run = dry_run
        self.by_path: dict[str, dict] = {}
        self.by_name: dict[str, list[dict]] = {}
        self.by_alias: dict[str, list[dict]] = {}
        for page in pages:
            self.by_path[page["id"].casefold()] = page
            self.by_name.setdefault(
                posixpath.basename(page["id"]).casefold(), []).append(page)
            for alias in page.get("aliases", []):
                self.by_alias.setdefault(str(alias).casefold(), []).append(page)
        self.attachments: dict[str, tuple[Path, str]] = {}
        self.attachments_by_name: dict[str, list[tuple[Path, str]]] = {}
        for path, rel in files:
            self.attachments[rel.casefold()] = (path, rel)
            self.attachments_by_name.setdefault(
                posixpath.basename(rel).casefold(), []).append((path, rel))
        # Which vault file a copied attachment name came from: a second file with
        # the same name is kept under a disambiguated name, not silently replaced.
        self.copied: dict[tuple[str, str], str] = {}

    def note(self, target: str) -> dict | None:
        raw = urllib.parse.unquote(str(target).strip()).replace("\\", "/").lstrip("/")
        if raw.lower().endswith(".md"):
            raw = raw[:-3]
        if not raw:
            return None
        page = self.by_path.get(raw.casefold())
        if page is not None:
            return page
        parts = [part for part in raw.split("/") if part not in ("", ".", "..")]
        stem = (parts[-1] if parts else raw).casefold()
        candidates = self.by_name.get(stem, [])
        if len(candidates) == 1:
            return candidates[0]
        suffix = "/" + raw.casefold()
        matches = [page for page in candidates if page["id"].casefold().endswith(suffix)]
        if len(matches) == 1:
            return matches[0]
        aliases = self.by_alias.get(raw.casefold(), [])
        if len(aliases) == 1:
            return aliases[0]
        return None

    def note_from(self, article_rel: str, target: str) -> dict | None:
        """Resolve a relative markdown link from the note that carries it."""
        raw = urllib.parse.unquote(str(target).split("#", 1)[0].strip())
        if not raw or re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.I):
            return None
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(article_rel), raw))
        if joined.startswith("../"):
            return None
        return self.note(joined)

    def attachment(self, article_rel: str, target: str) -> tuple[Path, str] | None:
        raw = urllib.parse.unquote(str(target).strip()).replace("\\", "/")
        if re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.I):
            return None
        raw = raw.lstrip("/")
        candidates = [
            posixpath.normpath(posixpath.join(posixpath.dirname(article_rel), raw)),
            posixpath.normpath(raw),
        ]
        for candidate in candidates:
            hit = self.attachments.get(candidate.casefold())
            if hit is not None:
                return hit
        found = self.attachments_by_name.get(posixpath.basename(raw).casefold(), [])
        if len(found) == 1:
            return found[0]
        matches = [item for item in found if item[1].casefold().endswith("/" + raw.casefold())]
        return matches[0] if len(matches) == 1 else None

    def attachment_url(self, page: dict, article_rel: str, src: Path,
                       rel_name: str) -> str:
        """Copy one embedded file into the base and return the link to it.

        An empty string means the copy failed or this is a dry run; the caller
        leaves the original Obsidian markup untouched, and one unreadable file
        (a note open in Obsidian, a permission error) does not abort the vault.
        """
        token = stable_token(page["id"], 12)
        name = safe_component(posixpath.basename(rel_name))
        key = (token, name)
        previous = self.copied.get(key)
        if previous is not None and previous != rel_name:
            # Two different vault files share a file name and one article embeds
            # both: keep both files instead of letting the second overwrite.
            name = f"{stable_token(rel_name, 8)}-{name}"
        self.copied[(token, name)] = rel_name
        target_rel = f"attachments/{token}/{name}"
        dst = self.kb / target_rel
        if self.dry_run:
            return ""
        try:
            same = dst.exists() and dst.stat().st_size == src.stat().st_size
        except OSError:
            same = False
        if not same:
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            except OSError:
                return ""
        return _relative_link(target_rel, article_rel)

    def render(self, page: dict) -> str:
        """The note body with its links resolved and its embeds copied."""
        article_rel = page["rel"]

        def replace(match: re.Match) -> str:
            wiki = match.group("wiki")
            if wiki is not None:
                raw = wiki.strip()
                target, _, display = raw.partition("|")
                display = display.strip()
                base, _, anchor = target.partition("#")
                base = base.strip()
                if match.group("embed"):
                    note = self.note(base)
                    if note is not None:
                        label = display or note["title"]
                        return f"[{_escape_label(label)}]({_relative_link(note['rel'], article_rel)})"
                    found = self.attachment(article_rel, base)
                    if found is not None:
                        url = self.attachment_url(page, article_rel, found[0], found[1])
                        if not url:
                            return match.group(0)
                        label = display or posixpath.basename(found[1])
                        return f"![{_escape_label(label)}]({url})"
                    return match.group(0)
                note = self.note(base)
                if note is not None:
                    label = display or note["title"]
                    url = _relative_link(note["rel"], article_rel)
                    if anchor and not anchor.startswith("^"):
                        url += "#" + urllib.parse.quote(anchor, safe="")
                    return f"[{_escape_label(label)}]({url})"
                found = self.attachment(article_rel, base)
                if found is not None:
                    label = display or posixpath.basename(found[1])
                    url = self.attachment_url(page, article_rel, found[0], found[1])
                    if not url:
                        return match.group(0)
                    return f"[{_escape_label(label)}]({url})"
                return match.group(0)

            href = match.group("href")
            note = self.note_from(article_rel, href)
            if note is not None:
                label = match.group("text") or note["title"]
                return f"[{_escape_label(label)}]({_relative_link(note['rel'], article_rel)})"
            found = self.attachment(article_rel, href)
            if found is not None:
                url = self.attachment_url(page, article_rel, found[0], found[1])
                if not url:
                    return match.group(0)
                prefix = "!" if match.group("bang") else ""
                return f"{prefix}[{match.group('text')}]({url})"
            return match.group(0)

        body = _link_outside_code(page["body"], replace)
        return _drop_title_heading(body, page["title"])


def _link_outside_code(text: str, callback) -> str:
    """Apply link rewriting outside fenced blocks and inline code spans."""
    lines: list[str] = []
    fence: str = ""
    for line in text.split("\n"):
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if match:
            marker = match.group(1)[0]
            if not fence:
                fence = marker
            elif marker == fence:
                fence = ""
            lines.append(line)
            continue
        if fence:
            lines.append(line)
            continue
        parts = re.split(r"(`+[^`\n]*?`+)", line)
        lines.append("".join(
            part if part.startswith("`") else VAULT_LINK_RE.sub(callback, part)
            for part in parts
        ))
    return "\n".join(lines)


def _drop_title_heading(body: str, title: str) -> str:
    """A note whose first heading repeats the title gets one, not two."""
    lines = body.split("\n")
    index = next((i for i, line in enumerate(lines) if line.strip()), None)
    if index is None:
        return body
    match = re.match(r"^#\s+(.+?)\s*#*\s*$", lines[index])
    if not match:
        return body
    heading = re.sub(r"\s+", " ", re.sub(r"[*_`]", "", match.group(1))).strip()
    if heading.casefold() != re.sub(r"\s+", " ", title).strip().casefold():
        return body
    rest = "\n".join(lines[:index] + lines[index + 1:]).strip()
    if not rest:
        # The heading is the whole note: dropping it would leave an empty article
        # that the writer skips, and the note would silently disappear.
        return body
    del lines[index]
    return "\n".join(lines).lstrip("\n")


def import_vault_tree(kb: Path, L: dict, root: Path, *, vault_name: str,
                      spaces_filter: str = "", progress: Progress | None = None,
                      dry_run: bool = False, default_updated: str = "",
                      page_url=None) -> int:
    """Import one folder of markdown notes into a base.

    Shared by the local-folder source and by a git repository after its mirror
    is updated: both produce the same tree of notes, so the git path adds only
    the transport and the source URL.
    """
    progress = progress or NO_PROGRESS
    root = root.resolve()
    notes, files = scan_vault(root)
    if not notes:
        print(f"error: no markdown notes found in {root}", file=sys.stderr)
        return 3

    progress.start(len(notes), vault_name)
    pages: list[dict] = []
    skipped: list[tuple[str, str]] = []
    all_ids: set[str] = set()
    for path, rel in notes:
        if cancelled():
            break
        all_ids.add(rel[:-3])
        try:
            page = read_vault_note(path, rel, vault_name, default_updated)
        except (OSError, ValueError) as exc:
            skipped.append((rel, f"unreadable: {exc}"))
            progress.tick()
            continue
        if page_url is not None:
            page["url"] = page_url(rel, path)
        pages.append(page)
        progress.tick(page["space"])
    progress.finish()

    if cancelled():
        clear_cancel_file()
        print("cancelled while reading the vault: nothing was written", file=sys.stderr)
        _empty_report()
        return 3
    if not pages:
        print("error: none of the notes in the vault could be read", file=sys.stderr)
        return 3

    wanted = {item.strip().casefold() for item in (spaces_filter or "").split(",") if item.strip()}
    if wanted:
        selected = [page for page in pages if page["space"].casefold() in wanted]
        if not selected:
            print("error: none of the requested folders are present in the vault", file=sys.stderr)
            return 3
    else:
        selected = pages

    for page in selected:
        page["rel"] = vault_page_rel(page["space"], page["title"], page["id"])
    links = VaultLinks(kb, selected, files, dry_run=dry_run)
    filtered = len(pages) - len(selected)

    def rendered():
        for page in selected:
            if cancelled():
                raise PartialStream()
            page["body"] = links.render(page)
            yield page

    stats = write_pages(
        kb, L, rendered(), all_ids,
        today=dt.date.today().isoformat(), dry_run=dry_run, skipped=skipped,
        filtered=filtered,
        url_of=lambda p: p.get("url") or f"obsidian:{p['id']}",
        gone_note="Source note no longer present in the vault.",
    )
    if cancelled():
        clear_cancel_file()
        print(f"cancelled: kept what was written ({stats.get('added', 0)} added, "
              f"{stats.get('changed', 0)} changed)", file=sys.stderr)
        return 3
    return 0


def cmd_import_vault(args) -> int:
    if not str(getattr(args, "vault", "") or "").strip():
        print("error: --vault is required for an Obsidian import", file=sys.stderr)
        return 2
    vault = Path(args.vault).expanduser()
    if not vault.is_dir():
        print(f"error: no such folder: {vault}", file=sys.stderr)
        return 2
    install_cancel_handler(getattr(args, "cancel_file", "") or None)
    if cancelled():
        clear_cancel_file()
        print("cancelled before the vault was read", file=sys.stderr)
        _empty_report()
        return 3
    progress = Progress(bool(getattr(args, "progress", False)))
    kb = Path(args.kb).expanduser()
    L = kb_layout(kb)
    return import_vault_tree(
        kb, L, vault,
        vault_name=vault.name or "vault",
        spaces_filter=getattr(args, "spaces", "") or "",
        progress=progress,
        dry_run=bool(args.dry_run),
        page_url=lambda rel, path: path.resolve().as_uri(),
    )


# --------------------------------------------------------------------------
# git mirror for an Obsidian source
# --------------------------------------------------------------------------

class GitError(RuntimeError):
    """A git failure with a stable code the settings page can localize."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def git_executable() -> str:
    found = shutil.which("git")
    if not found:
        raise GitError("git-missing",
                       "git is not installed or not on PATH; a local vault needs none")
    return found


def git_env(token: str = "", user: str = "", password: str = "") -> dict:
    """Environment for one git command: no prompts, and a secret never in argv.

    A token or a login/password pair travels as an ephemeral `http.extraHeader`
    configuration entry: git reads `GIT_CONFIG_*` from the environment, so the
    secret is not visible in a process list the way `-c http.extraHeader=…` would
    be. HTTPS remotes use it; an SSH remote uses the user's own key and needs
    neither. The pair wins over a token when both are present.
    """
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    for key in list(env):
        if key.startswith("GIT_CONFIG_KEY_") or key.startswith("GIT_CONFIG_VALUE_"):
            env.pop(key, None)
    env.pop("GIT_CONFIG_COUNT", None)
    if user and password:
        secret = f"{user}:{password}"
    elif token:
        # GitHub's convention; GitLab and Gitea accept it as well.
        secret = f"x-access-token:{token}"
    else:
        return env
    basic = base64.b64encode(secret.encode("utf-8")).decode("ascii")
    env.update({
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    })
    return env


def _git_error(code: str, proc: subprocess.CompletedProcess) -> GitError:
    detail = (proc.stderr or proc.stdout or "").strip()
    lowered = detail.lower()
    if code == "git-failed":
        if ("authentication failed" in lowered or "could not read username" in lowered
                or "invalid username or password" in lowered or "403" in lowered
                or "access denied" in lowered):
            code = "git-auth"
        elif ("repository not found" in lowered or "not found" in lowered
              or "404" in lowered):
            code = "git-not-found"
        elif ("could not resolve host" in lowered or "connection" in lowered
              or "timed out" in lowered or "network" in lowered):
            code = "git-network"
    return GitError(code, detail[-600:])


GIT_HELPER_RE = re.compile(r"^[a-z][a-z0-9+.-]*::", re.I)


def git_url_error(url: str) -> str:
    """A stable code when a repository address is not one, else an empty string.

    The Host has the same rule; the engine repeats it because the documented CLI
    must not be a way to reach `git` transport helpers (`ext::sh -c …`), which
    execute the command they name.
    """
    text = str(url or "").strip()
    if not text:
        return "git-url"
    if text.startswith("-") or re.search(r"[\x00-\x1f]", text):
        return "git-invalid"
    if GIT_HELPER_RE.match(text):
        return "git-invalid"
    if "://" in text:
        scheme = text.split("://", 1)[0].lower()
        if scheme not in ("http", "https", "ssh", "git", "file"):
            return "git-scheme"
    return ""


def git_ref_error(ref: str) -> str:
    """Reject a ref git would read as an option or a control-character trick."""
    text = str(ref or "")
    if text.startswith("-") or re.search(r"[\x00-\x1f]", text):
        return "git-ref-invalid"
    return ""


def git_subdir_error(subdir: str) -> str:
    text = str(subdir or "").replace("\\", "/")
    if text.startswith("-") or any(part == ".." for part in text.split("/")):
        return "git-path-invalid"
    return ""


def run_git(args: list[str], *, token: str = "", user: str = "", password: str = "",
            cwd: Path | None = None, timeout: int = 900) -> subprocess.CompletedProcess:
    env = git_env(token, user, password)
    command = [git_executable(), *args]
    try:
        return subprocess.run(
            command, cwd=str(cwd) if cwd else None, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError("git-network", f"git did not answer within {timeout} s: {exc}") from exc
    except OSError as exc:
        raise GitError("git-missing", str(exc)) from exc


def sync_git_mirror(url: str, ref: str, dest: Path, token: str = "",
                    user: str = "", password: str = "") -> None:
    """Clone or refresh a shallow mirror of one repository.

    A shallow clone is enough to read the vault and keeps a large history out of
    the way; a later run fetches the same ref and resets, so a force-push is
    picked up instead of failing the pull. The clone lands in a temporary folder
    first: an interrupted first run must not leave a half repository that the
    next run mistakes for a usable mirror.
    """
    tmp = dest.with_name(dest.name + ".tmp")
    reset = ["reset", "--hard", "FETCH_HEAD"]
    if (dest / ".git").is_dir():
        steps = [["remote", "set-url", "origin", url]]
        if ref:
            steps.append(["fetch", "--depth", "1", "--no-tags", "origin", ref])
        else:
            steps.append(["fetch", "--depth", "1", "--no-tags", "origin"])
        for step in steps:
            proc = run_git(["-C", str(dest), *step], token=token, user=user, password=password)
            if proc.returncode != 0:
                raise _git_error("git-failed", proc)
        proc = run_git(["-C", str(dest), *reset], token=token, user=user, password=password)
        if proc.returncode != 0:
            raise _git_error("git-failed", proc)
        # Removed files must disappear from the mirror too; ignored files (the
        # vault's own `.obsidian`, for one) are not read and may stay.
        run_git(["-C", str(dest), "clean", "-fdq"], token=token, user=user, password=password)
        return
    if tmp.exists():
        remove_tree(tmp)
    command = ["clone", "--depth", "1", "--no-tags", "--single-branch"]
    if ref:
        command += ["--branch", ref]
    command += [url, str(tmp)]
    proc = run_git(command, token=token, user=user, password=password)
    if proc.returncode != 0:
        remove_tree(tmp)
        raise _git_error("git-failed", proc)
    if dest.exists():
        remove_tree(dest)
    tmp.replace(dest)


def git_head_date(repo: Path) -> str:
    """The commit date of the checked-out revision: the vault's own update date."""
    proc = run_git(["-C", str(repo), "log", "-1", "--format=%cs"], timeout=120)
    if proc.returncode == 0:
        found = parse_date_text(proc.stdout.strip())
        if found:
            return found
    return ""


def git_web_base(url: str) -> str:
    """A browser address for a repository URL, or the URL itself when unknown."""
    text = str(url or "").strip()
    if text.startswith("git@"):
        host, _, path = text[4:].partition(":")
        text = f"https://{host}/{path}"
    elif text.startswith("ssh://"):
        parsed = urllib.parse.urlparse(text)
        text = f"https://{parsed.hostname or ''}{parsed.path}"
    text = re.sub(r"\.git$", "", text).rstrip("/")
    return text


def git_blob_url(url: str, ref: str, rel_path: str) -> str:
    """A clickable address of one file in a hosted repository, when known."""
    base = git_web_base(url)
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return base
    host = parsed.netloc.lower()
    ref_part = urllib.parse.quote(ref or "HEAD", safe="/")
    path_part = urllib.parse.quote(rel_path.replace("\\", "/").lstrip("/"), safe="/")
    # Keep the host rules identical to plugin/lib/core.js: the engine writes
    # source_url into frontmatter, the Host recomputes the same address for the
    # `source=` line, and a disagreement shows up as a broken link.
    if host == "github.com" or host.endswith(".github.com"):
        return f"{base}/blob/{ref_part}/{path_part}"
    if "gitlab" in host:
        return f"{base}/-/blob/{ref_part}/{path_part}"
    if host == "bitbucket.org" or host.endswith(".bitbucket.org"):
        return f"{base}/src/{ref_part}/{path_part}"
    if host == "codeberg.org" or host.endswith(".codeberg.org") or "gitea" in host:
        return f"{base}/src/branch/{ref_part}/{path_part}"
    return base


def cmd_fetch_obsidian(args) -> int:
    """Import an Obsidian vault that lives in a git repository."""
    url = str(args.url or "").strip()
    if not url:
        print("error: --url is required (the git repository address)", file=sys.stderr)
        return 2
    url_error = git_url_error(url)
    if url_error:
        print(f"error: {url_error}: not a repository address: {url}", file=sys.stderr)
        return 2
    ref = str(args.ref or "")
    ref_error = git_ref_error(ref)
    if ref_error:
        print(f"error: {ref_error}: a branch or tag cannot start with '-': {ref}",
              file=sys.stderr)
        return 2
    subdir = str(getattr(args, "path", "") or "").strip().replace("\\", "/").strip("/")
    subdir_error = git_subdir_error(subdir)
    if subdir_error:
        print(f"error: {subdir_error}: the subfolder must stay inside the repository: {subdir}",
              file=sys.stderr)
        return 2
    token = args.token or os.environ.get("OBSIDIAN_GIT_TOKEN", "")
    user = args.user or os.environ.get("OBSIDIAN_GIT_USER", "")
    password = args.password or os.environ.get("OBSIDIAN_GIT_PASSWORD", "")
    install_cancel_handler(getattr(args, "cancel_file", "") or None)
    if cancelled():
        clear_cancel_file()
        print("cancelled before the repository was read", file=sys.stderr)
        _empty_report()
        return 3

    kb = Path(args.kb).expanduser()
    L = kb_layout(kb)
    mirror = L["raw"] / "git"
    try:
        git_executable()
        refresh = bool((mirror / ".git").is_dir())
        print(f"git: {'updating' if refresh else 'cloning'} {git_web_base(url)}"
              + (f" ({ref})" if ref else ""), file=sys.stderr, flush=True)
        sync_git_mirror(url, ref, mirror, token, user, password)
    except GitError as exc:
        print(f"error: {exc.code}: {exc.detail or exc}", file=sys.stderr)
        return 2

    if cancelled():
        clear_cancel_file()
        print("cancelled after the repository was updated: nothing was written",
              file=sys.stderr)
        _empty_report()
        return 3

    root = mirror
    if subdir:
        candidate = (mirror / subdir).resolve()
        try:
            candidate.relative_to(mirror.resolve())
        except ValueError:
            print(f"error: --path leaves the repository: {subdir}", file=sys.stderr)
            return 2
        if not candidate.is_dir():
            print(f"error: no such folder in the repository: {subdir}", file=sys.stderr)
            return 2
        root = candidate

    vault_name = (posixpath.basename(subdir) if subdir
                  else (posixpath.basename(git_web_base(url).replace("\\", "/")) or "vault"))
    head_date = git_head_date(mirror)
    ref_label = str(args.ref or "") or "HEAD"
    prefix = f"{subdir}/" if subdir else ""

    def page_url(rel: str, _path: Path) -> str:
        return git_blob_url(url, ref_label, prefix + rel)

    progress = Progress(bool(getattr(args, "progress", False)))
    code = import_vault_tree(
        kb, L, root,
        vault_name=vault_name,
        spaces_filter=getattr(args, "spaces", "") or "",
        progress=progress,
        dry_run=bool(args.dry_run),
        default_updated=head_date,
        page_url=page_url,
    )
    return code


def write_pages(kb: Path, L: dict, pages, all_ids: set | None = None, *, partial: bool = False,                prev: dict | None = None, today: str = "", dry_run: bool = False,
                skipped: list | None = None, filtered: int = 0, url_of=None,
                gone_note: str = "Source page no longer present in the export.") -> dict:
    """Write page records into a base: diff, frontmatter, manifest, index.

    This is the one writer every source shares, so Confluence HTML exports, a
    Jira query and any later adapter produce the same corpus: one file per page
    id, hand-maintained frontmatter preserved, unchanged bodies left byte-identical,
    pages that disappeared tombstoned instead of deleted.

    `pages` may be any iterable, including a generator that renders each page as
    the writer asks for it: a large source then writes articles as it goes instead
    of holding thousands of them in memory and writing them after the last network
    call. With `all_ids=None` the writer collects the ids it saw itself; `partial`
    says the run looked at only part of the source (an incremental `--since` pass),
    and then nothing is tombstoned at all. A cancel in the middle of a streamed run
    raises `PartialStream`: the manifest and index still describe what is on disk,
    and the tombstone pass is skipped for the same reason as `partial`.
    """
    prev = load_manifest(L["manifest"]) if prev is None else prev
    if not prev:
        # A run killed before it wrote the manifest leaves articles nobody can
        # diff against; their frontmatter carries every field the row needs.
        prev = recover_manifest(kb)
    # A page always carries a source URL; a reader that has none gets a neutral
    # placeholder rather than an empty frontmatter field.
    url_of = url_of or (lambda p: p.get("url") or f"source:{p['id']}")
    # What the base held before this run: the tombstone pass compares against it,
    # not against the rows this run is about to add.
    before = dict(prev)
    today = today or dt.date.today().isoformat()
    skipped = [] if skipped is None else skipped
    stats = {"added": 0, "changed": 0, "unchanged": 0, "deprecated": 0, "revived": 0,
             "skipped": len(skipped), "filtered": filtered, "duplicates": 0}

    # One file per page id. A base accumulates files from several imports, and an
    # id can already sit under another title (an older import, an export that
    # repeats an id). The index has one row per id, so the importer keeps the
    # file it is about to write and removes the stale twin.
    existing_by_id: dict[str, list[Path]] = {}
    for md in iter_articles(kb):
        pid = str(_frontmatter_head(md).get("id") or "")
        if pid:
            existing_by_id.setdefault(pid, []).append(md)
    written_ids: dict[str, Path] = {}

    def drop_stale_twins(pid: str, keep: Path, ignore: Path | None = None) -> None:
        for other in existing_by_id.get(pid, []):
            if other == keep or other == ignore or not other.exists():
                continue
            try:
                other.unlink()
                stats["duplicates"] += 1
            except OSError:
                pass
        previous = written_ids.get(pid)
        if previous is not None and previous != keep and previous.exists():
            try:
                previous.unlink()
                stats["duplicates"] += 1
            except OSError:
                pass
        written_ids[pid] = keep

    seen: set[str] = set()
    flushed = 0
    complete = True
    phase("writing")
    iterator = iter(pages)
    try:
        while True:
            try:
                p = next(iterator)
            except StopIteration:
                break
            except PartialStream:
                # A cancel in the middle of a streamed source: everything written so
                # far is a consistent prefix, and the manifest must say so.
                complete = False
                print("stopped early: the manifest describes what is already written",
                      file=sys.stderr)
                break
            seen.add(p["id"])
            body = p.get("body") or ""
            if not body.strip():
                stats["skipped"] += 1
                skipped.append((p.get("label") or p["id"], "empty after render"))
                continue

            rel = p["rel"]
            out_path = kb / rel
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
            old = prev.get(p["id"])
            old_path = kb / old["path"] if old and old.get("path") else None

            # Preserve hand-maintained fields from an existing file *before* anything
            # is removed: a retitled page (a changed Jira summary) moves to a new path,
            # and its notes, status and owner must survive that move.
            keep = {}
            existing = old_path if old_path and old_path.exists() else (out_path if out_path.exists() else None)
            if existing:
                fm, _ = fm_parse(existing.read_text(encoding="utf-8"))
                for k in FM_PRESERVE:
                    if k in fm and fm[k] not in ("", None):
                        keep[k] = fm[k]

            # Keep exactly one file for this page id. The old path of this id is a
            # rename, not a twin: it is skipped here and removed after the new
            # file is safely written.
            if not dry_run:
                drop_stale_twins(p["id"], out_path, old_path)

            same = old is not None and old.get("hash") == digest and out_path.exists()
            if same:
                # Body unchanged: leave the file alone so hand-written notes survive.
                stats["unchanged"] += 1
                row = dict(old)
                row["title"] = p["title"]
                row["space"] = p["space"]
                row["source_updated"] = p["source_updated"] or old.get("source_updated", "unknown")
                new_url = p["url"] or url_of(p)
                # The page is in the source at this moment, so it is not gone. A 1.0.0
                # incremental pass tombstoned the pages it did not ask for and nothing
                # brought them back; presence now wins over the stale mark.
                revived = old.get("status") == "deprecated"
                if revived:
                    stats["revived"] += 1
                    row["status"] = "current"
                if old.get("source_url") != new_url or revived:
                    # Metadata only: the body is unchanged, so the file keeps its body.
                    fm_old, txt = fm_parse(out_path.read_text(encoding="utf-8"))
                    fm_old["source_url"] = new_url
                    if revived:
                        fm_old["status"] = "current"
                        fm_old.pop("deprecated_on", None)
                        if fm_old.get("notes") in GONE_NOTES:
                            fm_old.pop("notes", None)
                    if not dry_run:
                        out_path.write_text(fm_dump(fm_old) + "\n\n" + txt, encoding="utf-8")
                    row["source_url"] = new_url
                prev[p["id"]] = row
                continue
            stats["changed" if old else "added"] += 1

            status = keep.get("status") or p.get("status") or "current"
            if status == "deprecated":
                status = "current"
                keep.pop("status", None)

            fm = {
                "id": p["id"],
                "title": p["title"],
                "space": p["space"],
                "source_url": p["url"] or url_of(p),
                "source_updated": p["source_updated"] or "unknown",
                "ingested": today,
                "status": status,
                "content_hash": digest,
            }
            if keep.get("tags"):
                fm["tags"] = keep["tags"]
            elif p.get("tags"):
                # A source that carries its own tags (an Obsidian note) seeds the
                # field; a hand-edited list in the article still wins on reimport.
                fm["tags"] = p["tags"]
            if keep.get("volatile"):
                fm["volatile"] = keep["volatile"]
            elif status != "deprecated":
                fm["review_after"] = keep.get("review_after") or _default_review(p["source_updated"] or today)
            for extra in ("owner", "notes", "supersedes", "superseded_by", "review_after", "pin"):
                if keep.get(extra):
                    fm[extra] = keep[extra]
            if status == "current" and fm.get("notes") in GONE_NOTES:
                fm.pop("notes", None)

            if not dry_run:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(fm_dump(fm) + "\n\n" + body + "\n", encoding="utf-8")
                if old_path and old_path != out_path and old_path.exists():
                    # Only now is the rename safe: a write failure above must
                    # leave the previous article in place.
                    try:
                        old_path.unlink()
                    except OSError:
                        pass

            prev[p["id"]] = {
                "id": p["id"], "title": p["title"], "space": p["space"], "path": rel,
                "source_url": fm["source_url"], "source_updated": fm["source_updated"],
                "zip_stamp": p.get("zip_stamp", ""),
                "ingested": today, "hash": digest, "status": status,
                "signals": signal_counts(body),
            }
            if not dry_run and len(written_ids) - flushed >= 1000:
                flushed = len(written_ids)
                write_manifest(L["manifest"], prev)
        # pages gone from the source: tombstone, never delete
        if partial:
            # A partial view of the source (`--since`) says nothing about the pages it
            # did not ask for, so it must never mark them gone.
            print("tombstones: skipped (this run looked at part of the source)", file=sys.stderr)
        elif not complete:
            print("tombstones: skipped (the run stopped before the source was exhausted)",
                  file=sys.stderr)
        else:
            known = seen if all_ids is None else all_ids
            for pid, row in before.items():
                if pid in known:
                    continue
                rel = str(row.get("path") or "")
                if not rel:
                    # A hand-edited or recovered manifest may lack the path; the
                    # base directory itself is not an article and must not abort
                    # the tombstone pass.
                    continue
                fpath = kb / rel
                if fpath.is_file():
                    fm, body = fm_parse(fpath.read_text(encoding="utf-8"))
                    if fm.get("status") != "deprecated":
                        fm["status"] = "deprecated"
                        fm["deprecated_on"] = today
                        fm["notes"] = gone_note
                        if not dry_run:
                            fpath.write_text(fm_dump(fm) + "\n\n" + body, encoding="utf-8")
                        stats["deprecated"] += 1
                if pid in prev:
                    prev[pid]["status"] = "deprecated"
    finally:
        # Whatever happened, what is on disk is described and reported: a crash
        # must not leave articles that no manifest knows about.
        if not dry_run:
            write_manifest(L["manifest"], prev)
        _print_report(stats, skipped, kb if not dry_run else None)
        if not dry_run:
            # Whatever happened, articles on disk are searchable: a run that dies
            # after writing them must not leave them outside the index.
            phase("indexing")
            build_index(kb, prev)
            build_fts(kb, prev)
    return stats


def cmd_import(args) -> int:
    if getattr(args, "kind", "confluence") == "obsidian":
        return cmd_import_vault(args)
    kb = Path(args.kb).expanduser()
    L = kb_layout(kb)
    if not getattr(args, "zip", ""):
        print("error: --zip is required for a Confluence export", file=sys.stderr)
        return 2
    zip_path = Path(args.zip)
    if not zip_path.exists():
        print(f"error: no such archive: {zip_path}", file=sys.stderr)
        return 2
    progress = Progress(bool(getattr(args, "progress", False)))

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    digest = hashlib.sha1(zip_path.read_bytes()).hexdigest()[:8]
    raw_dir = L["raw"] / f"{stamp}-{digest}"
    if raw_dir.exists():          # same archive re-imported: start clean
        remove_tree(raw_dir)
    extract_zip(zip_path, raw_dir)
    root = export_root(raw_dir)
    space_key, space_name = export_space(root)
    stamps = {}
    sp = raw_dir / ".zipstamps.json"
    if sp.exists():
        stamps = json.loads(sp.read_text(encoding="utf-8"))

    pages, skipped = collect_export_pages(root, raw_dir, space_key, space_name,
                                          args.base_url, stamps, progress)
    if not pages:
        print("error: no Confluence pages found in archive", file=sys.stderr)
        return 3

    # `--spaces` narrows what this run writes. Every page found in the archive
    # still counts as present, so pages of unselected spaces are not tombstoned.
    wanted = {s.strip().lower() for s in (getattr(args, "spaces", "") or "").split(",") if s.strip()}
    if wanted:
        key_by_name = {name.lower(): key for key, name in export_space_map(root).items()}
        selected_pages = [p for p in pages
                          if p["space"].lower() in wanted
                          or key_by_name.get(p["space"].lower(), p["space"].lower()).lower() in wanted]
        if not selected_pages:
            print("error: none of the requested spaces are present in the archive", file=sys.stderr)
            return 3
    else:
        selected_pages = pages
    filtered = len(pages) - len(selected_pages)

    # stable relative paths, resolved before rendering (for cross-links)
    id_map = {}
    for p in pages:
        p["rel"] = page_rel(p["space"], p["title"], p["id"])
        id_map[p["id"]] = p["rel"]

    if not args.dry_run:
        copy_export_attachments(root, kb)

    for p in selected_pages:
        p["body"] = export_page_body(p, id_map)

    write_pages(
        kb, L, selected_pages,
        None if getattr(args, "since", "") else {p["id"] for p in pages},
        partial=bool(getattr(args, "since", "")),
        today=dt.date.today().isoformat(), dry_run=args.dry_run, skipped=skipped,
        filtered=filtered, url_of=lambda p: f"confluence:pageId={p['id']}",
    )
    return 0


def _empty_report():
    """The report block of a run that had nothing to do, so callers see zeros."""
    _print_report({"added": 0, "changed": 0, "unchanged": 0, "deprecated": 0,
                   "skipped": 0, "filtered": 0, "duplicates": 0}, [], None)


def _default_review(baseline: str) -> str:
    """Review date counts from the source page date, not from the import date.

    A two-year-old page must be flagged, not granted a fresh six-month lease.
    """
    try:
        d = dt.date.fromisoformat(baseline)
    except (ValueError, TypeError):
        d = dt.date.today()
    return (d + dt.timedelta(days=180)).isoformat()


def _print_report(stats, skipped, kb):
    print("import summary")
    for k in ("added", "changed", "unchanged", "deprecated", "revived", "skipped", "filtered",
              "duplicates"):
        print(f"  {k:<11}{stats.get(k, 0)}")
    if kb:
        print(f"  kb         {kb}")
    if skipped:
        print("  skipped files:")
        for name, why in skipped[:20]:
            print(f"    - {name}: {why}")
        if len(skipped) > 20:
            print(f"    ... and {len(skipped) - 20} more")


# --------------------------------------------------------------------------
# index / fts
# --------------------------------------------------------------------------

def iter_articles(kb: Path):
    for md in kb.rglob("*.md"):
        if md.name in ("INDEX.md", "README.md"):
            continue
        # Compare the path inside the base, not the absolute one: a base may
        # itself live under a directory called `raw`, and its articles are still
        # articles.
        rel = md.relative_to(kb)
        if rel.parts and rel.parts[0] in ("raw", "attachments"):
            continue
        yield md


def read_article(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    fm, body = fm_parse(text)
    return fm, body


def _frontmatter_head(md: Path) -> dict:
    """Frontmatter only, without reading the whole article (used to scan a base)."""
    try:
        with md.open("r", encoding="utf-8", errors="replace") as handle:
            head = handle.read(4096)
    except OSError:
        return {}
    fm, _ = fm_parse(head)
    return fm


def _article_mtime(md: Path) -> float:
    try:
        return md.stat().st_mtime
    except OSError:
        return 0.0


def selected_articles(kb: Path, manifest: dict | None = None):
    """One article per page id, plus the files that lost the tie.

    A base can hold files from several imports, and a page id can end up on two
    files (an older import with another title, an export that repeats an id, a
    hand-added copy). The index has one row per id, so it must choose: the file
    the manifest points at, otherwise the newest one. Everything else is reported
    instead of crashing the whole import on a UNIQUE constraint.
    """
    preferred = {str(pid): str(row.get("path") or "")
                 for pid, row in (manifest or {}).items() if isinstance(row, dict)}
    candidates: dict[str, list[tuple[float, Path, dict, str]]] = {}
    for md in iter_articles(kb):
        fm = _frontmatter_head(md)
        pid = str(fm.get("id") or "")
        if not pid:
            continue
        rel = md.relative_to(kb).as_posix()
        candidates.setdefault(pid, []).append((_article_mtime(md), md, fm, rel))

    chosen, duplicates = [], []
    for pid, entries in candidates.items():
        if len(entries) == 1:
            chosen.append((pid, entries[0][1], entries[0][2], entries[0][3]))
            continue
        wanted = preferred.get(pid, "")
        entries.sort(key=lambda entry: (entry[3] == wanted, entry[0]), reverse=True)
        keep = entries[0]
        chosen.append((pid, keep[1], keep[2], keep[3]))
        duplicates.extend((pid, entry[3]) for entry in entries[1:])
    return chosen, duplicates


def build_index(kb: Path, manifest: dict | None = None):
    L = kb_layout(kb)
    manifest = manifest if manifest is not None else load_manifest(L["manifest"])
    selected, duplicates = selected_articles(kb, manifest)
    by_space = {}
    for _pid, md, fm, rel in selected:
        space = fm.get("space") or "unsorted"
        by_space.setdefault(space, []).append((fm, rel))
    for space in by_space:
        by_space[space].sort(key=lambda x: x[0].get("title", "").lower())

    def is_stale(fm):
        ra = fm.get("review_after") or ""
        return bool(ra) and ra < dt.date.today().isoformat()

    total = sum(len(v) for v in by_space.values())
    stale = sum(1 for v in by_space.values() for fm, _ in v if is_stale(fm) or fm.get("status") == "deprecated")
    lines = [
        "# Knowledge base index",
        "",
        f"Pages: **{total}** · spaces: **{len(by_space)}** · stale/deprecated: **{stale}** · "
        f"generated: {dt.date.today().isoformat()}",
        "",
        "Read the header of every article before trusting it: `source_updated`, `status`, "
        "`review_after`. Volatile facts older than ~6 months must be re-verified.",
        "",
    ]
    for space in sorted(by_space):
        items = by_space[space]
        lines.append(f"## {space} ({len(items)})")
        lines.append("")
        for fm, rel in items:
            flags = []
            if fm.get("status") == "deprecated":
                flags.append("DEPRECATED")
            elif is_stale(fm):
                flags.append("review")
            upd = fm.get("source_updated", "")
            if upd and upd != "unknown":
                flags.append(upd[:7])
            suffix = f" — {', '.join(flags)}" if flags else ""
            anchor = rel
            lines.append(f"- [{fm.get('title', '')}]({anchor}){suffix}")
        lines.append("")
    L["index"].write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_fts(kb: Path, manifest: dict | None = None):
    L = kb_layout(kb)
    db = L["db"]
    if db.exists():
        db.unlink()
    con = sqlite3.connect(db)
    # The vocabulary is built through a virtual table; a file-backed temp store
    # would need a writable directory next to a base that may be read-only for the
    # caller, so keep it in memory.
    con.execute("PRAGMA temp_store = memory")
    con.executescript(
        """
        CREATE TABLE meta(
            id TEXT PRIMARY KEY, title TEXT, space TEXT, path TEXT,
            source_updated TEXT, status TEXT, review_after TEXT, tags TEXT);
        CREATE VIRTUAL TABLE fts USING fts5(
            id UNINDEXED, title, body, tokenize="unicode61 remove_diacritics 2", prefix="2 3 4");
        CREATE TABLE vocab(term TEXT PRIMARY KEY, freq INTEGER) WITHOUT ROWID;
        """
    )
    rows, fts_rows = [], []
    selected, duplicates = selected_articles(kb, manifest)
    for pid, md, fm, rel in selected:
        _fm, body = read_article(md)
        rows.append((pid, fm.get("title", ""), fm.get("space", ""), rel,
                     fm.get("source_updated", ""), fm.get("status", ""),
                     fm.get("review_after", ""), ",".join(_as_list(fm.get("tags")))))
        fts_rows.append((pid, fm.get("title", ""), fts_clean(body)))
    if duplicates:
        preview = ", ".join(f"{pid} ({rel})" for pid, rel in duplicates[:5])
        print(f"warning: {len(duplicates)} article file(s) repeat a page id and are not indexed: "
              f"{preview}{' …' if len(duplicates) > 5 else ''}", file=sys.stderr)
    con.executemany("INSERT INTO meta VALUES(?,?,?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO fts(id,title,body) VALUES(?,?,?)", fts_rows)
    # One row per indexed term with its occurrence count: the search reads it to
    # guess a mistyped word, and a search must never have to scan the whole
    # vocabulary to do that.
    con.execute("CREATE VIRTUAL TABLE temp.vocab_src USING fts5vocab(main, fts, 'instance')")
    con.execute("INSERT INTO main.vocab(term, freq) SELECT term, count(*) FROM temp.vocab_src GROUP BY term")
    con.execute("DROP TABLE temp.vocab_src")
    con.execute(f"PRAGMA user_version = {FTS_VERSION}")
    con.commit()
    con.close()
    return len(rows)


def _as_list(v):
    if not v:
        return []
    if isinstance(v, list):
        return v
    return [x.strip() for x in str(v).split(",") if x.strip()]


def fts_clean(markdown: str) -> str:
    """Strip markdown syntax for the search index so snippets read as prose."""
    s = markdown
    s = re.sub(r"```[^\n]*\n(.*?)```", lambda m: m.group(1), s, flags=re.S)
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"^\s*\|?[\s:|-]*-{2,}[\s:|-]*\|?\s*$", " ", s, flags=re.M)
    s = s.replace("|", " ")
    s = re.sub(r"^\s*#{1,6}\s*", "", s, flags=re.M)
    s = re.sub(r"^\s*>\s?", "", s, flags=re.M)
    s = re.sub(r"\[![A-Z]+\]\s*", "", s)
    s = re.sub(r"</?[a-zA-Z][^>]*>", " ", s)
    s = re.sub(r"\*\*|__|~~", "", s)
    s = s.replace("`", "")
    s = re.sub(r"^\s*[-*+]\s+\[[ xX]\]\s*", "", s, flags=re.M)
    s = re.sub(r"[ \t]+", " ", s)
    return s


def ensure_fts(kb: Path) -> Path:
    L = kb_layout(kb)
    db = L["db"]
    newest = 0.0
    for md in iter_articles(kb):
        newest = max(newest, md.stat().st_mtime)
    stale = not db.exists() or db.stat().st_mtime < newest
    if not stale:
        try:
            con = sqlite3.connect(db)
            ver = con.execute("PRAGMA user_version").fetchone()[0]
            con.close()
            stale = ver != FTS_VERSION
        except sqlite3.DatabaseError:
            stale = True
    if stale:
        build_fts(kb)
    return db


# --------------------------------------------------------------------------
# search / get / audit / stats
# --------------------------------------------------------------------------

# Search stages, in the order a query walks them. The plugin asks for the same
# answer through `search --json`, so the expression shape, the weights and the
# order below are a contract: change them together and re-run the stand in
# engine/tests/fuzzy_bench.py.
SEARCH_LIMIT = 6
SEARCH_CANDIDATES = 3
SEARCH_LATIN = "abcdefghijklmnopqrstuvwxyz"
SEARCH_CYRILLIC = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
SEARCH_DIGITS = "0123456789"


def search_terms(query) -> list:
    """The words a query is reduced to: two characters or more, safe for FTS5."""
    return [t for t in re.findall(r"[\w-]+", " ".join(query), re.UNICODE) if len(t) > 1]


def _match_all(terms) -> str:
    return " AND ".join(f'"{t}"*' for t in terms)


def _match_any(terms) -> str:
    return "(" + " OR ".join(f'"{t}"' for t in terms) + ")"


def _rank(con, match: str, limit: int, space: str = "", status: str = "") -> list:
    """Rank one MATCH expression the way every caller of search sees it."""
    sql = ("SELECT m.id, m.title, m.space, m.path, m.source_updated, m.status, m.review_after,"
           " snippet(fts, 2, '«', '»', ' … ', 18) AS snip"
           " FROM fts JOIN meta m ON m.id = fts.id WHERE fts MATCH ?")
    params = [match]
    if space:
        sql += " AND m.space LIKE ?"
        params.append(f"%{space}%")
    if status:
        sql += " AND m.status = ?"
        params.append(status)
    sql += " ORDER BY bm25(fts, 8.0, 1.0) LIMIT ?"
    params.append(limit)
    try:
        return con.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []


def _has_vocab(con) -> bool:
    """An index built before the vocabulary table cannot correct a typo."""
    try:
        return bool(con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vocab'").fetchone())
    except sqlite3.Error:
        return False


def _alphabet(word: str) -> str:
    if any("а" <= char <= "я" or char == "ё" for char in word):
        return SEARCH_CYRILLIC
    if any(char in SEARCH_DIGITS for char in word):
        return SEARCH_LATIN + SEARCH_DIGITS
    return SEARCH_LATIN


def _edits(word: str) -> set:
    """Every word one edit away: a character deleted, inserted, replaced or swapped."""
    letters = _alphabet(word)
    out = {word[:i] + word[i + 1:] for i in range(len(word))}
    out |= {word[:i] + word[i + 1] + word[i] + word[i + 2:] for i in range(len(word) - 1)}
    for i in range(len(word) + 1):
        out |= {word[:i] + char + word[i:] for char in letters}
    for i in range(len(word)):
        out |= {word[:i] + char + word[i + 1:] for char in letters}
    out.discard(word)
    return out


def _corrections(con, word: str, count: int = SEARCH_CANDIDATES) -> list:
    """The indexed words nearest to `word`, the most frequent first."""
    # A term longer than this is an id or a hash, not a word with a typo, and its
    # edit set would cost more than the whole search.
    if not 2 <= len(word) <= 32:
        return []
    variants = sorted(_edits(word))
    found = []
    try:
        for start in range(0, len(variants), 400):
            chunk = variants[start:start + 400]
            marks = ",".join("?" * len(chunk))
            # `main.` is required: a temporary `vocab` table (fts5vocab) shadows the
            # persistent one for an unqualified name.
            found.extend(con.execute(f"SELECT term, freq FROM main.vocab WHERE term IN ({marks})", chunk))
    except sqlite3.OperationalError:
        # A vocabulary from another layout is not worth failing a search over.
        return []
    found.sort(key=lambda row: (-row[1], len(row[0]), row[0]))
    return [row[0] for row in found[:count]]


def _fuse(lists, limit: int) -> list:
    """Strict hits first, then the relaxed ones: an exact hit never moves down."""
    seen, out = set(), []
    for rows in lists:
        for row in rows:
            if row[0] in seen:
                continue
            seen.add(row[0])
            out.append(row)
            if len(out) >= limit:
                return out
    return out


def search_con(con, terms, limit: int = SEARCH_LIMIT, space: str = "", status: str = "",
               fuzzy: bool = True, candidates: int = SEARCH_CANDIDATES):
    """Answer one query: strictly first, relaxed only when the strict hits are thin.

    Returns `(rows, note)`. The note is empty unless a relaxed stage contributed,
    so a caller can tell the model that its query was not taken literally.
    """
    terms = list(terms)
    if not terms:
        return [], ""
    strict = _rank(con, _match_all(terms), limit, space, status)
    if len(strict) >= limit or not fuzzy:
        return strict, ""
    lists, notes = [strict], []
    seen = {row[0] for row in strict}

    def take(rows) -> bool:
        """Keep a relaxed stage only when it adds a hit the answer does not have."""
        fresh = [row for row in rows if row[0] not in seen]
        if not fresh:
            return False
        seen.update(row[0] for row in fresh)
        lists.append(fresh)
        return True

    if _has_vocab(con):
        for index, term in enumerate(terms):
            if len(seen) >= limit:
                break
            fixed = _corrections(con, term, candidates)
            if not fixed:
                continue
            rest = terms[:index] + terms[index + 1:]
            match = _match_any(fixed) + (" AND " + _match_all(rest) if rest else "")
            if take(_rank(con, match, limit, space, status)):
                notes.append(f'corrected "{term}" to "{fixed[0]}"')
                break
    if len(terms) > 1 and len(seen) < limit:
        for index in range(len(terms)):
            rest = terms[:index] + terms[index + 1:]
            if take(_rank(con, _match_all(rest), limit, space, status)):
                notes.append(f'dropped "{terms[index]}"')
                break
    return _fuse(lists, limit), "; ".join(notes)


def cmd_search(args) -> int:
    kb = Path(args.kb).expanduser()
    if not kb.exists():
        print(f"error: no KB at {kb}", file=sys.stderr)
        return 2
    terms = search_terms(args.query)
    if not terms:
        print("error: empty query", file=sys.stderr)
        return 2
    if getattr(args, "reuse_index", False):
        db = kb_layout(kb)["db"]
        if not db.exists():
            print(f"error: no search index at {db}", file=sys.stderr)
            return 2
    else:
        db = ensure_fts(kb)
    con = sqlite3.connect(db)
    try:
        rows, note = search_con(con, terms, args.n, args.space, args.status, args.fuzzy)
    finally:
        con.close()
    cleaned = [(rid, title, space, path, upd, status, review,
                re.sub(r"\s+", " ", snip or "").strip())
               for rid, title, space, path, upd, status, review, snip in rows]
    if args.json:
        print(json.dumps({
            "hits": [{"id": rid, "title": title, "space": space, "path": path,
                      "updated": upd, "status": status, "review_after": review,
                      "snippet": snip}
                     for rid, title, space, path, upd, status, review, snip in cleaned],
            "note": note,
        }, ensure_ascii=False))
        return 0
    if not cleaned:
        print("no matches")
        return 0
    for rid, title, space, path, upd, status, review, snip in cleaned:
        flags = []
        if status and status != "current":
            flags.append(status.upper())
        if review and review < dt.date.today().isoformat():
            flags.append("review-due")
        flag = f" [{' ✕ '.join(flags)}]" if flags else ""
        print(f"\n{title}  ({space}){flag}")
        print(f"  id={rid}  updated={upd or '?'}  file={path}")
        print(f"  {snip}")
    if note:
        print(f"\nnote: {note}")
    print()
    return 0


def cmd_get(args) -> int:
    kb = Path(args.kb).expanduser()
    db = ensure_fts(kb)
    con = sqlite3.connect(db)
    row = con.execute("SELECT path FROM meta WHERE id = ? OR title LIKE ? LIMIT 1",
                      (args.id, f"%{args.id}%")).fetchone()
    con.close()
    if not row:
        print(f"error: no article matching {args.id!r}", file=sys.stderr)
        return 2
    path = kb / row[0]
    print(path.read_text(encoding="utf-8"))
    return 0


def cmd_audit(args) -> int:
    kb = Path(args.kb).expanduser()
    manifest = load_manifest(kb_layout(kb)["manifest"])
    today = dt.date.today()
    cutoff = today - dt.timedelta(days=30 * args.months)
    items = []
    for md in iter_articles(kb):
        fm, body = read_article(md)
        if not fm.get("id"):
            continue
        reasons = []
        if fm.get("status") == "deprecated":
            reasons.append("deprecated")
        ra = fm.get("review_after") or ""
        if ra and ra < today.isoformat():
            reasons.append(f"review_after {ra}")
        upd = fm.get("source_updated") or ""
        if upd and upd != "unknown":
            try:
                if dt.date.fromisoformat(upd) < cutoff:
                    reasons.append(f"source older than {args.months} months")
            except ValueError:
                pass
        else:
            reasons.append("source date unknown")
        sig = (manifest.get(fm["id"]) or {}).get("signals") or signal_counts(body)
        if sig:
            reasons.append("signals: " + ", ".join(f"{k}={v}" for k, v in sorted(sig.items())))
        if reasons:
            items.append({
                "id": fm["id"], "title": fm.get("title", ""), "space": fm.get("space", ""),
                "path": md.relative_to(kb).as_posix(), "updated": upd or None,
                "status": fm.get("status"), "reasons": reasons,
            })
    items.sort(key=lambda x: (x["status"] != "deprecated", x["updated"] or "0000"))
    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return 0
    print(f"{len(items)} article(s) need attention\n")
    for it in items:
        print(f"{it['title']}  ({it['space']})  [{it['updated'] or '?'}]")
        print(f"  {it['path']}")
        print(f"  {', '.join(it['reasons'])}")
    return 0


def cmd_stats(args) -> int:
    kb = Path(args.kb).expanduser()
    L = kb_layout(kb)
    manifest = load_manifest(L["manifest"])
    selected, duplicates = selected_articles(kb, manifest)
    by_status, by_space = {}, {}
    for _pid, _md, fm, _rel in selected:
        status = fm.get("status") or "?"
        by_status[status] = by_status.get(status, 0) + 1
        space = fm.get("space") or "?"
        by_space[space] = by_space.get(space, 0) + 1
    print(f"kb: {kb}")
    print(f"articles: {sum(by_status.values())}   manifest rows: {len(manifest)}")
    print("status: " + ", ".join(f"{k}={v}" for k, v in sorted(by_status.items())))
    print("spaces: " + ", ".join(f"{k}={v}" for k, v in sorted(by_space.items())))
    if duplicates:
        print(f"duplicates: {len(duplicates)} file(s) repeat a page id and are not indexed "
              f"(the next import removes them)")
    print(f"index: {'yes' if L['index'].exists() else 'no'}   db: {'yes' if L['db'].exists() else 'no'}")
    return 0


# --------------------------------------------------------------------------
# portable base archives
# --------------------------------------------------------------------------

BASE_FORMAT = "dsh-knowledge-base-base"
LEGACY_BASE_FORMAT = "dsh-confluence-kb-base"
BASE_FORMAT_VERSION = 1
BASE_ARCHIVE_META = "knowledge-base.json"
LEGACY_BASE_ARCHIVE_META = "confluence-kb.json"
BASE_ARCHIVE_PREFIX = "kb/"


def _is_article_rel(rel: PurePosixPath) -> bool:
    """A corpus article, not the index and not a `.md` attachment.

    Attachments are carried by the archive like any other file, but a page that
    happens to attach a markdown file must not inflate the article count.
    """
    if not rel.parts or rel.parts[0] == "attachments":
        return False
    return rel.name.endswith(".md") and rel.name not in ("INDEX.md", "README.md")


def _is_article_member(name: str) -> bool:
    """The same rule for an archive member written as `kb/<path>`."""
    if not name.startswith(BASE_ARCHIVE_PREFIX):
        return False
    rel = PurePosixPath(name[len(BASE_ARCHIVE_PREFIX):])
    return _is_article_rel(rel)


def _archive_skip(rel: PurePosixPath) -> bool:
    """Files that are not part of the corpus a base can be moved with."""
    if not rel.parts:
        return True
    if rel.parts[0] == "raw":          # extracted export, recreated by an import
        return True
    return rel.as_posix() == "connection.json"  # v1 single-connection state


def _archive_entries(kb: Path):
    """Every file the archive carries, with `raw/` and v1 state pruned early.

    Pruning during the walk matters: `raw/` holds the extracted input archive and
    can be many gigabytes, so enumerating it first would delay the first progress
    line by seconds for nothing.
    """
    for root, dirs, files in os.walk(kb):
        here = Path(root)
        rel_root = here.relative_to(kb)
        if not rel_root.parts:
            dirs[:] = [name for name in dirs if name != "raw"]
        dirs.sort()
        for name in sorted(files):
            path = here / name
            rel = PurePosixPath(*path.relative_to(kb).parts)
            if _archive_skip(rel):
                continue
            yield path, rel


def cmd_pack(args) -> int:
    kb = Path(args.kb).expanduser()
    out = Path(args.out).expanduser()
    meta: dict = {}
    if args.meta:
        try:
            meta = json.loads(Path(args.meta).read_text(encoding="utf-8"))
        except Exception as exc:
            print(json.dumps({"ok": False, "code": "meta-unreadable", "detail": str(exc)}))
            return 2
        if not isinstance(meta, dict):
            print(json.dumps({"ok": False, "code": "meta-invalid"}))
            return 2
    if not kb.is_dir():
        print(json.dumps({"ok": False, "code": "kb-missing", "path": str(kb)}))
        return 2
    payload = {
        "format": BASE_FORMAT,
        "version": BASE_FORMAT_VERSION,
        "exported_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source": meta,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    files = 0
    articles = 0
    entries = list(_archive_entries(kb))
    meta_text = json.dumps(payload, ensure_ascii=False, indent=2)
    total = len(meta_text.encode("utf-8")) + sum(path.stat().st_size for path, _rel in entries)
    done = 0

    def report(value: int) -> None:
        if args.progress:
            print(f"PACK {value}/{total}", file=sys.stderr, flush=True)

    try:
        report(0)
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr(BASE_ARCHIVE_META, meta_text)
            done += len(meta_text.encode("utf-8"))
            for path, rel in entries:
                zf.write(path, BASE_ARCHIVE_PREFIX + rel.as_posix())
                done += path.stat().st_size
                files += 1
                if _is_article_rel(rel):
                    articles += 1
                report(done)
        tmp.replace(out)
    except Exception as exc:
        try:
            tmp.unlink()
        except Exception:
            pass
        print(json.dumps({"ok": False, "code": "pack-failed", "detail": str(exc)[:300]}))
        return 2
    if args.json:
        print(json.dumps({
            "ok": True, "path": str(out), "bytes": out.stat().st_size,
            "files": files, "articles": articles,
        }, ensure_ascii=False))
    else:
        print(f"packed {files} file(s), {articles} article(s) -> {out} ({out.stat().st_size} bytes)")
    return 0


def _safe_member(name: str) -> bool:
    """Only relative `kb/...` paths; no absolute paths, drive letters or `..`."""
    if not name or name.startswith("/") or "\\" in name:
        return False
    rel = PurePosixPath(name)
    if any(part in ("..", "") for part in rel.parts):
        return False
    if ":" in rel.parts[0]:
        return False
    return True


def _read_archive_meta(zf: zipfile.ZipFile) -> dict:
    names = zf.namelist()
    meta_name = BASE_ARCHIVE_META if BASE_ARCHIVE_META in names else LEGACY_BASE_ARCHIVE_META
    if meta_name not in names:
        raise ValueError("archive-meta-missing")
    payload = json.loads(zf.read(meta_name).decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("format") not in (BASE_FORMAT, LEGACY_BASE_FORMAT):
        raise ValueError("archive-format")
    if payload.get("version") != BASE_FORMAT_VERSION:
        raise ValueError("archive-version")
    source = payload.get("source")
    if source is not None and not isinstance(source, dict):
        raise ValueError("archive-meta-invalid")
    return payload


def cmd_unpack(args) -> int:
    archive = Path(args.archive).expanduser()
    if not archive.is_file():
        print(json.dumps({"ok": False, "code": "archive-missing", "path": str(archive)}))
        return 2
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile:
        print(json.dumps({"ok": False, "code": "archive-invalid"}))
        return 2
    with zf:
        try:
            payload = _read_archive_meta(zf)
        except ValueError as exc:
            print(json.dumps({"ok": False, "code": str(exc)}))
            return 2
        names = zf.namelist()
        if not any(name.startswith(BASE_ARCHIVE_PREFIX) for name in names):
            print(json.dumps({"ok": False, "code": "archive-empty"}))
            return 2
        unsafe = [name for name in names if not _safe_member(name)]
        if unsafe:
            print(json.dumps({"ok": False, "code": "archive-unsafe", "detail": unsafe[0]}))
            return 2
        members = [name for name in names if name.startswith(BASE_ARCHIVE_PREFIX)]
        articles = sum(1 for name in members if _is_article_member(name))
        summary = {
            "ok": True,
            "path": str(archive),
            "bytes": archive.stat().st_size,
            "files": len(members),
            "articles": articles,
            "source": payload.get("source") or {},
            "exported_at": payload.get("exported_at") or "",
        }
        if args.check:
            print(json.dumps(summary, ensure_ascii=False))
            return 0
        kb = Path(args.kb).expanduser()
        try:
            kb.mkdir(parents=True, exist_ok=True)
            for name in members:
                rel = PurePosixPath(name).relative_to(BASE_ARCHIVE_PREFIX.rstrip("/"))
                target = kb.joinpath(*rel.parts)
                if name.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(name) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
        except Exception as exc:
            print(json.dumps({"ok": False, "code": "unpack-failed",
                              "detail": str(exc)[:300], "kb": str(kb)}))
            return 2
        print(json.dumps({**summary, "kb": str(kb)}, ensure_ascii=False))
        return 0


# --------------------------------------------------------------------------
# REST API import (Confluence Server / Data Center, incl. 8.x)
# --------------------------------------------------------------------------

class ConfluenceError(RuntimeError):
    pass


def _auth_headers(token: str, user: str, password: str) -> dict:
    headers = {"Accept": "application/json", "User-Agent": f"dsh-knowledge-base/{VERSION}"}
    if token:
        headers["Authorization"] = "Bearer " + token
    elif user:
        raw = f"{user}:{password}".encode("utf-8")
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
    return headers


def _http(url: str, headers: dict, insecure: bool = False, retries: int = 3,
          retry_429: bool = True) -> bytes:
    ctx = ssl._create_unverified_context() if insecure else ssl.create_default_context()
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=90, context=ctx) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read()[:300].decode("utf-8", "replace")
            except Exception:
                pass
            transient = exc.code in (500, 502, 503, 504) \
                or (exc.code == 429 and retry_429)
            if transient and attempt < retries - 1:
                time.sleep(2 ** attempt)
                last = exc
                continue
            if exc.code == 401:
                raise ConfluenceError(
                    "401 Unauthorized: check the token (a Personal Access Token needs "
                    "'Authorization: Bearer', not a cookie) and that it has not expired") from None
            if exc.code == 403:
                raise ConfluenceError(f"403 Forbidden for {url}: the token's user cannot see this") from None
            if exc.code == 429:
                # The server says how long to wait; a run that understands that
                # number waits it instead of counting the request as a failure.
                after = ""
                try:
                    header = exc.headers.get("Retry-After") if exc.headers else None
                except Exception:
                    header = None
                if header:
                    after = f" (Retry-After: {header})"
                raise ConfluenceError(f"HTTP 429 for {url}: {body}{after}") from None
            raise ConfluenceError(f"HTTP {exc.code} for {url}: {body}") from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            # A rejected certificate arrives wrapped in URLError, and retrying
            # cannot fix it: name the cause and the flag instead of "cannot reach".
            if isinstance(reason, ssl.SSLCertVerificationError) \
                    or "CERTIFICATE_VERIFY_FAILED" in str(reason):
                raise ConfluenceError(
                    f"TLS certificate rejected for {url}: {reason}. "
                    f"Pass --insecure to accept an expired or self-signed certificate "
                    f"(traffic stays encrypted, the server is not verified)") from None
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
                last = exc
                continue
            raise ConfluenceError(f"cannot reach {url}: {exc.reason}") from None
        except ssl.SSLCertVerificationError as exc:
            raise ConfluenceError(
                f"TLS certificate rejected for {url}: {exc}. "
                f"Pass --insecure to accept an expired or self-signed certificate "
                f"(traffic stays encrypted, the server is not verified)") from None
        except (http.client.HTTPException, TimeoutError, ConnectionError, OSError) as exc:
            # A body cut short, a reset connection or a timeout. An antivirus or a
            # proxy that truncates a download is the usual cause, and the file that
            # arrived is not the file the server means to send: retry, then report
            # it as a failed download instead of letting IncompleteRead escape and
            # kill the whole import.
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
                last = exc
                continue
            raise ConfluenceError(
                f"download failed after {retries} attempts for {url}: "
                f"{type(exc).__name__}: {exc}") from None
    raise ConfluenceError(f"giving up on {url}: {last}")


def _api_json(base: str, path: str, headers: dict, params: dict | None, insecure: bool) -> dict:
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    raw = _http(url, headers, insecure)
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ConfluenceError(f"expected JSON from {url}, got {raw[:120]!r}") from None


def _paged(base: str, path: str, headers: dict, params: dict, insecure: bool, limit: int = 50):
    """Walk a start/limit listing.

    Servers differ in how they signal the end: some return fewer rows than
    asked for, some keep repeating the last page. Stopping on an empty page
    and on a page of already-seen ids covers both.
    """
    start = 0
    seen: set[str] = set()
    while True:
        page_params = dict(params)
        page_params.update({"start": start, "limit": limit})
        data = _api_json(base, path, headers, page_params, insecure)
        batch = data.get("results") or []
        if not batch:
            return
        fresh = []
        for row in batch:
            key = str(row.get("id") or row.get("key") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            fresh.append(row)
        if not fresh:
            return
        for row in fresh:
            yield row
        start += len(batch)
        if start > 200000:
            return


def api_spaces(base: str, headers: dict, space_types: list[str], insecure: bool) -> list[dict]:
    """Every space the token can read, paginated with start/limit (Data Center style)."""
    found: dict[str, dict] = {}
    for stype in space_types:
        for row in _paged(base, "/rest/api/space", headers, {"type": stype}, insecure, limit=100):
            key = row.get("key")
            if key and key not in found:
                found[key] = {"key": key, "name": row.get("name") or key, "type": stype}
    return list(found.values())


def api_pages(base: str, headers: dict, space_key: str, since: str, insecure: bool):
    """Yield current pages of one space, with rendered HTML (body.view)."""
    expand = "version,space,body.view"
    if since:
        cql = f'type=page and space="{space_key}" and lastmodified > "{since}"'
        yield from _paged(base, "/rest/api/content/search", headers,
                          {"cql": cql, "expand": expand}, insecure)
    else:
        yield from _paged(base, "/rest/api/content", headers,
                          {"spaceKey": space_key, "type": "page", "status": "current",
                           "expand": expand}, insecure)


def api_attachments(base: str, headers: dict, page_id: str, insecure: bool) -> list[dict]:
    data = _api_json(base, f"/rest/api/content/{page_id}/child/attachment", headers,
                     {"limit": 200, "expand": "version"}, insecure)
    return data.get("results") or []


def _space_folder(key: str) -> str:
    folder = re.sub(r"[^A-Za-z0-9._-]", "_", key or "SPACE")
    return folder or "SPACE"


def _space_index_html(key: str, name: str) -> str:
    esc = lambda s: (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>{esc(key)} ({esc(name)})</title></head>
<body><div id="main-content" class="pageSection">
<table class="confluenceTable">
<tr><th class="confluenceTh">Key</th><td class="confluenceTd">{esc(key)}</td></tr>
<tr><th class="confluenceTh">Name</th><td class="confluenceTd">{esc(name)}</td></tr>
</table></div></body></html>"""


def _page_html(page: dict, space_name: str, base: str) -> str:
    pid = str(page.get("id"))
    title = page.get("title") or pid
    version = page.get("version") or {}
    when = (version.get("when") or "")[:10]
    body = ((page.get("body") or {}).get("view") or {}).get("value") or ""
    esc = lambda s: (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    meta = f'<span class="last-modified">Last modified on {when}</span>' if when else ""
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta name="ajs-page-id" content="{pid}">
<meta name="ajs-space-name" content="{esc(space_name)}">
<title>{esc(space_name)} : {esc(title)}</title>
<link rel="canonical" href="{base}/pages/viewpage.action?pageId={pid}">
</head><body>
<div class="page-metadata">{meta}</div>
<div id="main-content" class="wiki-content group">
{body}
</div></body></html>"""


def _reported_total(data: dict) -> int:
    try:
        return max(int(data.get("totalSize") or 0), 0)
    except (TypeError, ValueError):
        return 0


def api_total(base: str, headers: dict, space_key: str, since: str, insecure: bool) -> int:
    """Page count the fetcher will walk for one space (one cheap request).

    Confluence reports the count as `totalSize`, but only the CQL search endpoint
    is guaranteed to carry it: Confluence Server answers `/rest/api/content`
    without the field, so a full import used to show processed pages and no
    denominator. Ask the search endpoint first — with the `since` clause when one
    applies — and keep the plain listing as a fallback for installations whose
    search API is restricted. A server that reports neither yields 0, which
    readers must treat as "unknown total" rather than "nothing to do".
    """
    cql = f'type=page and space="{space_key}"'
    if since:
        cql += f' and lastmodified > "{since}"'
    try:
        total = _reported_total(_api_json(base, "/rest/api/content/search", headers,
                                          {"cql": cql, "limit": 1}, insecure))
        if total:
            return total
    except ConfluenceError:
        pass
    if since:
        return 0
    try:
        return _reported_total(_api_json(base, "/rest/api/content", headers,
                                         {"spaceKey": space_key, "type": "page",
                                          "status": "current", "limit": 1}, insecure))
    except ConfluenceError:
        return 0


def _quote_url(url: str) -> str:
    """Percent-encode characters a server or an export left raw in a URL path.

    Attachment titles end up in `_links.download` verbatim on some deployments
    ("image 21:0:24.png"), and `http.client` refuses a URL with a raw space.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    path = urllib.parse.quote(parts.path, safe="/%:@!$&'()*+,;=~-._")
    query = urllib.parse.quote(parts.query, safe="=&%:@!$'()*+,;~-._/?")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


def build_export_from_api(args, base: str, headers: dict, spaces: list[dict], out_path: Path,
                          progress: Progress = NO_PROGRESS) -> dict:
    """Write an export-shaped zip so the same importer handles API and file input."""
    stats = {"pages": 0, "attachments": 0, "bytes": 0, "empty": 0}
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for sp in spaces:
            key, name = sp["key"], sp["name"]
            folder = _space_folder(key)
            zf.writestr(f"{folder}/index.html", _space_index_html(key, name))
            print(f"  space {key} ({name})…", file=sys.stderr)
            for page in api_pages(base, headers, key, args.since, args.insecure):
                pid = str(page.get("id"))
                progress.tick(key)
                view = ((page.get("body") or {}).get("view") or {}).get("value") or ""
                if not view.strip():
                    stats["empty"] += 1
                    continue
                zf.writestr(f"{folder}/{pid}.html", _page_html(page, name, base))
                stats["pages"] += 1
                if stats["pages"] % 25 == 0:
                    print(f"    {stats['pages']} pages…", file=sys.stderr)
                if args.no_attachments:
                    continue
                for att in api_attachments(base, headers, pid, args.insecure):
                    fname = att.get("title") or ""
                    link = (att.get("_links") or {}).get("download") or ""
                    if not fname or not link:
                        continue
                    # A page title may contain ':' or '"'; the archive we build
                    # must be extractable on Windows.
                    fname = safe_component(fname)
                    if link.startswith("http"):
                        att_url = link
                    else:
                        att_url = base + link
                    att_url = _quote_url(att_url)
                    try:
                        blob = _http(att_url, headers, args.insecure)
                    except ConfluenceError as exc:
                        print(f"    attachment {fname} skipped: {exc}", file=sys.stderr)
                        continue
                    zf.writestr(f"{folder}/attachments/{pid}/{fname}", blob)
                    stats["attachments"] += 1
                    stats["bytes"] += len(blob)
    return stats


# --------------------------------------------------------------------------
# Jira (REST API 2, Server / Data Center)
# --------------------------------------------------------------------------

#: Fields the query asks for: what the article header shows plus the body parts.
JIRA_FIELDS = ",".join([
    "summary", "status", "issuetype", "priority", "assignee", "reporter", "labels",
    "created", "updated", "description", "comment", "attachment", "project", "parent",
    "resolution",
])
JIRA_PAGE_SIZE = 50
#: A query with no criteria at all: every issue Jira is willing to show us.
#:
#: A literal date, not a relative period. Jira's period parser takes at most four
#: digits per component, so the obvious `-36500d` is refused with "Date value
#: '-36500d' for field 'created' is invalid"; a date has no such limit and matches
#: every existing issue.
JIRA_EVERYTHING = 'created >= "1970-01-01"'


def _jira_error_help(exc: Exception) -> str:
    """Point at the likely cause instead of repeating the HTTP status."""
    text = str(exc)
    if "401" in text:
        return ("401 Unauthorized: check the token (Jira Server / Data Center personal "
                "access token goes in 'Authorization: Bearer') or the user and password")
    if "403" in text:
        return "403 Forbidden: this account cannot read the requested projects or issues"
    if "400" in text:
        # A 400 from /search is almost always the query itself: Jira answers with
        # `{"errorMessages": ["..."]}` and that sentence is the whole answer. The
        # raw JSON, with the URL and the field list, tells the reader nothing.
        start = text.find("{")
        if start >= 0:
            try:
                payload = json.loads(text[start:])
            except ValueError:
                payload = None
            messages = (payload or {}).get("errorMessages") or []
            if messages:
                return "Jira refused the query: " + "; ".join(str(m) for m in messages[:3])
    return text


def jira_identity(base: str, headers: dict, insecure: bool) -> dict:
    """Who the token belongs to; Jira answers 401 instead of an anonymous identity."""
    data = _api_json(base, "/rest/api/2/myself", headers, None, insecure)
    return {
        "name": str(data.get("name") or data.get("key") or ""),
        "displayName": str(data.get("displayName") or ""),
    }


def jira_projects(base: str, headers: dict, insecure: bool) -> list[dict]:
    """Every project the account can see (a plain array on Server, `values` on Cloud)."""
    data = _api_json(base, "/rest/api/2/project", headers, None, insecure)
    rows = data if isinstance(data, list) else (data.get("values") or data.get("results") or [])
    return [{"key": str(row.get("key") or ""), "name": str(row.get("name") or row.get("key") or "")}
            for row in rows if row.get("key")]


def jira_jql(spaces: str, since: str, jql: str) -> str:
    """Combine the project selection, the incremental window and a user query.

    The user's own `ORDER BY` is dropped: one order keeps the progress bar honest
    and makes a second run walk the same issues in the same sequence.
    """
    criteria = re.split(r"\border\s+by\b", jql or "", maxsplit=1, flags=re.I)[0].strip()
    keys = [k.strip() for k in (spaces or "").split(",") if k.strip()]
    parts = []
    if keys:
        parts.append("project in (" + ", ".join('"' + k.replace('"', "") + '"' for k in keys) + ")")
    if since:
        parts.append(f'updated >= "{since}"')
    if criteria:
        parts.append("(" + criteria + ")")
    query = " and ".join(parts) or JIRA_EVERYTHING
    return query + " ORDER BY updated ASC"


def jira_total(base: str, headers: dict, jql: str, insecure: bool) -> int:
    """How many issues the query matches: the denominator of the progress bar."""
    try:
        data = _api_json(base, "/rest/api/2/search", headers,
                         {"jql": jql, "startAt": 0, "maxResults": 1, "fields": "summary"}, insecure)
        return max(int(data.get("total") or 0), 0)
    except (ConfluenceError, ValueError, TypeError):
        return 0


def jira_issues(base: str, headers: dict, jql: str, insecure: bool):
    """Yield issues of one query, newest page after newest page."""
    start = 0
    seen: set[str] = set()
    while True:
        data = _api_json(base, "/rest/api/2/search", headers, {
            "jql": jql, "startAt": start, "maxResults": JIRA_PAGE_SIZE,
            "fields": JIRA_FIELDS, "expand": "renderedFields",
        }, insecure)
        batch = data.get("issues") or []
        if not batch:
            return
        fresh = []
        for row in batch:
            key = str(row.get("key") or row.get("id") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            fresh.append(row)
        if not fresh:
            # A server that repeats a page instead of ending the listing.
            return
        for row in fresh:
            yield row
        start += len(batch)
        total = int(data.get("total") or 0)
        if start >= total or start > 200000:
            return


def _jira_localize_attachment_urls(html: str, key: str, names: dict) -> str:
    """Point attachment images and links at the copy saved inside the base.

    The renderer already turns `/download/attachments/<id>/<name>` into a relative
    link, so rewriting Jira's own addresses to that shape keeps one code path for
    both sources.
    """
    def repl(match) -> str:
        aid = match.group(1) or match.group(2)
        name = names.get(aid or "")
        return f"/download/attachments/{key}/{name}" if name else match.group(0)
    return re.sub(r"/attachment/content/(\d+)|/secure/attachment/(\d+)/[^\"'\s>]*", repl, html)


def jira_download_attachments(issue: dict, base: str, headers: dict, kb: Path,
                              insecure: bool) -> dict:
    """Save an issue's attachments under `attachments/<key>/`; map id -> file name."""
    key = str(issue.get("key") or "")
    names: dict[str, str] = {}
    for att in (issue.get("fields") or {}).get("attachment") or []:
        aid = str(att.get("id") or "")
        raw_name = str(att.get("filename") or att.get("title") or "")
        link = str(att.get("content") or "")
        if not aid or not raw_name or not link:
            continue
        name = safe_component(raw_name)
        dst = kb / "attachments" / key / name
        # The API reports the size, so an attachment this base already holds is
        # not fetched again: a rerun after a cancelled import must not pull
        # gigabytes of the same files over a slow link.
        try:
            wanted = int(att.get("size"))
        except (TypeError, ValueError):
            wanted = None
        if wanted is not None and dst.exists() and dst.stat().st_size == wanted:
            names[aid] = name
            continue
        url = _quote_url(link if link.startswith("http") else base + link)
        try:
            blob = _http(url, headers, insecure)
        except ConfluenceError as exc:
            print(f"    attachment {name} skipped: {exc}", file=sys.stderr)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or dst.stat().st_size != len(blob):
            dst.write_bytes(blob)
        names[aid] = name
    return names


def jira_page(issue: dict, base: str, headers: dict, kb: Path, insecure: bool,
              id_map: dict, attachments: bool = True) -> dict:
    """One issue as a page record: header, description, comments, attachment list."""
    fields = issue.get("fields") or {}
    rendered = issue.get("renderedFields") or {}
    key = str(issue.get("key") or issue.get("id") or "")
    project = fields.get("project") or {}
    space = str(project.get("name") or project.get("key") or "Jira")
    summary = re.sub(r"\s+", " ", str(fields.get("summary") or "")).strip()
    title = f"{key}: {summary}" if summary else key
    rel = page_rel(space, title, key)

    # `--no-attachments` exists for exactly this source: a Jira with thousands of
    # issues has thousands of files, and a dry run must not write any of them.
    names = jira_download_attachments(issue, base, headers, kb, insecure) \
        if fields.get("attachment") and attachments else {}

    def to_md(html: str) -> str:
        if not html or not html.strip():
            return ""
        html = _jira_localize_attachment_urls(html, key, names)
        renderer = Renderer(id_map, key, set(), rel, origin="jira")
        return re.sub(r"\n{3,}", "\n\n", renderer.blocks(parse_html(html))).strip()

    def named(obj) -> str:
        return str((obj or {}).get("name") or (obj or {}).get("displayName") or "").strip()

    head = " · ".join(bit for bit in (f"**{key}**", named(fields.get("issuetype")),
                                      named(fields.get("status")), named(fields.get("priority")))
                      if bit)
    people = " · ".join(bit for bit in (
        ("Assignee: " + named(fields.get("assignee"))) if named(fields.get("assignee")) else "",
        ("Reporter: " + named(fields.get("reporter"))) if named(fields.get("reporter")) else "",
    ) if bit)
    labels = ", ".join(str(l) for l in (fields.get("labels") or []))
    updated = str(fields.get("updated") or "")[:10]
    trailer = " · ".join(bit for bit in (
        ("Labels: " + labels) if labels else "",
        ("Updated: " + updated) if updated else "",
    ) if bit)

    block = [f"> {head}"]
    if people:
        block.append(f"> {people}")
    if trailer:
        block.append(f"> {trailer}")
    block.append(f"> [Open in Jira]({base}/browse/{key})")

    parts = ["\n".join(block)]
    description = to_md(rendered.get("description") or "")
    if description:
        parts.append("## Description\n\n" + description)

    comments = []
    raw_comments = ((fields.get("comment") or {}).get("comments") or [])
    shown = ((rendered.get("comment") or {}).get("comments") or [])
    # Jira does not promise that both lists keep the same order: pair by id when
    # there is one, so a comment's text cannot land under another author's name.
    by_id = {str(item.get("id")): item for item in shown if item.get("id") is not None}
    for index, comment in enumerate(raw_comments):
        shown_item = by_id.get(str(comment.get("id")))
        if shown_item is None and index < len(shown):
            shown_item = shown[index]
        html = (shown_item or {}).get("body") or ""
        body = to_md(str(html or ""))
        if not body:
            continue
        author = named(comment.get("author")) or "unknown"
        when = str(comment.get("created") or "")[:16].replace("T", " ")
        comments.append(f"### {when} · {author}\n\n{body}".strip())
    if comments:
        parts.append("## Comments\n\n" + "\n\n".join(comments))

    if names:
        rows = [f"- [{name}](../attachments/{key}/{name})" for name in sorted(set(names.values()))]
        parts.append("## Attachments\n\n" + "\n".join(rows))

    return {
        "id": key,
        "space": space,
        "title": title,
        "label": key,
        "rel": rel,
        "url": f"{base}/browse/{key}",
        "source_updated": updated,
        "body": "\n\n".join(parts),
    }


def cmd_fetch_jira(args) -> int:
    """Import issues of one JQL query, writing straight into the base."""
    base = (args.url or "").rstrip("/")
    if not base:
        print("error: --url is required (e.g. https://jira.example.local)", file=sys.stderr)
        return 2
    token = args.token or os.environ.get("JIRA_TOKEN", "") or os.environ.get("CONFLUENCE_TOKEN", "")
    password = args.password or os.environ.get("JIRA_PASSWORD", "") \
        or os.environ.get("CONFLUENCE_PASSWORD", "")
    if not token and not args.user:
        print("error: pass --token (Personal Access Token) or --user/--password,\n"
              "       or set JIRA_TOKEN / JIRA_PASSWORD", file=sys.stderr)
        return 2
    headers = _auth_headers(token, args.user, password)
    # Cancel from the very first request: the identity and project lookups can be
    # slow on a loaded server, and until the handler is installed a SIGTERM kills
    # the process instead of letting it stop cleanly.
    if args.save_zip:
        print("note: --save-zip is a Confluence option; a Jira run writes no export "
              "archive", file=sys.stderr)
    install_cancel_handler(getattr(args, "cancel_file", "") or None)
    phase("listing")
    if cancelled():
        clear_cancel_file()
        print("cancelled before contacting the server", file=sys.stderr)
        _empty_report()
        return 3

    try:
        identity = jira_identity(base, headers, args.insecure)
        projects = jira_projects(base, headers, args.insecure)
    except ConfluenceError as exc:
        print(f"error: {_jira_error_help(exc)}", file=sys.stderr)
        return 2
    if cancelled():
        clear_cancel_file()
        print("cancelled before the query was built", file=sys.stderr)
        _empty_report()
        return 3

    if args.spaces:
        wanted = {s.strip().lower() for s in args.spaces.split(",") if s.strip()}
        projects = [p for p in projects
                    if p["key"].lower() in wanted or p["name"].lower() in wanted]
        if not projects:
            print("error: none of the requested projects are visible to this account",
                  file=sys.stderr)
            return 2

    if args.list_spaces:
        for row in projects:
            print(f"{row['key']}\t{row['name']}")
        return 0

    keys = [p["key"] for p in projects] if args.spaces else []
    jql = jira_jql(",".join(keys) if keys else "", args.since, args.jql)
    print(f"jira: {base} as {identity.get('displayName') or identity.get('name') or 'unknown'}",
          file=sys.stderr)
    print(f"jql:  {jql}", file=sys.stderr)

    kb = Path(args.kb).expanduser()
    L = kb_layout(kb)
    total = jira_total(base, headers, jql, args.insecure)
    if total > 5000 and not args.spaces and not args.jql:
        print(f"note: this query matches {total} issues; naming projects or a JQL imports "
              f"less and faster", file=sys.stderr)
    if cancelled():
        clear_cancel_file()
        print("cancelled before the listing started", file=sys.stderr)
        _empty_report()
        return 3

    # The listing is one pass over the query; the articles are written from a spool
    # on disk so a 30 000-issue source does not have to fit in memory, and so an
    # interrupted run leaves articles instead of nothing. The spool holds the raw
    # issue JSON only until the run finishes.
    progress = Progress(bool(getattr(args, "progress", False)))
    progress.start(total, keys[0] if keys else "")
    spool = L["raw"] / (f"jira-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
                        f"-{os.getpid()}.jsonl")
    spool.parent.mkdir(parents=True, exist_ok=True)
    # A run killed with the second Stop cannot clean up after itself; its listing is
    # useless to this one and can be hundreds of megabytes. Only old files: a second
    # import of the same source may be running right now.
    for stale in spool.parent.glob("jira-*.jsonl"):
        try:
            if time.time() - stale.stat().st_mtime > 6 * 3600:
                stale.unlink()
        except OSError:
            pass
    id_map: dict[str, str] = {}
    count = 0
    try:
        with spool.open("w", encoding="utf-8") as fh:
            for issue in jira_issues(base, headers, jql, args.insecure):
                key = str(issue.get("key") or "")
                fields = issue.get("fields") or {}
                project = fields.get("project") or {}
                space = str(project.get("name") or project.get("key") or "Jira")
                summary = re.sub(r"\s+", " ", str(fields.get("summary") or "")).strip()
                title = f"{key}: {summary}" if summary else key
                id_map[key] = page_rel(space, title, key)
                fh.write(json.dumps(issue, ensure_ascii=False) + "\n")
                count += 1
                progress.tick(str(project.get("key") or ""))
                if cancelled():
                    break
    except ConfluenceError as exc:
        _drop_spool(spool)
        print(f"error: {_jira_error_help(exc)}", file=sys.stderr)
        return 2
    except OSError as exc:
        _drop_spool(spool)
        print(f"error: cannot write the issue spool {spool}: {exc}", file=sys.stderr)
        return 2
    progress.finish()

    if cancelled():
        _drop_spool(spool)
        clear_cancel_file()
        print(f"cancelled after listing {count} issues: nothing was written", file=sys.stderr)
        _empty_report()
        return 3

    if not count:
        _drop_spool(spool)
        if args.since:
            print(f"nothing changed since {args.since}", file=sys.stderr)
            _empty_report()
            return 0
        # An empty result would tombstone a whole base; refuse instead.
        print("error: the JQL query matched no issues", file=sys.stderr)
        return 3

    print(f"listed {count} issues; writing articles", file=sys.stderr)
    progress.start(count, keys[0] if keys else "")

    def spooled_pages():
        with spool.open("r", encoding="utf-8") as fh:
            for line in fh:
                if cancelled():
                    raise PartialStream()
                if not line.strip():
                    continue
                issue = json.loads(line)
                page = jira_page(issue, base, headers, kb, args.insecure, id_map,
                                 attachments=not (args.no_attachments or args.dry_run))
                project_key = str(((issue.get("fields") or {}).get("project") or {}).get("key") or "")
                progress.tick(project_key)
                yield page

    try:
        stats = write_pages(
            kb, L, spooled_pages(), partial=bool(args.since),
            today=dt.date.today().isoformat(), dry_run=args.dry_run,
            url_of=lambda p: p["url"] or f"jira:issue={p['id']}",
            gone_note="Source issue no longer matches the query.",
        )
    except Exception as exc:  # noqa: BLE001 - the run must report, not vanish
        # One unreadable issue must not throw away a corpus: the writer has
        # already flushed the manifest and printed its report, so say what
        # happened and let the run end as a failure with the work kept.
        progress.finish()
        traceback.print_exc()
        print(f"error: the import stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"       {count} issues were listed; articles already written are kept",
              file=sys.stderr)
        return 3
    finally:
        _drop_spool(spool)
    progress.finish()
    if cancelled():
        clear_cancel_file()
        print(f"cancelled: kept what was written ({stats.get('added', 0)} added, "
              f"{stats.get('changed', 0)} changed)", file=sys.stderr)
        return 3
    return 0


def _drop_spool(spool: Path) -> None:
    """Remove the listing spool: it is an intermediate file, not a cache.

    The directory goes too when it is empty, so a Jira base does not keep a
    `raw/` folder that only ever held this run's listing.
    """
    try:
        spool.unlink()
    except OSError:
        pass
    try:
        spool.parent.rmdir()
    except OSError:
        pass


# --------------------------------------------------------------------------
# Rocket.Chat (REST API v1): threads as articles, everything else by day
# --------------------------------------------------------------------------

class RocketChatError(RuntimeError):
    """A Rocket.Chat failure with a stable code the settings page can localize."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def rc_headers(user_id: str, token: str) -> dict:
    """Rocket.Chat personal access token: the token and the user it belongs to.

    The pair travels in headers; a token alone is enough for the REST API but
    the server needs both to know whose permissions the request carries.
    """
    return {
        "Accept": "application/json",
        "User-Agent": f"dsh-knowledge-base/{VERSION}",
        "X-Auth-Token": token,
        "X-User-Id": user_id,
    }


class RocketChatLimiter:
    """Pacing for one Rocket.Chat run.

    Rocket.Chat limits the REST API per endpoint: a burst of history pages earns a
    `429` that names how many seconds to wait. The run waits exactly that long and
    then keeps a spacing of the wait divided by eight, which matches the usual
    "ten requests per window" shape, so a long channel does not trip the same
    limit on every page.
    """

    BASE_DELAY = 0.2
    MAX_DELAY = 15.0
    MAX_WAITS = 5              # consecutive rate-limit waits for one request
    MAX_WAIT_SECONDS = 300.0

    def __init__(self) -> None:
        self.delay = self.BASE_DELAY
        self.next_at = 0.0
        self.waits = 0
        self.waited = 0.0

    def reset(self) -> None:
        self.delay = self.BASE_DELAY
        self.next_at = 0.0
        self.waits = 0
        self.waited = 0.0

    def before(self) -> None:
        now = time.monotonic()
        if self.next_at > now:
            time.sleep(self.next_at - now)
        self.next_at = time.monotonic() + self.delay

    def penalize(self, seconds: float) -> None:
        wait = max(1.0, min(float(seconds), self.MAX_WAIT_SECONDS))
        self.waits += 1
        self.waited += wait
        self.delay = max(self.delay, min(wait / 8.0, self.MAX_DELAY))
        # `before()` sleeps this off: one place decides when a request may go out.
        self.next_at = max(self.next_at, time.monotonic() + wait)


RC_LIMITER = RocketChatLimiter()

RC_WAIT_HINT = re.compile(r"wait\s+(\d+(?:\.\d+)?)\s+second", re.I)
RC_RETRY_AFTER = re.compile(r"Retry-After:\s*(\d+)", re.I)


def rc_wait_seconds(detail: str, default: float = 5.0) -> float:
    """How long a 429 asks this run to wait, read from its body or its header."""
    for pattern in (RC_WAIT_HINT, RC_RETRY_AFTER):
        match = pattern.search(detail or "")
        if match:
            try:
                return max(1.0, min(float(match.group(1)), RocketChatLimiter.MAX_WAIT_SECONDS))
            except ValueError:
                pass
    return default


def rc_get(base: str, path: str, headers: dict, params: dict | None,
           insecure: bool) -> dict:
    """One JSON request: waits out a rate limit, then localizes a refusal."""
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    waits = 0
    while True:
        RC_LIMITER.before()
        try:
            raw = _http(url, headers, insecure, retries=2, retry_429=False)
        except ConfluenceError as exc:
            text = str(exc)
            if "HTTP 429" in text:
                if waits < RocketChatLimiter.MAX_WAITS:
                    waits += 1
                    wait = rc_wait_seconds(text)
                    print(f"rate limited: waiting {wait:.0f} s before retrying",
                          file=sys.stderr, flush=True)
                    RC_LIMITER.penalize(wait)
                    continue
                raise RocketChatError(
                    "rc-http",
                    "Rocket.Chat keeps rate-limiting this account; wait a minute and "
                    f"run the import again, or import fewer channels at a time ({text})") from None
            # ConfluenceError carries the status in its message; the engine's own
            # `error:` code is what the settings page localizes.
            if re.search(r"\b(401|403)\b", text):
                raise RocketChatError(
                    "rc-auth",
                    "Rocket.Chat refused the credentials: check the user id and that the "
                    f"personal access token is still valid ({text})") from None
            raise RocketChatError("rc-http", text) from None
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise RocketChatError("rc-http", f"expected JSON from {url}, got {raw[:120]!r}") from None
        if isinstance(data, dict) and data.get("success") is False:
            detail = str(data.get("message") or data.get("error") or "")[:300]
            code = "rc-auth" if "unauthor" in detail.lower() else "rc-http"
            raise RocketChatError(code, detail or f"Rocket.Chat answered {url} without success")
        return data if isinstance(data, dict) else {}


def rc_identity(base: str, headers: dict, insecure: bool) -> dict:
    data = rc_get(base, "/api/v1/me", headers, None, insecure)
    return {"username": str(data.get("username") or ""),
            "name": str(data.get("name") or "")}


def rc_channels(base: str, headers: dict, insecure: bool) -> list[dict]:
    """Public channels and the private groups this account is a member of.

    A user may read any public channel the server exposes, while a private group
    appears only for its members — that is exactly the set an import can read.
    """
    found: dict[str, dict] = {}
    for endpoint, kind in (("channels.list", "channel"), ("groups.list", "private")):
        offset = 0
        while True:
            data = rc_get(base, f"/api/v1/{endpoint}", headers,
                          {"count": 100, "offset": offset}, insecure)
            rows = data.get(endpoint.split(".")[0]) or []
            fresh = 0
            for row in rows:
                rid = str(row.get("_id") or "")
                if not rid or rid in found:
                    continue
                name = str(row.get("name") or rid)
                found[rid] = {
                    "key": rid,
                    "name": "#" + name,
                    "type": kind,
                    "messages": int(row.get("msgs") or 0),
                    "updated": str(row.get("_updatedAt") or row.get("ts") or "")[:10],
                }
                fresh += 1
            # A server may cap `count` below what was asked for, so a short page
            # is not the end of the listing: only an empty one is.
            if not rows or not fresh or offset > 100000:
                break
            offset += len(rows)
    return list(found.values())


def rc_history(base: str, headers: dict, channel: dict, oldest: str,
               insecure: bool):
    """Messages of one channel, newest first, following Rocket.Chat paging.

    A public channel and a private group have separate endpoints; the channel
    record says which one this is. `--since` becomes the `oldest` bound, so an
    incremental pass does not read years of history to find one new day.
    """
    endpoint = "groups.history" if channel.get("type") == "private" else "channels.history"
    offset = 0
    seen: set[str] = set()
    while True:
        params = {"roomId": channel["key"], "count": 100, "offset": offset,
                  "showThreadMessages": "true"}
        if oldest:
            params["oldest"] = oldest
        data = rc_get(base, f"/api/v1/{endpoint}", headers, params, insecure)
        batch = data.get("messages") or []
        fresh = []
        for row in batch:
            mid = str(row.get("_id") or "")
            if mid and mid in seen:
                continue
            if mid:
                seen.add(mid)
            fresh.append(row)
        for row in fresh:
            yield row
        if not batch or not fresh or offset > 200000:
            return
        offset += len(batch)


def rc_thread_messages(base: str, headers: dict, root_id: str,
                       insecure: bool) -> list[dict]:
    """Every reply of one thread, oldest first.

    History is supposed to carry thread replies, but a reply posted with
    "also send to channel" off may be hidden from it; the thread endpoint is the
    only complete view, so it is used whenever the reply count says something is
    missing.
    """
    offset = 0
    seen: set[str] = set()
    out: list[dict] = []
    while True:
        data = rc_get(base, "/api/v1/chat.getThreadMessages", headers,
                      {"tmid": root_id, "count": 100, "offset": offset}, insecure)
        batch = data.get("messages") or []
        fresh = 0
        for row in batch:
            mid = str(row.get("_id") or "")
            if mid and mid in seen:
                continue
            if mid:
                seen.add(mid)
            out.append(row)
            fresh += 1
        if not batch or not fresh or offset > 200000:
            break
        offset += len(batch)
    return out


def rc_message(base: str, headers: dict, msg_id: str, insecure: bool) -> dict | None:
    """One message by id, or None when the server no longer holds it."""
    try:
        data = rc_get(base, "/api/v1/chat.getMessage", headers, {"msgId": msg_id}, insecure)
    except RocketChatError:
        return None
    message = data.get("message")
    return message if isinstance(message, dict) else None


def rc_day(message: dict) -> str:
    return str(message.get("ts") or "")[:10]


def rc_keep(message: dict) -> bool:
    """Normal chat, not the join/leave/archive noise a room also stores.

    Only messages without a system type become text: `uj`/`ul`/`au`/`ru` and the
    room-event types carry no content, and a pinned-message notice repeats the
    message it points at.
    """
    return not str(message.get("t") or "").strip()


def rc_author(message: dict) -> tuple[str, str]:
    user = message.get("u") or {}
    name = str(user.get("name") or user.get("username") or "unknown").strip()
    username = str(user.get("username") or "").strip()
    return name, username


def rc_file_url(base: str, item: dict) -> str:
    raw = str(item.get("url") or "")
    if not raw and item.get("_id") and item.get("name"):
        raw = f"/file-upload/{item['_id']}/{item['name']}"
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return _quote_url(raw)
    return _quote_url(base + ("" if raw.startswith("/") else "/") + raw)


def rc_message_md(base: str, message: dict) -> str:
    """One message as a markdown block: time, author, text and its files.

    Uploaded files stay where the server keeps them and are linked, not copied:
    a chat export is a conversation, and a 40 MB video in it would double the
    base for a link that still works.
    """
    when = str(message.get("ts") or "")[:16].replace("T", " ")
    name, username = rc_author(message)
    who = name if not username or username.casefold() == name.casefold() else f"{name} (@{username})"
    parts = [f"### {when} · {who}"]
    text = str(message.get("msg") or "").strip()
    if text:
        parts.append(text)
    for item in message.get("attachments") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        link = str(item.get("title_link") or "").strip()
        body = str(item.get("text") or "").strip()
        if title and link:
            parts.append(f"- [{title}]({link})")
        elif title:
            parts.append(f"- {title}")
        elif link:
            parts.append(f"- {link}")
        if body:
            parts.append("> " + body.replace("\n", "\n> "))
    files = [message["file"]] if isinstance(message.get("file"), dict) else []
    files.extend(item for item in (message.get("files") or []) if isinstance(item, dict))
    for item in files:
        name = str(item.get("name") or item.get("title") or "file")
        url = rc_file_url(base, item)
        parts.append(f"- [{name}]({url})" if url else f"- {name}")
    return "\n\n".join(parts) if len(parts) > 1 else ""


def rc_message_url(base: str, channel: dict, msg_id: str = "") -> str:
    # Rocket.Chat keeps a private group at /group/<name> and a public channel at
    # /channel/<name>; a link to the wrong one opens nothing.
    kind = "group" if channel.get("type") == "private" else "channel"
    name = urllib.parse.quote(str(channel.get("name") or "").lstrip("#"), safe="")
    url = f"{base}/{kind}/{name}"
    if msg_id:
        url += "?msg=" + urllib.parse.quote(str(msg_id), safe="")
    return url


def rc_thread_title(root: dict, channel: dict) -> str:
    """The first line of the opening message, stripped of markup.

    A thread is found by its question, not by its id: the title is what the
    search result and the index row show.
    """
    text = str(root.get("msg") or "").strip()
    text = re.sub(r"^[#>*_`~\s]+", "", text)
    text = re.sub(r"[*_`#>[\]()|]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        text = f"{str(channel.get('name') or 'channel').lstrip('#')} thread {rc_day(root)}"
    return text[:90].rstrip() or f"thread {rc_day(root)}"


def rc_thread_page(base: str, channel: dict, root: dict, replies: list[dict]) -> dict | None:
    replies = sorted(replies, key=lambda row: str(row.get("ts") or ""))
    blocks = [chunk for chunk in (rc_message_md(base, msg) for msg in [root, *replies]) if chunk]
    if not blocks:
        return None
    last = replies[-1] if replies else root
    title = rc_thread_title(root, channel)
    pid = str(root.get("_id") or "")
    first = str(root.get("ts") or "")[:16].replace("T", " ")
    final = str(last.get("ts") or "")[:16].replace("T", " ")
    span = f"{first} → {final}" if final and final != first else first
    count = len(blocks)
    noun = "message" if count == 1 else "messages"
    header = "\n".join([
        f"> **{channel['name']}** · thread · {span} · {count} {noun}",
        f"> [Open in Rocket.Chat]({rc_message_url(base, channel, pid)})",
    ])
    return {
        "id": pid,
        "space": channel["name"],
        "title": title,
        "label": channel["name"],
        "rel": page_rel(channel["name"], title, pid),
        "url": rc_message_url(base, channel, pid),
        "source_updated": rc_day(last),
        "body": "\n\n".join([header, *blocks]),
    }


def rc_digest_page(base: str, channel: dict, day: str, messages: list[dict],
                   threads: list[dict]) -> dict | None:
    """One channel-day as an article: the messages that started no thread.

    Threads live in their own articles; here they are links, so a day is a
    readable timeline instead of a copy of every discussion it contains.
    """
    messages = sorted(messages, key=lambda row: str(row.get("ts") or ""))
    blocks = [chunk for chunk in (rc_message_md(base, msg) for msg in messages) if chunk]
    if not blocks:
        return None
    name = str(channel.get("name") or "").lstrip("#")
    title = f"{name} {day}"
    pid = f"{channel['key']}-{day}"
    rel = page_rel(channel["name"], title, pid)
    url = rc_message_url(base, channel, str(messages[-1].get("_id") or ""))
    count = len(blocks)
    noun = "message" if count == 1 else "messages"
    header = "\n".join([
        f"> **{channel['name']}** · {day} · {count} {noun}",
        f"> [Open in Rocket.Chat]({url})",
    ])
    parts = [header, *blocks]
    if threads:
        rows = [f"- [{thread['title']}]({_relative_link(thread['rel'], rel)})" for thread in threads]
        parts.append("## Threads\n\n" + "\n".join(rows))
    return {
        "id": pid,
        "space": channel["name"],
        "title": title,
        "label": channel["name"],
        "rel": rel,
        "url": url,
        "source_updated": day,
        "body": "\n\n".join(parts),
    }


def _rc_rate_report() -> None:
    """One line about the waits a run paid to the server's rate limiter."""
    if RC_LIMITER.waits:
        print(f"rate limited: waited {RC_LIMITER.waited:.0f} s in total "
              f"({RC_LIMITER.waits} time(s))", file=sys.stderr)


def cmd_fetch_rocketchat(args) -> int:
    """Import Rocket.Chat channels: one article per thread and per channel-day."""
    base = (args.url or "").rstrip("/")
    if not base:
        print("error: --url is required (e.g. https://chat.example.local)", file=sys.stderr)
        return 2
    token = args.token or os.environ.get("ROCKETCHAT_TOKEN", "")
    user_id = args.user or os.environ.get("ROCKETCHAT_USER_ID", "")
    if not token or not user_id:
        print("error: pass --user (the Rocket.Chat user id) and --token (a personal access\n"
              "       token), or set ROCKETCHAT_USER_ID / ROCKETCHAT_TOKEN", file=sys.stderr)
        return 2
    headers = rc_headers(user_id, token)
    RC_LIMITER.reset()
    install_cancel_handler(getattr(args, "cancel_file", "") or None)
    phase("listing")
    if cancelled():
        clear_cancel_file()
        print("cancelled before contacting the server", file=sys.stderr)
        _empty_report()
        return 3

    try:
        identity = rc_identity(base, headers, args.insecure)
        channels = rc_channels(base, headers, args.insecure)
    except RocketChatError as exc:
        print(f"error: {exc.code}: {exc.detail}", file=sys.stderr)
        _rc_rate_report()
        return 2
    if not channels:
        print("error: rc-empty: this account sees no channels on the server",
              file=sys.stderr)
        return 2

    if args.spaces:
        # A selection may name a channel by id (what the page saves) or by its
        # name: ids are case-sensitive, names are not, and either may carry '#'.
        asked = [item.strip() for item in args.spaces.split(",") if item.strip()]

        def matches(channel: dict, item: str) -> bool:
            return (channel["key"] == item
                    or channel["name"].casefold() == item.casefold()
                    or channel["name"].lstrip("#").casefold() == item.lstrip("#").casefold())

        channels = [channel for channel in channels
                    if any(matches(channel, item) for item in asked)]
        unknown = [item for item in asked
                   if not any(matches(channel, item) for channel in channels)]
        if unknown:
            # A channel the account left or a stale saved id is not an error on
            # its own, but the reader must know why fewer channels arrived.
            print("warning: not visible to this account: " + ", ".join(unknown),
                  file=sys.stderr)
        if not channels:
            print("error: rc-empty: none of the requested channels are visible to this "
                  "account", file=sys.stderr)
            return 2

    if args.list_spaces:
        for channel in channels:
            print(f"{channel['key']}\t{channel['name']}")
        return 0

    kb = Path(args.kb).expanduser()
    L = kb_layout(kb)
    print(f"rocketchat: {base} as {identity.get('username') or 'unknown'}", file=sys.stderr)
    print(f"channels: {len(channels)}", file=sys.stderr)
    since = str(getattr(args, "since", "") or "").strip()
    oldest = f"{since}T00:00:00.000Z" if since else ""
    if since:
        print(f"since: {since}", file=sys.stderr)

    progress = Progress(bool(getattr(args, "progress", False)))
    progress.start(sum(max(int(channel.get("messages") or 0), 0) for channel in channels),
                   channels[0]["name"])

    def pages():
        for channel in channels:
            if cancelled():
                raise PartialStream()
            day_messages: dict[str, list[dict]] = {}
            replies: dict[str, list[dict]] = {}
            roots: dict[str, dict] = {}
            missing: set[str] = set()
            for message in rc_history(base, headers, channel, oldest, args.insecure):
                if cancelled():
                    raise PartialStream()
                progress.tick(channel["name"])
                if not rc_keep(message):
                    continue
                mid = str(message.get("_id") or "")
                tmid = str(message.get("tmid") or "")
                if tmid and tmid != mid:
                    # A reply; its thread is built once the root is known.
                    replies.setdefault(tmid, []).append(message)
                    missing.add(tmid)
                elif int(message.get("tcount") or 0) > 0 or message.get("replies"):
                    roots[mid] = message
                else:
                    day_messages.setdefault(rc_day(message), []).append(message)
            # A thread whose root fell outside the incremental window still needs
            # its opening message, or the article would start mid-talk.
            for root_id in sorted(missing - set(roots)):
                root = rc_message(base, headers, root_id, args.insecure)
                if root:
                    roots[root_id] = root

            thread_pages: list[dict] = []
            by_day: dict[str, list[dict]] = {}
            for root_id, root in roots.items():
                found = replies.get(root_id, [])
                expected = int(root.get("tcount") or 0)
                if expected > len(found):
                    # Thread replies the channel history did not return: the
                    # thread endpoint is the complete view.
                    try:
                        fetched = rc_thread_messages(base, headers, root_id, args.insecure)
                    except RocketChatError:
                        fetched = []
                    known = {str(row.get("_id") or "") for row in found}
                    extra = [row for row in fetched
                             if str(row.get("_id") or "") not in known
                             and str(row.get("_id") or "") != root_id]
                    if extra:
                        found = sorted([*found, *extra],
                                       key=lambda row: str(row.get("ts") or ""))
                        replies[root_id] = found
                page = rc_thread_page(base, channel, root, found)
                if page:
                    thread_pages.append(page)
                    by_day.setdefault(rc_day(root), []).append(page)

            for day in sorted(day_messages):
                page = rc_digest_page(base, channel, day, day_messages[day],
                                      by_day.get(day, []))
                if page:
                    yield page
            for page in thread_pages:
                yield page

    # The first page is fetched before the writer starts: an empty full run must
    # be refused while the base is untouched, not after the writer has seen no
    # page and tombstoned the whole base. A channel is small enough for this
    # first step to be one history page.
    stream = pages()
    try:
        first = next(stream)
    except StopIteration:
        progress.finish()
        if since:
            print(f"nothing changed since {since}", file=sys.stderr)
            _empty_report()
            return 0
        print("error: rc-empty: no messages found in the selected channels",
              file=sys.stderr)
        return 3
    except RocketChatError as exc:
        progress.finish()
        print(f"error: {exc.code}: {exc.detail}", file=sys.stderr)
        _rc_rate_report()
        return 2

    def all_pages():
        yield first
        yield from stream

    try:
        stats = write_pages(
            kb, L, all_pages(), partial=bool(since),
            today=dt.date.today().isoformat(), dry_run=args.dry_run,
            url_of=lambda p: p["url"] or f"rocketchat:{p['id']}",
            gone_note="Source thread or channel day no longer present in Rocket.Chat.",
        )
    except RocketChatError as exc:
        progress.finish()
        print(f"error: {exc.code}: {exc.detail}", file=sys.stderr)
        print("       articles already written are kept", file=sys.stderr)
        _rc_rate_report()
        return 2
    except Exception as exc:  # noqa: BLE001 - the run must report, not vanish
        progress.finish()
        traceback.print_exc()
        print(f"error: the import stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
        print("       articles already written are kept", file=sys.stderr)
        _rc_rate_report()
        return 3
    progress.finish()
    if RC_LIMITER.waits:
        _rc_rate_report()
    if cancelled():
        clear_cancel_file()
        print(f"cancelled: kept what was written ({stats.get('added', 0)} added, "
              f"{stats.get('changed', 0)} changed)", file=sys.stderr)
        return 3
    return 0


def cmd_fetch(args) -> int:
    kind = getattr(args, "kind", "confluence")
    if kind == "jira":
        return cmd_fetch_jira(args)
    if kind == "obsidian":
        return cmd_fetch_obsidian(args)
    if kind == "rocketchat":
        return cmd_fetch_rocketchat(args)
    return cmd_fetch_confluence(args)


def cmd_fetch_confluence(args) -> int:
    base = (args.url or "").rstrip("/")
    if not base:
        print("error: --url is required (e.g. https://confluence.example.local)", file=sys.stderr)
        return 2
    token = args.token or os.environ.get("CONFLUENCE_TOKEN", "")
    password = args.password or os.environ.get("CONFLUENCE_PASSWORD", "")
    if not token and not args.user:
        print("error: pass --token (Personal Access Token) or --user/--password,\n"
              "       or set CONFLUENCE_TOKEN / CONFLUENCE_PASSWORD", file=sys.stderr)
        return 2
    headers = _auth_headers(token, args.user, password)

    try:
        types = ["global", "personal"] if args.space_type == "all" else [args.space_type]
        spaces = api_spaces(base, headers, types, args.insecure)
    except ConfluenceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not spaces:
        print("error: the token sees no spaces", file=sys.stderr)
        return 2

    if args.spaces:
        wanted = {s.strip().lower() for s in args.spaces.split(",") if s.strip()}
        spaces = [s for s in spaces if s["key"].lower() in wanted or s["name"].lower() in wanted]
        if not spaces:
            print("error: none of the requested spaces are visible to this token", file=sys.stderr)
            return 2

    if args.list_spaces:
        for sp in spaces:
            print(f"{sp['key']}\t{sp['name']}")
        return 0

    print(f"spaces to import: {len(spaces)}", file=sys.stderr)
    for sp in spaces:
        print(f"  {sp['key']:<12} {sp['name']}", file=sys.stderr)

    progress = Progress(bool(getattr(args, "progress", False)))
    totals = {sp["key"]: api_total(base, headers, sp["key"], args.since, args.insecure)
              for sp in spaces}
    progress.start(sum(totals.values()), spaces[0]["key"] if spaces else "")

    tmp_path = None
    if args.save_zip:
        out_zip = Path(args.save_zip)
        out_zip.parent.mkdir(parents=True, exist_ok=True)
    else:
        fd, name = tempfile.mkstemp(suffix=".zip", prefix="confluence-fetch-")
        os.close(fd)
        tmp_path = Path(name)
        out_zip = tmp_path

    try:
        stats = build_export_from_api(args, base, headers, spaces, out_zip, progress)
        progress.finish()
        print(f"fetched: {stats['pages']} pages, {stats['attachments']} attachments "
              f"({stats['bytes'] / 1e6:.1f} MB), {stats['empty']} empty pages skipped",
              file=sys.stderr)
        if not stats["pages"] and args.since:
            # An incremental window with nothing in it is a success, not an
            # archive without pages: no write, no tombstone, zeros in the report.
            print(f"nothing changed since {args.since}", file=sys.stderr)
            _empty_report()
            return 0
        ns = argparse.Namespace(zip=str(out_zip), base_url=base, kb=args.kb, dry_run=args.dry_run,
                                progress=False, spaces="", since=args.since)
        return cmd_import(ns)
    except ConfluenceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------
# inspect (archive validation without importing)
# --------------------------------------------------------------------------

SPACE_META_RE = re.compile(
    r'<meta[^>]+name=["\']ajs-space-name["\'][^>]*content=["\']([^"\']*)', re.I)


def cmd_inspect(args) -> int:
    if getattr(args, "vault", ""):
        return _inspect_vault(args)
    if getattr(args, "git", ""):
        return _inspect_git(args)
    if not getattr(args, "zip", ""):
        payload = {"ok": False, "code": "file-missing",
                   "message": "pass --zip, --vault or --git"}
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            print("error: pass --zip, --vault or --git", file=sys.stderr)
        return 2
    return _inspect_zip(args)


def _inspect_vault(args) -> int:
    """Report what a local Obsidian folder holds, without touching a base."""
    root = Path(args.vault).expanduser()
    payload: dict = {"ok": False, "source": "obsidian", "mode": "folder", "path": str(root)}

    def fail(code: str, message: str) -> int:
        payload.update({"ok": False, "code": code, "message": message})
        if args.json:
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2

    if not root.exists():
        return fail("vault-missing", f"no such folder: {root}")
    if not root.is_dir():
        return fail("vault-not-dir", f"not a folder: {root}")
    try:
        notes, files = scan_vault(root)
    except OSError as exc:
        return fail("vault-unreadable", f"cannot read {root}: {exc}")
    if not notes:
        return fail("vault-no-notes", f"no markdown notes found in {root}")

    spaces: dict[str, int] = {}
    total_bytes = 0
    for path, rel in notes:
        rel_noext = rel[:-3]
        space = vault_space(rel_noext, root.name or "vault")
        spaces[space] = spaces.get(space, 0) + 1
        try:
            total_bytes += path.stat().st_size
        except OSError:
            pass
    payload.update({
        "ok": True,
        "code": "",
        "notes": len(notes),
        "files": len(files),
        "bytes": total_bytes,
        "spaces": [{"key": name, "name": name, "pages": count}
                   for name, count in sorted(spaces.items(), key=lambda row: row[0].lower())],
    })
    if args.json:
        print(json.dumps(payload, ensure_ascii=False), flush=True)
    else:
        print(f"folder: {root}")
        print(f"notes:  {payload['notes']}")
        for row in payload["spaces"]:
            print(f"  {row['key']:<20} {row['pages']} notes")
    return 0


def _inspect_git(args) -> int:
    """Check a git remote and list its branches and tags, writing nothing.

    A full shallow clone for a page count would make "check" as slow as an
    import; `ls-remote` proves the address, the credentials and the ref, and the
    import itself reports the notes.
    """
    url = str(args.git or "").strip()
    token = (getattr(args, "token", "") or os.environ.get("OBSIDIAN_GIT_TOKEN", ""))
    user = getattr(args, "user", "") or os.environ.get("OBSIDIAN_GIT_USER", "")
    password = getattr(args, "password", "") or os.environ.get("OBSIDIAN_GIT_PASSWORD", "")
    payload: dict = {"ok": False, "source": "obsidian", "mode": "git", "url": url}

    def fail(code: str, message: str) -> int:
        payload.update({"ok": False, "code": code, "message": message})
        if args.json:
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2

    if not url:
        return fail("git-url", "no repository address")
    url_error = git_url_error(url)
    if url_error:
        return fail(url_error, "not a repository address")
    wanted = str(getattr(args, "ref", "") or "").strip()
    ref_error = git_ref_error(wanted)
    if ref_error:
        return fail(ref_error, "a branch or tag cannot start with '-'")
    try:
        git_executable()
        proc = run_git(["ls-remote", "--heads", "--tags", url], token=token,
                       user=user, password=password, timeout=120)
    except GitError as exc:
        return fail(exc.code, exc.detail or str(exc))
    if proc.returncode != 0:
        error = _git_error("git-failed", proc)
        return fail(error.code, error.detail or str(error))

    refs: list[dict] = []
    for line in (proc.stdout or "").splitlines():
        sha, _, name = line.partition("\t")
        if not name or name == "HEAD":
            continue
        if name.startswith("refs/heads/"):
            refs.append({"name": name[len("refs/heads/"):], "type": "branch", "sha": sha})
        elif name.startswith("refs/tags/") and not name.endswith("^{}"):
            refs.append({"name": name[len("refs/tags/"):], "type": "tag", "sha": sha})
    refs.sort(key=lambda row: (row["type"] != "branch", row["name"].lower()))
    branches = [row["name"] for row in refs if row["type"] == "branch"]
    if wanted and wanted not in {row["name"] for row in refs}:
        # The clone path uses `git clone --branch`, which takes a branch or tag,
        # not an arbitrary commit. Rejecting a SHA here keeps "Check" honest.
        return fail("git-ref-missing", f"the repository has no branch or tag named {wanted}")
    default = "main" if "main" in branches else ("master" if "master" in branches
                                                 else (branches[0] if branches else ""))
    payload.update({
        "ok": True, "code": "", "refs": refs, "branches": branches,
        "tags": [row["name"] for row in refs if row["type"] == "tag"],
        "defaultRef": wanted or default,
    })
    if args.json:
        print(json.dumps(payload, ensure_ascii=False), flush=True)
    else:
        print(f"repository: {git_web_base(url)}")
        for row in refs:
            print(f"  {row['type']:<7} {row['name']}")
    return 0


def _inspect_zip(args) -> int:
    """Report what an export archive holds without touching a knowledge base.

    Backs the settings page's "check file" action: the same checks the importer
    makes (exists, non-empty, a real zip, page HTML inside), plus per-space page
    counts so the space picker can offer the archive's own spaces. `--json` is
    the machine-readable form; failures carry a stable `code` the UI localizes.
    """
    path = Path(args.zip).expanduser()
    payload: dict = {"ok": False, "path": str(path)}

    def fail(code: str, message: str) -> int:
        payload.update({"ok": False, "code": code, "message": message})
        if args.json:
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            print(f"error: {message}", file=sys.stderr)
        return 2

    if not path.exists() or not path.is_file():
        return fail("file-missing", f"no such file: {path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        return fail("file-unreadable", f"cannot read {path}: {exc}")
    payload["bytes"] = size
    if size == 0:
        return fail("file-empty", f"file is empty: {path}")
    if not zipfile.is_zipfile(path):
        return fail("file-not-zip", f"not a zip archive: {path}")

    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            html = [n for n in names if n.lower().endswith((".html", ".htm"))]
            pages = [n for n in html
                     if PurePosixPath(n).name.lower() not in ("index.html", "toc.html")]
            if not pages:
                return fail("file-no-pages", "archive contains no page HTML files")

            spaces: dict[str, dict] = {}
            for n in names:
                if PurePosixPath(n).name != "index.html":
                    continue
                try:
                    key, name = space_from_html(zf.read(n).decode("utf-8", "replace"))
                except Exception:
                    continue
                if key:
                    spaces.setdefault(key, {"key": key, "name": name or key, "pages": 0})

            name_to_key = {row["name"].lower(): key for key, row in spaces.items()}
            unsorted = 0
            for n in pages:
                try:
                    head = zf.read(n)[:65536].decode("utf-8", "replace")
                except Exception:
                    head = ""
                match = SPACE_META_RE.search(head)
                space = (match.group(1) if match else "").strip()
                key = name_to_key.get(space.lower())
                if key is None:
                    parts = PurePosixPath(n).parts
                    folder = parts[0] if len(parts) > 1 else ""
                    key = next((k for k in spaces if k.lower() == folder.lower()), None)
                if key is None and len(spaces) == 1:
                    key = next(iter(spaces))
                if key is None:
                    unsorted += 1
                else:
                    spaces[key]["pages"] += 1
    except (zipfile.BadZipFile, OSError) as exc:
        return fail("file-not-zip", f"cannot read the archive: {exc}")

    payload.update({
        "ok": True,
        "code": "",
        "pages": len(pages),
        "htmlFiles": len(html),
        "spaces": sorted(spaces.values(), key=lambda row: row["key"].lower()),
        "unsorted": unsorted,
    })
    if args.json:
        print(json.dumps(payload, ensure_ascii=False), flush=True)
    else:
        print(f"file:  {path}")
        print(f"bytes: {payload['bytes']}")
        print(f"pages: {payload['pages']}")
        for row in payload["spaces"]:
            print(f"  {row['key']:<12} {row['name']}  ({row['pages']} pages)")
        if unsorted:
            print(f"  unmatched  {unsorted} pages outside any space folder")
    return 0


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="kb.py", description=__doc__.splitlines()[0])
    ap.add_argument("--kb", default=None,
                    help="knowledge base directory (default: the registry's default source)")
    ap.add_argument("--version", action="version", version=f"kb.py {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("import", help="import a Confluence HTML export or an Obsidian folder")
    p.add_argument("--kind", default="confluence", choices=["confluence", "obsidian"],
                   help="what to import: a Confluence export zip, or a folder of markdown notes")
    p.add_argument("--zip", default="", help="Confluence HTML export archive")
    p.add_argument("--vault", default="", help="Obsidian: folder of markdown notes")
    p.add_argument("--base-url", default="", help="Confluence base URL for source links")
    p.add_argument("--spaces", default="",
                   help="comma-separated space keys (Confluence) or top-level folders (Obsidian)")
    p.add_argument("--progress", action="store_true",
                   help="print PROGRESS <done>/<total> <space> lines to stderr")
    p.add_argument("--cancel-file", default="",
                   help="stop when this file appears (the Host's cross-platform stop)")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("inspect", help="validate a source without importing it")
    p.add_argument("--zip", default="", help="Confluence HTML export archive")
    p.add_argument("--vault", default="", help="Obsidian: folder of markdown notes")
    p.add_argument("--git", default="", help="Obsidian: git repository address")
    p.add_argument("--ref", default="", help="git branch or tag to check")
    p.add_argument("--token", default="", help="git token (or OBSIDIAN_GIT_TOKEN)")
    p.add_argument("--user", default="", help="git HTTPS user (or OBSIDIAN_GIT_USER)")
    p.add_argument("--password", default="", help="git HTTPS password (or OBSIDIAN_GIT_PASSWORD)")
    p.add_argument("--json", action="store_true", help="machine-readable result on stdout")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("fetch", help="import from a REST API or a git repository")
    p.add_argument("--kind", default="confluence",
                   choices=["confluence", "jira", "obsidian", "rocketchat"],
                   help="which source to pull (default: confluence)")
    p.add_argument("--url", required=True,
                   help="base URL (Confluence/Jira/Rocket.Chat) or repository address (Obsidian)")
    p.add_argument("--jql", default="", help="Jira: extra JQL criteria; the ORDER BY is replaced")
    p.add_argument("--token", default="", help="Personal Access Token, Rocket.Chat auth token or git token")
    p.add_argument("--user", default="",
                   help="basic auth or git HTTPS user (or OBSIDIAN_GIT_USER); Rocket.Chat: the user id")
    p.add_argument("--password", default="",
                   help="basic auth or git HTTPS password (or CONFLUENCE_PASSWORD / "
                        "OBSIDIAN_GIT_PASSWORD)")
    p.add_argument("--spaces", default="",
                   help="Confluence: comma-separated space keys (default: all visible); "
                        "Jira: comma-separated project keys; Obsidian: top-level folders; "
                        "Rocket.Chat: channel ids or names (default: all visible)")
    p.add_argument("--space-type", default="global", choices=["global", "personal", "all"])
    p.add_argument("--since", default="", help="only pages, issues or messages changed after this date (YYYY-MM-DD)")
    p.add_argument("--no-attachments", action="store_true", help="skip attachment downloads")
    p.add_argument("--ref", default="", help="Obsidian git: branch or tag (default: repository HEAD)")
    p.add_argument("--path", default="", help="Obsidian git: subfolder of the repository to import")
    p.add_argument("--cancel-file", default="",
                   help="stop when this file appears (the Host's cross-platform stop)")
    p.add_argument("--save-zip", default="", help="keep the generated export archive here")
    p.add_argument("--list-spaces", action="store_true",
                   help="show visible spaces, projects or channels and exit")
    p.add_argument("--progress", action="store_true",
                   help="print PROGRESS <done>/<total> <space> lines to stderr")
    p.add_argument("--insecure", action="store_true", help="skip TLS verification (self-signed cert)")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("index", help="rebuild INDEX.md and the search index")
    p.set_defaults(func=lambda a: (build_index(Path(a.kb).expanduser()),
                                   print("articles indexed:", build_fts(Path(a.kb).expanduser())),
                                   0)[-1])

    p = sub.add_parser("search", help="full-text search")
    p.add_argument("query", nargs="+")
    p.add_argument("-n", type=int, default=8)
    p.add_argument("--space", default="")
    p.add_argument("--status", default="")
    p.add_argument("--fuzzy", action="store_true",
                   help="relax a query that matches too little: correct a term, else drop one")
    p.add_argument("--json", action="store_true", help="print the hits as one JSON line")
    p.add_argument("--reuse-index", action="store_true",
                   help="search the index as it is instead of rebuilding a stale one")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("get", help="print one article")
    p.add_argument("id")
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("audit", help="list articles whose facts may be stale")
    p.add_argument("--stale", action="store_true", help="kept for compatibility; audit is always staleness-oriented")
    p.add_argument("--months", type=int, default=6)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("stats", help="counts and status overview")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("pack", help="pack a knowledge base into a portable .zip archive")
    p.add_argument("--out", required=True, help="archive to write")
    p.add_argument("--meta", default="", help="JSON file with public source metadata to embed")
    p.add_argument("--progress", action="store_true",
                   help="print PACK <done>/<total> byte lines to stderr")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("unpack", help="restore a knowledge base from a portable .zip archive")
    p.add_argument("--archive", required=True, help="archive to read")
    p.add_argument("--check", action="store_true",
                   help="validate the archive and summarize it; write nothing")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_unpack)

    args = ap.parse_args(argv)
    if not args.kb:
        args.kb = str(default_kb())
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

