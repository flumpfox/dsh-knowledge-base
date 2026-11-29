#!/usr/bin/env python3
"""A frozen retrieval stand for the knowledge base search.

One number decides whether a search change is an improvement: the share of queries
whose target article lands in the first `--limit` hits. This script builds such a
query set from a real base and measures the stages of the search on it.

A case is a real article and a query made from its own words, with exactly one
word typed one character wrong - the kind of mistake a model makes when it
remembers a term approximately. Cases come from a seed, so the same base gives the
same list; `--save` freezes the list and `--cases` replays it, which is what makes
two runs comparable after the base or the stage changed.

    python engine/tests/fuzzy_bench.py --kb ~/.dsh/kb/fuzzy-jira
    python engine/tests/fuzzy_bench.py --kb ... --save engine/tests/_work/jira.json
    python engine/tests/fuzzy_bench.py --kb ... --cases engine/tests/_work/jira.json --json

The stages are candidates for the product, not the product itself: `strict` is
what the tools sent before the relaxation, `drop` removes the term the case
corrupted, `correct` replaces it with the nearest vocabulary words, `rrf` fuses
the last two, and `product` calls the shipped `search_con()` from engine/kb.py.
The stand knows which term is wrong, the product does not; `drop` and `correct`
are therefore an upper bound for a stage that has to guess, and `product` is the
number to compare against them.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import sqlite3
import statistics
import sys
import time
from pathlib import Path

# The expression and the weights must match plugin/index.js (matchExpression and
# the bm25 call) and engine/kb.py cmd_search, or the stand measures another search.
LIMIT = 6
TITLE_WEIGHT = 8.0
BODY_WEIGHT = 1.0
RRF_K = 60

LATIN = "abcdefghijklmnopqrstuvwxyz"
CYRILLIC = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
DIGITS = "0123456789"

STAGES = ("strict", "drop", "correct", "rrf", "product")

# `\w` minus the underscore: unicode61 treats an underscore as a separator, so the
# index never holds a term containing one.
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

STOP_WORDS = {
    "и", "в", "на", "с", "для", "по", "не", "из", "к", "у", "о", "а", "но", "или",
    "это", "как", "что", "при", "до", "от", "во", "со", "же", "бы", "ли", "the",
    "and", "for", "with", "from", "this", "that", "will", "not", "into", "when",
}


# --------------------------------------------------------------------------
# the index
# --------------------------------------------------------------------------

def tokens(text: str) -> list[str]:
    return [word.casefold() for word in TOKEN_RE.findall(text or "")]


def escape(term: str) -> str:
    """Quote a term for an FTS5 string: a double quote is written twice."""
    return term.replace('"', '""')


def match_all(terms) -> str:
    return " AND ".join(f'"{escape(term)}"*' for term in terms)


def match_corrected(terms, rest) -> str:
    alternatives = " OR ".join(f'"{escape(term)}"' for term in terms)
    tail = match_all(rest)
    return f"({alternatives}) AND {tail}" if tail else f"({alternatives})"


def alphabet(word: str) -> str:
    """The letters a typo of this word can plausibly be made of."""
    if any("а" <= char <= "я" or char == "ё" for char in word):
        return CYRILLIC
    if any(char in DIGITS for char in word):
        return LATIN + DIGITS
    return LATIN


def mistype(word: str, rng: random.Random):
    """One wrong character: deleted, replaced or inserted, never the first one."""
    letters = alphabet(word)
    position = rng.randrange(1, len(word))
    operation = rng.choice(("delete", "replace", "insert"))
    if operation == "delete":
        return word[:position] + word[position + 1:], operation, position
    if operation == "replace":
        return word[:position] + rng.choice(letters) + word[position + 1:], operation, position
    return word[:position] + rng.choice(letters) + word[position:], operation, position


class Index:
    """The derived index of one base, opened read-only."""

    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.path = self.root / "kb.sqlite"
        if not self.path.exists():
            raise SystemExit(f"no search index at {self.path}: import the source or run `kb.py index`")
        # A read-only connection plus an in-memory temp store: the stand must not
        # create a -shm or a temp file next to a base it is only measuring.
        self.con = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        self.con.execute("pragma temp_store=memory")
        self.freq = self._frequencies()

    def close(self):
        self.con.close()

    def _frequencies(self) -> dict[str, int]:
        """Every indexed term with its number of occurrences in titles and bodies.

        The count is occurrences, not documents: it is enough to rank candidate
        words, and it costs one pass over the vocabulary instead of a distinct
        document count per term.
        """
        self.con.execute("create virtual table temp.terms using fts5vocab(main, fts, 'instance')")
        return {term: count for term, count in
                self.con.execute("select term, count(*) from temp.terms group by term")}

    def rank(self, expression: str, limit: int = LIMIT) -> list[str]:
        rows = self.con.execute(
            "select id from fts where fts match ? order by bm25(fts, ?, ?) limit ?",
            (expression, TITLE_WEIGHT, BODY_WEIGHT, limit)).fetchall()
        return [row[0] for row in rows]

    def edits(self, word: str) -> set[str]:
        """Every word one edit away from `word`, an adjacent swap included."""
        letters = alphabet(word)
        out = {word[:index] + word[index + 1:] for index in range(len(word))}
        out |= {word[:index] + word[index + 1] + word[index] + word[index + 2:]
                for index in range(len(word) - 1)}
        for index in range(len(word) + 1):
            out |= {word[:index] + char + word[index:] for char in letters}
        for index in range(len(word)):
            out |= {word[:index] + char + word[index + 1:] for char in letters}
        return out

    def correct(self, word: str, count: int) -> list[str]:
        found = [term for term in self.edits(word) if term in self.freq]
        found.sort(key=lambda term: (-self.freq[term], len(term), term))
        return found[:count]


# --------------------------------------------------------------------------
# the cases
# --------------------------------------------------------------------------

def make_cases(index: Index, samples: int, seed: int, min_df: int, max_df: int) -> list[dict]:
    """Build the query set: real articles, three of their words, one mistyped.

    The corpus decides how many cases exist; a base of a few articles may yield
    fewer than `samples` and a base with no word shared by three articles yields
    none. That is a property of the base, not an error.
    """
    rng = random.Random(seed)
    rows = index.con.execute("select rowid, id, title from fts").fetchall()
    rng.shuffle(rows)
    cases = []
    for rowid, page_id, title in rows:
        if len(cases) >= samples:
            break
        row = index.con.execute("select body from fts where rowid = ?", (rowid,)).fetchone()
        if row is None:
            continue
        words = []
        for word in tokens(f"{title} {row[0]}"):
            if len(word) < 6 or word in STOP_WORDS or word in words:
                continue
            count = index.freq.get(word, 0)
            if min_df <= count <= max_df:
                words.append(word)
                if len(words) == 3:
                    break
        if len(words) < 3:
            continue
        typed, operation, position = mistype(words[0], rng)
        cases.append({
            "id": page_id,
            "terms": words,
            "query": [typed] + words[1:],
            "typo": {"word": words[0], "typed": typed, "operation": operation, "position": position},
        })
    return cases


def rrf(lists, limit: int = LIMIT, k: int = RRF_K) -> list[str]:
    """Reciprocal rank fusion: an item of either list can win, a hit in both does."""
    scores: dict[str, float] = {}
    for items in lists:
        for rank, item in enumerate(items, 1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda item: -scores[item])[:limit]


_ENGINE = None


def engine():
    """The engine module: the `product` stage must measure the shipped search."""
    global _ENGINE
    if _ENGINE is None:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import kb
        _ENGINE = kb
    return _ENGINE


# --------------------------------------------------------------------------
# the measurement
# --------------------------------------------------------------------------

def evaluate(index: Index, cases, limit: int = LIMIT, candidates: int = 3) -> tuple[dict, dict]:
    """Measure every stage: the ranking metrics are deterministic, timings are not."""
    results = {stage: [] for stage in STAGES}
    timings = {stage: [] for stage in STAGES}
    top1 = 0
    for case in cases:
        terms = case["query"]
        rest = terms[1:]

        started = time.perf_counter()
        strict = index.rank(match_all(terms), limit)
        timings["strict"].append(time.perf_counter() - started)

        started = time.perf_counter()
        dropped = index.rank(match_all(rest), limit)
        timings["drop"].append(time.perf_counter() - started)

        started = time.perf_counter()
        fixes = index.correct(terms[0], candidates)
        corrected = index.rank(match_corrected(fixes, rest), limit) if fixes else []
        timings["correct"].append(time.perf_counter() - started)
        top1 += bool(fixes) and fixes[0] == case["typo"]["word"]

        started = time.perf_counter()
        fused = rrf([corrected, dropped], limit)
        timings["rrf"].append(time.perf_counter() - started)

        started = time.perf_counter()
        product, _note = engine().search_con(index.con, terms, limit, "", "", True, candidates)
        timings["product"].append(time.perf_counter() - started)

        results["strict"].append(strict)
        results["drop"].append(dropped)
        results["correct"].append(corrected)
        results["rrf"].append(fused)
        results["product"].append([row[0] for row in product])

    total = len(cases)
    metrics, latencies = {}, {}
    for stage in STAGES:
        hits = 0
        reciprocal = 0.0
        empty = 0
        for case, ids in zip(cases, results[stage]):
            if not ids:
                empty += 1
            if case["id"] in ids:
                hits += 1
                reciprocal += 1.0 / (ids.index(case["id"]) + 1)
        latencies[stage] = {
            "p50_ms": 1000 * statistics.median(timings[stage]) if total else 0.0,
            "p90_ms": 1000 * sorted(timings[stage])[
                min(total - 1, int(0.9 * total))] if total else 0.0,
        }
        metrics[stage] = {
            "recall": hits / total if total else 0.0,
            "mrr": reciprocal / total if total else 0.0,
            "empty": empty / total if total else 0.0,
        }
    # How often the mistyped word itself was the first candidate: the ceiling of
    # the `correct` stage, and the reason a longer candidate list rarely helps.
    metrics["correct"]["top1"] = top1 / total if total else 0.0
    return metrics, latencies


def print_table(metrics: dict, latencies: dict, limit: int):
    head = (f"{'stage':>8}  {'recall@' + str(limit):>9}  {'MRR':>6}  "
            f"{'empty':>6}  {'p50 ms':>7}  {'p90 ms':>7}")
    print(head)
    print("-" * len(head))
    for stage in STAGES:
        row = metrics[stage]
        timing = latencies[stage]
        print(f"{stage:>8}  {100 * row['recall']:>8.1f}%  {row['mrr']:>6.3f}  "
              f"{100 * row['empty']:>5.1f}%  {timing['p50_ms']:>7.2f}  {timing['p90_ms']:>7.2f}")


def read_cases(path: Path):
    if not path.exists():
        raise SystemExit(f"no frozen case file at {path}: run the stand with --save first")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("version") != 1:
        raise SystemExit(f"{path}: unknown case file version {payload.get('version')!r}")
    return payload


def write_cases(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# selftest: a six-article corpus where the answer is known
# --------------------------------------------------------------------------

SELFTEST_ARTICLES = {
    "101": ("Patroni failover в двух ЦОД", "dba",
            "failover переключает лидера между центрами. patroni проверяет состояние "
            "кластера, pgbouncer держит пул соединений, postgresql принимает записи."),
    "102": ("Настройка patroni и etcd", "dba",
            "patroni хранит конфигурацию в etcd, pgbouncer направляет запросы на лидера. "
            "postgresql перезапускается без потери данных."),
    "103": ("Резервное копирование postgresql", "dba",
            "pg_basebackup снимает копию кластера, patroni поднимает реплику, "
            "pgbouncer переключает трафик на новый узел."),
    "104": ("Маршрутизация площадок", "infra",
            "маршрутизация между площадками, bgp сессии, patroni в каждом центре, "
            "pgbouncer за балансировщиком."),
    "105": ("Дежурство и эскалация", "ops",
            "дежурный принимает алерт, эскалация через пятнадцать минут, "
            "runbook лежит в базе знаний."),
    "106": ("Восстановление после сбоя", "ops",
            "восстановление начинается с проверки алертов, затем runbook, "
            "журнал инцидента заполняется дежурным."),
}


def selftest() -> int:
    """Prove the stand works: generation, correction, metrics, freeze and replay."""
    # The engine is imported here, not at module level: a normal run measures an
    # index that already exists and must not depend on kb.py being importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import kb as engine  # noqa: E402

    # `_work` is the test scratch directory and is ignored by git; the system temp
    # directory is not writable under the application sandbox, and a directory made
    # by `mkdtemp` there or here refuses child directories on Windows.
    work = Path(__file__).resolve().parent / "_work"
    work.mkdir(parents=True, exist_ok=True)
    tmp = work / "bench-selftest"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        root = tmp / "kb"
        for page_id, (title, space, body) in SELFTEST_ARTICLES.items():
            folder = root / space
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"note--{page_id}.md").write_text(
                "---\n"
                f"id: {page_id}\n"
                f"title: {title}\n"
                f"space: {space}\n"
                "source_updated: 2025-03-14\n"
                "status: current\n"
                "---\n\n"
                f"{body}\n",
                encoding="utf-8")
        engine.build_fts(root)

        index = Index(root)
        try:
            case = {
                "id": "101",
                "terms": ["patroni", "failover"],
                "query": ["patrni", "failover"],
                "typo": {"word": "patroni", "typed": "patrni", "operation": "delete", "position": 5},
            }
            assert index.rank(match_all(case["query"])) == [], "a mistyped word must not match"
            fixes = index.correct("patrni", 3)
            assert "patroni" in fixes, f"patrni must be corrected to patroni, got {fixes}"
            corrected = index.rank(match_corrected(fixes, ["failover"]))
            assert corrected[:1] == ["101"], f"the corrected query must find 101 first, got {corrected}"

            metrics, _ = evaluate(index, [case], limit=6, candidates=3)
            assert metrics["strict"]["recall"] == 0.0, metrics["strict"]
            assert metrics["correct"]["recall"] == 1.0, metrics["correct"]
            assert metrics["correct"]["mrr"] == 1.0, metrics["correct"]
            assert metrics["strict"]["empty"] == 1.0, metrics["strict"]

            generated = make_cases(index, samples=6, seed=1, min_df=2, max_df=900)
            assert generated, "the selftest corpus must yield at least one case"
            payload = {"version": 1, "kb": "selftest", "seed": 1,
                       "rules": {"samples": 6, "min_df": 2, "max_df": 900},
                       "cases": generated}
            path = Path(tmp) / "cases" / "selftest.json"
            write_cases(path, payload)
            assert read_cases(path) == payload, "a frozen case file must round-trip"
        finally:
            index.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("selftest ok: generation, correction, metrics, freeze and replay")
    return 0


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure the share of queries whose article lands in the first N hits.")
    parser.add_argument("--kb", help="base directory holding kb.sqlite")
    parser.add_argument("--samples", type=int, default=300, help="how many cases to build (default 300)")
    parser.add_argument("--seed", type=int, default=42, help="seed of the case generator (default 42)")
    parser.add_argument("--min-df", type=int, default=3, help="rarest accepted word count (default 3)")
    parser.add_argument("--max-df", type=int, default=900, help="most frequent accepted word (default 900)")
    parser.add_argument("--candidates", type=int, default=None, help="corrections tried per word (default 3)")
    parser.add_argument("--limit", type=int, default=None, help=f"hits per query (default {LIMIT})")
    parser.add_argument("--save", help="freeze the generated cases to this JSON file")
    parser.add_argument("--cases", help="replay a frozen case file instead of generating one")
    parser.add_argument("--json", action="store_true", help="print the measurement as JSON")
    parser.add_argument("--selftest", action="store_true", help="check the stand itself and exit")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    if args.selftest:
        return selftest()
    if not args.kb:
        parser.error("--kb is required unless --selftest is given")
    if args.samples < 1:
        parser.error("--samples must be at least 1")

    index = Index(args.kb)
    try:
        if args.cases:
            frozen = read_cases(Path(args.cases))
            cases = frozen["cases"]
            # A replay must measure what was frozen: the limit and the number of
            # corrections come from the file unless the caller overrides them.
            rules = frozen.get("rules") or {}
            args.limit = int(rules.get("limit", LIMIT)) if args.limit is None else args.limit
            args.candidates = int(rules.get("candidates", 3)) if args.candidates is None else args.candidates
            if args.save:
                print("note: --save is ignored while --cases replays a frozen set", file=sys.stderr)
        else:
            args.limit = LIMIT if args.limit is None else args.limit
            args.candidates = 3 if args.candidates is None else args.candidates
            cases = make_cases(index, args.samples, args.seed, args.min_df, args.max_df)
            if args.save:
                write_cases(Path(args.save), {
                    "version": 1,
                    "kb": index.root.name,
                    "seed": args.seed,
                    "rules": {"samples": args.samples, "min_df": args.min_df,
                              "max_df": args.max_df, "limit": args.limit,
                              "candidates": args.candidates},
                    "cases": cases,
                })
        if not cases:
            print(f"no cases in {index.root.name}: no article has three words between "
                  f"{args.min_df} and {args.max_df} occurrences", file=sys.stderr)
            return 0
        metrics, latencies = evaluate(index, cases, args.limit, args.candidates)
    finally:
        index.close()

    payload = {
        "kb": index.root.name,
        "cases": len(cases),
        "limit": args.limit,
        "candidates": args.candidates,
        "stages": metrics,
        "timing_ms": latencies,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        print(f"{payload['kb']}: {len(cases)} cases, limit {args.limit}, "
              f"{args.candidates} correction(s) per word")
        print_table(metrics, latencies, args.limit)
        print(f"the mistyped word was the first candidate in {100 * metrics['correct']['top1']:.1f}% of cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
