"""Long-term memory: bullet points of compacted context, plus the raw transcript for details.

data/memory/index.jsonl  one bullet per line: {"id", "time", "task", "text"}
data/memory/<id>.txt     the transcript those bullets were made from
"""
import json
import os
import re
import time
import unicodedata
from pathlib import Path

from paths import ROOT as REPO

ROOT = Path(os.environ.get("SID_MEMORY_DIR", REPO / "data" / "memory"))


def save(task: str, bullets: list[str], transcript: str) -> str:
    ROOT.mkdir(parents=True, exist_ok=True)
    ident = time.strftime("%Y%m%d-%H%M%S-") + f"{time.time_ns() % 1_000_000:06d}"
    (ROOT / f"{ident}.txt").write_text(transcript)
    with open(ROOT / "index.jsonl", "a") as f:
        for text in bullets:
            f.write(json.dumps({"id": ident, "time": time.strftime("%Y-%m-%d %H:%M"), "task": task[:200], "text": text},
                               ensure_ascii=False) + "\n")
    return ident


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).lower()


def _score(terms, text):
    """Substring hits count most; character bigrams catch Japanese phrasing that differs slightly."""
    t = _norm(text)
    score = 0.0
    for term in terms:
        if term in t:
            score += 2 + len(term) / 10
        elif len(term) > 2:
            grams = {term[i:i + 2] for i in range(len(term) - 1)}
            ratio = sum(g in t for g in grams) / len(grams)
            if ratio >= 0.6:
                score += ratio
    return score


def search(query: str, limit=12, detail_lines=15) -> str:
    terms = [t for t in re.split(r"\s+", _norm(query)) if t]
    if not terms or not (ROOT / "index.jsonl").exists():
        return "no results"
    rows = [json.loads(line) for line in (ROOT / "index.jsonl").read_text().splitlines() if line.strip()]
    hits = [(s, i, r) for i, r in enumerate(rows) if (s := _score(terms, f"{r['task']} {r['text']}")) > 0]
    out = [f"- [{r['time']}] {r['text']} (task: {r['task'][:60]})" for _, _, r in sorted(hits, reverse=True,
           key=lambda h: h[:2])[:limit]]
    # Details that did not make it into a bullet (exact values, screen text): grep the transcripts, newest first.
    lines, seen = [], set()
    for path in sorted(ROOT.glob("*.txt"), reverse=True):
        for line in path.read_text().splitlines():
            n = _norm(line)
            if line not in seen and any(t in n for t in terms):
                seen.add(line)
                lines.append((sum(t in n for t in terms), f"  {line[:200]}"))
        if len(lines) > 200:
            break
    lines = [l for _, l in sorted(lines, key=lambda x: -x[0])[:detail_lines]]
    if lines:
        out += ["Matching transcript lines:"] + lines
    return "\n".join(out)[:5000] or "no results"
