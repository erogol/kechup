"""`kechup search`: read-only Okapi BM25 over one project (stdlib only).

Indexes task titles and notes, project lessons, and tasks/*/REPORT.md
split by headings (up to level 3)."""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kechup.errors import KechupError
from kechup.lessons import load_lessons
from kechup.model import load_tasks

SNIPPET_CHARS = 480
TABLE_SNIPPET_CHARS = 800
K1 = 1.5
B = 0.75

STOPWORDS = frozenset(
    "a an and are as at be by did do does for from had has have how in is it its "
    "of on or that the their them they this to was we were what when where which "
    "who why will with you your".split()
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_./+-]+")
_SPLIT_SUB_RE = re.compile(
    r"[_./+-]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])"
)
_HEADING_RE = re.compile(r"^#{1,3}\s+")
_TASK_DIR_RE = re.compile(r"^(T\d+)\b")


def tokenize(text: str) -> list[str]:
    """Lowercase terms. Snake, camel, and dotted tokens also add their parts."""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        low = raw.lower().strip("._+-/")
        if not low or low in STOPWORDS:
            continue
        tokens.append(low)
        parts = [p.lower() for p in _SPLIT_SUB_RE.split(raw) if p]
        if len(parts) > 1:
            tokens.extend(p for p in parts if len(p) >= 2 and p not in STOPWORDS and p != low)
        if len(low) > 4 and low.endswith("s") and not low.endswith("ss"):
            tokens.append(low[:-1])
        elif len(low) > 5 and low.endswith("ed"):
            tokens.append(low[:-2])
        elif len(low) > 6 and low.endswith("ing"):
            tokens.append(low[:-3])
    return tokens


@dataclass
class _Doc:
    kind: str  # task | lesson | report
    source: str
    body: str
    title_tokens: list[str]
    body_tokens: list[str] = field(default_factory=list)


def _task_docs(project_root: Path) -> list[_Doc]:
    docs: list[_Doc] = []
    for task in load_tasks(project_root).tasks.values():
        notes = "\n".join(str(n.get("text", "")) for n in task.notes)
        body = f"{task.title}\n{notes}".strip()
        docs.append(
            _Doc("task", task.id, body, tokenize(f"{task.id} {task.title}"), tokenize(body))
        )
    return docs


def _lesson_docs(project_root: Path) -> list[_Doc]:
    docs: list[_Doc] = []
    for item in load_lessons(project_root)["lessons"]:
        tags = " ".join(str(t) for t in item.get("tags") or [])
        text = item["text"]
        docs.append(
            _Doc("lesson", item["id"], text, tokenize(f"{item['id']} {tags}"), tokenize(f"{text} {tags}"))
        )
    return docs


def _report_docs(project_root: Path) -> list[_Doc]:
    docs: list[_Doc] = []
    tasks_dir = project_root / "tasks"
    if not tasks_dir.is_dir():
        return docs
    for path in sorted(tasks_dir.glob("*/REPORT.md")):
        match = _TASK_DIR_RE.match(path.parent.name)
        tid = match.group(1) if match else path.parent.name
        rel = path.relative_to(project_root).as_posix()
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        sections: list[tuple[str, int, list[str]]] = []
        heading, start, body = "", 1, []
        for lineno, line in enumerate(lines, start=1):
            if _HEADING_RE.match(line):
                sections.append((heading, start, body))
                heading, start, body = _HEADING_RE.sub("", line).strip(), lineno, []
            else:
                body.append(line)
        sections.append((heading, start, body))
        for heading, start, body in sections:
            text = "\n".join(body).strip()
            if not text:
                continue
            label = f"{rel}:{start}" + (f" # {heading}" if heading else "")
            docs.append(_Doc("report", label, text, tokenize(f"{tid} {heading}"), tokenize(text)))
    return docs


def make_snippet(body: str, query_terms: set[str]) -> str:
    """The best-matching line and the lines after it, joined with " | ".
    A section with a Markdown table gets the longer table budget."""
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if not lines:
        return ""
    max_chars = TABLE_SNIPPET_CHARS if any(ln.startswith("|") for ln in lines) else SNIPPET_CHARS
    hits = [len(set(tokenize(ln)) & query_terms) for ln in lines]
    best = hits.index(max(hits))
    start = best
    # In a table, start at the header row so the columns keep their names.
    if lines[best].startswith("|"):
        while start > 0 and lines[start - 1].startswith("|"):
            start -= 1
    elif best > 0:
        start = best - 1
    parts: list[str] = []
    total = 0
    for ln in lines[start:]:
        room = max_chars - total - (3 if parts else 0)
        if room <= 40:
            break
        if len(ln) > room:
            parts.append(ln[: room - 3] + "...")
            break
        parts.append(ln)
        total += len(ln) + (3 if len(parts) > 1 else 0)
    return " | ".join(parts)


def search(project_root: Path, query: str, limit: int) -> dict[str, Any]:
    """Rank all project documents against `query` with Okapi BM25."""
    if limit < 1:
        raise KechupError(1, "bad_limit", "--limit must be 1 or more")
    t0 = time.perf_counter()
    docs = _task_docs(project_root) + _lesson_docs(project_root) + _report_docs(project_root)
    q_terms = set(tokenize(query))
    q_lower = query.lower().strip()
    results: list[dict[str, Any]] = []
    if docs and q_terms:
        tfs: list[Counter[str]] = []
        lens: list[int] = []
        df: Counter[str] = Counter()
        for doc in docs:
            terms = doc.body_tokens + doc.title_tokens * 2  # title field boost
            tf = Counter(terms)
            tfs.append(tf)
            lens.append(len(terms))
            df.update(tf.keys())
        n_docs = len(docs)
        avgdl = max(sum(lens) / n_docs, 1e-6)
        scored: list[tuple[float, int]] = []
        for idx, (doc, tf, dl) in enumerate(zip(docs, tfs, lens)):
            score = 0.0
            for term in q_terms:
                f = tf.get(term, 0)
                if f:
                    idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                    score += idf * f * (K1 + 1.0) / (f + K1 * (1.0 - B + B * dl / avgdl))
            if score <= 0.0:
                continue
            if len(q_lower) >= 4 and q_lower in doc.body.lower():
                score *= 1.25
            if doc.kind == "lesson":
                score *= 1.15
            scored.append((score, idx))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        for score, idx in scored[:limit]:
            doc = docs[idx]
            results.append(
                {
                    "rank": len(results) + 1,
                    "kind": doc.kind,
                    "source": doc.source,
                    "score": round(score, 4),
                    "snippet": make_snippet(doc.body, q_terms),
                }
            )
    return {
        "query": query,
        "doc_count": len(docs),
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "results": results,
    }

