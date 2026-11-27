#!/usr/bin/env python3
"""check.py - verify every quote in a mentor's answer against mentors/<slug>/sources/.

Usage:
    python3 check.py <slug> <answer.md>            # prints the cleaned answer
    python3 check.py <slug> <answer.md> --report   # also prints a JSON report to stderr

Answer format (required by every mentor.md):

    ## Quotes
    [Q1] "exact words" (<source file name>, 12:34)
    [Q2] "exact words" (<source file name>, 1:02:10)

    ## Answer
    A sentence that rests on a quote ends with its tag [Q1]. Another [Q1][Q2].
    I never covered that.

Rules enforced:
  1. A quote counts as found only if its words appear contiguously, in order, in the
     source file it cites (case, punctuation and line breaks ignored, because captions
     have none of those reliably). If the cited file is wrong, the quote is not found.
  2. The time mark must fall within 90 seconds of where the words actually are.
  3. A quote that fails is removed, and so is every Answer sentence that cites it.
  4. An Answer sentence that cites no quote is removed (it would be an answer from
     memory), except the exact sentence "I never covered that." and lines that are
     part of the persona answer to "who are you".
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TIME_SLACK = 90  # seconds
NEVER = "i never covered that"
WHO_ARE_YOU = re.compile(r"\bi am claude\b|\bi'm claude\b", re.I)

QUOTE_RE = re.compile(r'^\s*\[(Q\d+)\]\s*["“](.+?)["”]\s*\((.+?),\s*([\d:]+)\)\s*$')
LINE_RE = re.compile(r"^\[(\d{1,2}(?::\d{2}){1,2})\]\s*(.*)$")
TAG_RE = re.compile(r"\[(Q\d+)\]")


def to_seconds(stamp):
    secs = 0
    for part in stamp.split(":"):
        secs = secs * 60 + int(part)
    return secs


def words(text):
    text = text.lower().replace("’", "'")
    text = re.sub(r"\[[^\]]*\]", " ", text)          # caption noise like [Music]
    return re.findall(r"[a-z0-9']+", text)


def load_source(path):
    """Return the transcript as a list of (word, seconds)."""
    out = []
    in_body = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() == "---":
            in_body = True
            continue
        if not in_body:
            continue
        m = LINE_RE.match(line)
        if not m:
            continue
        t = to_seconds(m.group(1))
        out.extend((w, t) for w in words(m.group(2)))
    return out


def find(quote_words, source):
    """Start times of every contiguous match of quote_words in source."""
    n = len(quote_words)
    seq = [w for w, _ in source]
    hits = []
    for i in range(len(seq) - n + 1):
        if seq[i] == quote_words[0] and seq[i:i + n] == quote_words:
            hits.append(source[i][1])
    return hits


def resolve_file(sources_dir, cited):
    cited = cited.strip()
    for cand in (sources_dir / cited, sources_dir / (cited + ".md")):
        if cand.is_file() and cand.resolve().parent == sources_dir.resolve():
            return cand
    return None


def split_sentences(text):
    # A sentence ends at . ! or ? and keeps any [Qn] tags that follow it.
    pattern = re.compile(r".+?(?:[.!?]+[\"”’)]*(?:\s*\[Q\d+\])*|$)", re.S)
    return [s for s in (p.strip() for p in pattern.findall(text)) if s]


def check(slug, answer_text):
    sources_dir = ROOT / "mentors" / slug / "sources"
    if not sources_dir.is_dir():
        sys.exit(f"no sources folder: {sources_dir}")

    cache = {}
    lines = answer_text.splitlines()
    good, bad, report = set(), set(), []
    out_lines = []
    section = None
    answer_lines = []

    for line in lines:
        head = line.strip().lower()
        if head.startswith("## "):
            section = "quotes" if "quote" in head else "answer" if "answer" in head else "other"
            out_lines.append(line)
            continue
        if section == "quotes":
            m = QUOTE_RE.match(line)
            if not m:
                if line.strip():
                    report.append({"line": line.strip(), "status": "malformed quote line, removed"})
                else:
                    out_lines.append(line)
                continue
            qid, text, cited, stamp = m.groups()
            path = resolve_file(sources_dir, cited)
            status = "not found"
            if path is None:
                status = "cited file does not exist"
            else:
                if path not in cache:
                    cache[path] = load_source(path)
                qw = words(text)
                hits = find(qw, cache[path]) if len(qw) >= 3 else []
                if len(qw) < 3:
                    status = "too short to verify (under 3 words)"
                elif hits:
                    want = to_seconds(stamp)
                    if any(abs(h - want) <= TIME_SLACK for h in hits):
                        status = "found"
                    else:
                        status = "words found, wrong time mark (actual: %s)" % ", ".join(
                            fmt(h) for h in hits[:3])
            report.append({"id": qid, "status": status})
            if status == "found":
                good.add(qid)
                out_lines.append(line)
            else:
                bad.add(qid)
            continue
        if section == "answer":
            answer_lines.append(line)
            continue
        out_lines.append(line)

    # Rebuild the Answer section, sentence by sentence, keeping paragraph breaks.
    kept_answer, removed_sentences = [], 0
    para = []
    for line in answer_lines + [""]:
        if line.strip():
            para.append(line.strip())
            continue
        if para:
            keep = []
            for s in split_sentences(" ".join(para)):
                tags = set(TAG_RE.findall(s))
                plain = re.sub(r"[^a-z' ]", "", s.lower()).strip()
                if tags and tags <= good:
                    keep.append(s)
                elif not tags and (plain == NEVER or WHO_ARE_YOU.search(s)):
                    keep.append(s)
                else:
                    removed_sentences += 1
            if keep:
                kept_answer.append(" ".join(keep))
            para = []

    # Put the answer back after its header.
    final = []
    for line in out_lines:
        final.append(line)
        if line.strip().lower().startswith("## ") and "answer" in line.lower():
            final.append("")
            final.append("\n\n".join(kept_answer) if kept_answer else
                         "(Nothing in my answer survived the quote check.)")
    summary = {
        "mentor": slug,
        "quotes_found": len(good),
        "quotes_removed": len(bad),
        "sentences_removed": removed_sentences,
        "details": report,
    }
    return "\n".join(final).rstrip() + "\n", summary


def fmt(s):
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    slug, path = sys.argv[1], Path(sys.argv[2])
    cleaned, summary = check(slug, path.read_text(encoding="utf-8"))
    sys.stdout.write(cleaned)
    if "--report" in sys.argv:
        sys.stderr.write(json.dumps(summary, indent=2) + "\n")
