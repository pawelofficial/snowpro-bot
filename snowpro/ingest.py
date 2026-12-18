"""Step 3/4: validate answer files and store the questions.

Every generated question passes these checks before it is 'accepted':
  - shape: 4 options / 1 correct (single) or 5-6 options / 2-3 correct (multiple),
    no duplicate options, no "all/none of the above", no references to option letters
  - grounding: source_url is a scraped doc section and evidence_quote really
    appears in it (fuzzy-tolerant); if it appears in another section of the
    packet's excerpt instead, the link is corrected to that section
  - novelty: not a near-duplicate of an existing accepted question
Options are then shuffled (deterministically) so the key isn't always B.
Rejected and duplicate questions are kept with a reason, for inspection.
"""

import hashlib
import json
import random
import re
import sqlite3

from snowpro import db
from snowpro.context import normalize_url, section_text
from snowpro.jobs import answer_path
from snowpro.links import STOPWORDS

LETTERS = "ABCDEF"
BANNED_OPTION_RE = re.compile(r"\b(all|none|both|neither) of the (above|options)\b|\boptions? [A-F]\b|\b[A-F] and [A-F]\b",
                              re.I)
LETTER_REF_RE = re.compile(r"\boptions? [A-F]\b|\(\s*[A-F]\s*\)")
SELECT_SUFFIX_RE = re.compile(r"\s*\(?\s*(select|choose)\s+(one|two|three|\d)\.?\s*\)?\.?\s*$", re.I)
COUNT_WORDS = {2: "TWO", 3: "THREE"}


# --------------------------------------------------------------------------- text helpers
def _norm(s: str) -> str:
    s = s.lower()
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'),
                 ("–", "-"), ("—", "-"), (" ", " "), ("…", "...")):
        s = s.replace(a, b)
    s = re.sub(r"[`*_>|#\\\[\]]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def quote_in(quote: str, text: str) -> bool:
    q = _norm(quote).strip(" .\"'")
    if len(q) < 15:
        return False
    t = _norm(text)
    if q in t:
        return True
    parts = [p.strip(" .\"'") for p in q.split("...") if len(p.strip()) >= 15]
    if len(parts) > 1 and all(p in t for p in parts):
        return True
    # Tolerate small slips (a dropped word, different punctuation): 5-gram coverage.
    qw, tw = re.findall(r"[a-z0-9]+", q), re.findall(r"[a-z0-9]+", t)
    if len(qw) < 8:
        return False
    grams = {tuple(qw[i:i + 5]) for i in range(len(qw) - 4)}
    tgrams = {tuple(tw[i:i + 5]) for i in range(len(tw) - 4)}
    return len(grams & tgrams) / len(grams) >= 0.6


def _tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]+", s.lower()) if len(w) > 2 and w not in STOPWORDS}


def _similar(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


# --------------------------------------------------------------------------- validation
def _check_shape(q: dict) -> tuple[list[str], dict]:
    problems = []
    for field in ("type", "difficulty", "stem", "options", "explanation", "source_url", "evidence_quote"):
        if field not in q or q[field] in (None, ""):
            problems.append(f"missing {field}")
    if problems:
        return problems, q
    qtype = q["type"]
    options = q["options"] if isinstance(q["options"], list) else []
    if qtype not in ("single", "multiple"):
        problems.append(f"bad type {qtype!r}")
    if not all(isinstance(o, dict) and str(o.get("text", "")).strip() and isinstance(o.get("correct"), bool)
               for o in options):
        return problems + ["malformed options"], q

    n_correct = sum(o["correct"] for o in options)
    if qtype == "single" and (len(options) != 4 or n_correct != 1):
        problems.append(f"single needs 4 options/1 correct, got {len(options)}/{n_correct}")
    if qtype == "multiple" and (len(options) not in (5, 6) or n_correct not in (2, 3)):
        problems.append(f"multiple needs 5-6 options/2-3 correct, got {len(options)}/{n_correct}")
    texts = [_norm(o["text"]) for o in options]
    if len(set(texts)) != len(texts):
        problems.append("duplicate options")
    if any(BANNED_OPTION_RE.search(o["text"]) for o in options):
        problems.append("option uses all/none-of-the-above or refers to other options")

    stem = " ".join(q["stem"].split()) if "\n" not in q["stem"] else q["stem"].strip()
    if LETTER_REF_RE.search(stem):
        problems.append("stem refers to option letters")
    stem = SELECT_SUFFIX_RE.sub("", stem).rstrip()
    if qtype == "multiple" and n_correct in COUNT_WORDS:
        # Only the ask counts ("Which two ...", "select three ..."), not numbers in the scenario.
        words = set(re.findall(r"\b(?:which|what|select|choose|identify|pick)\s+(two|three)\b", stem.lower()))
        if words and words != {COUNT_WORDS[n_correct].lower()}:
            problems.append(f"stem asks for {'/'.join(words)} but {n_correct} options are correct")
        stem += f" (Select {COUNT_WORDS[n_correct]}.)"

    clean = dict(q)
    clean["stem"] = stem
    clean["options"] = [{"text": o["text"].strip(), "correct": o["correct"],
                         "rationale": str(o.get("rationale", "")).strip()} for o in options]
    clean["difficulty"] = q["difficulty"] if q["difficulty"] in ("easy", "medium", "hard") else None
    return problems, clean


def _check_grounding(conn: sqlite3.Connection, q: dict, context_urls: list[str]) -> tuple[list[str], str]:
    url = normalize_url(q["source_url"])
    text = section_text(conn, url)
    if text and quote_in(q["evidence_quote"], text):
        return [], url
    # Quote may be real but attributed to the wrong section: search the packet's excerpt, then the page.
    page = url.split("#", 1)[0]
    candidates = list(context_urls) + [r["section_url"] for r in conn.execute(
        "SELECT section_url FROM sections WHERE url=? ORDER BY ord", (page,))]
    for cand in dict.fromkeys(candidates):
        t = section_text(conn, cand)
        if t and quote_in(q["evidence_quote"], t):
            return [], cand
    if text is None:
        return [f"source_url not in scraped docs: {q['source_url']}"], url
    return ["evidence_quote not found in the cited docs"], url


def _shuffle(options: list[dict], seed_text: str) -> list[dict]:
    rng = random.Random(int(hashlib.sha1(seed_text.encode("utf-8")).hexdigest()[:12], 16))
    opts = list(options)
    rng.shuffle(opts)
    return [{"letter": LETTERS[i], **o} for i, o in enumerate(opts)]


def _insert(conn, job, q: dict, status: str, reason: str | None) -> int:
    options = q.get("options") if isinstance(q.get("options"), list) else []
    correct = ",".join(o["letter"] for o in options if isinstance(o, dict) and o.get("correct") and "letter" in o)
    cur = conn.execute(
        """INSERT INTO questions (job_id, topic_id, qtype, difficulty, stem, options, correct, explanation,
                                  source_url, evidence_quote, status, reject_reason, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (job["job_id"], job["topic_id"], str(q.get("type", "?")), q.get("difficulty"), str(q.get("stem", "")),
         json.dumps(options, ensure_ascii=False), correct, str(q.get("explanation", "")),
         q.get("source_url"), q.get("evidence_quote"), status, reason, db.now()),
    )
    return cur.lastrowid


def ingest_generate(conn: sqlite3.Connection, job: sqlite3.Row, data: dict) -> dict:
    questions = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(questions, list):
        raise ValueError("answer must be {\"questions\": [...]}")
    context_urls = json.loads(job["payload"]).get("context_urls", [])
    existing = [(r["question_id"], _tokens(r["stem"] + " " + r["correct_text"])) for r in conn.execute(
        """SELECT q.question_id, q.stem,
                  (SELECT group_concat(json_extract(o.value, '$.text'), ' ') FROM json_each(q.options) o
                   WHERE json_extract(o.value, '$.correct')) AS correct_text
           FROM questions q WHERE q.status='accepted'""")]
    counts = {"accepted": 0, "rejected": 0, "duplicate": 0}
    reasons = []
    for raw in questions:
        problems, q = _check_shape(raw if isinstance(raw, dict) else {})
        if not problems:
            grounding, url = _check_grounding(conn, q, context_urls)
            problems += grounding
            q["source_url"] = url
        if problems:
            _insert(conn, job, q, "rejected", "; ".join(problems))
            counts["rejected"] += 1
            reasons.append("; ".join(problems))
            continue
        q["options"] = _shuffle(q["options"], q["stem"])
        toks = _tokens(q["stem"] + " " + " ".join(o["text"] for o in q["options"] if o["correct"]))
        dup = next((qid for qid, other in existing if _similar(toks, other) >= 0.65), None)
        if dup:
            _insert(conn, job, q, "duplicate", f"near-duplicate of question {dup}")
            counts["duplicate"] += 1
            continue
        qid = _insert(conn, job, q, "accepted", None)
        existing.append((qid, toks))
        counts["accepted"] += 1
    counts["reasons"] = reasons
    return counts


def ingest_verify(conn: sqlite3.Connection, job: sqlite3.Row, data: dict) -> dict:
    answers = data.get("answers") if isinstance(data, dict) else data
    if not isinstance(answers, list):
        raise ValueError("answer must be {\"answers\": [...]}")
    expected = set(json.loads(job["payload"])["question_ids"])
    counts = {"pass": 0, "flag": 0, "fail": 0, "missing": 0}
    seen = set()
    for a in answers:
        qid = a.get("question_id")
        if qid not in expected:
            continue
        seen.add(qid)
        row = conn.execute("SELECT correct FROM questions WHERE question_id=?", (qid,)).fetchone()
        key = set(filter(None, row["correct"].split(",")))
        selected = {str(s).strip().upper() for s in a.get("selected", [])}
        ok = selected == key and not a.get("ambiguous", False)
        # flag: the verifier agrees with the key but couldn't find it in the docs it was given.
        status = ("pass" if a.get("supported_by_docs", True) else "flag") if ok else "fail"
        notes = {"selected": sorted(selected), "key": sorted(key), "ambiguous": bool(a.get("ambiguous")),
                 "supported_by_docs": bool(a.get("supported_by_docs")), "comment": a.get("comment", "")}
        conn.execute("UPDATE questions SET verify_status=?, verify_notes=? WHERE question_id=?",
                     (status, json.dumps(notes, ensure_ascii=False), qid))
        counts[status] += 1
    counts["missing"] = len(expected - seen)  # left unverified; plan-verify picks them up again
    return counts


def ingest_job(conn: sqlite3.Connection, job: sqlite3.Row, data: dict | None = None) -> dict:
    """Validate and store one job's answer; marks the job done/failed. Returns counts."""
    conn.commit()
    # Take the write lock up front: a deferred transaction that reads first and writes later
    # fails at once with "database is locked" if another worker commits in between (WAL).
    conn.execute("BEGIN IMMEDIATE")  # all-or-nothing per job; waits out busy_timeout
    try:
        if data is None:
            data = json.loads(answer_path(job["job_id"]).read_text(encoding="utf-8-sig"))
        counts = (ingest_generate if job["kind"] == "generate" else ingest_verify)(conn, job, data)
    except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        conn.rollback()
        conn.execute("UPDATE jobs SET status='failed', error=?, updated_at=? WHERE job_id=?",
                     (f"ingest: {exc}", db.now(), job["job_id"]))
        conn.commit()
        return {"error": str(exc)}
    except BaseException:
        conn.rollback()
        raise
    conn.execute("UPDATE jobs SET status='done', error=NULL, updated_at=? WHERE job_id=?",
                 (db.now(), job["job_id"]))
    conn.commit()
    return counts


def describe(job: sqlite3.Row, counts: dict) -> str:
    label = f"job-{job['job_id']:05d} {job['kind']:<8} {job['topic_id'] or '':<7}"
    if "error" in counts:
        return f"{label} FAILED: {counts['error']}"
    if job["kind"] == "generate":
        s = f"{label} +{counts['accepted']} accepted, {counts['rejected']} rejected, {counts['duplicate']} duplicate"
        for r in counts.get("reasons", [])[:3]:
            s += f"\n    rejected: {r}"
        return s
    return (f"{label} {counts['pass']} pass, {counts['flag']} flag, {counts['fail']} fail, "
            f"{counts['missing']} missing")


def ingest_all(kind: str | None = None) -> None:
    with db.connect() as conn:
        q = "SELECT * FROM jobs WHERE status IN ('pending', 'failed')"
        args = []
        if kind:
            q += " AND kind=?"
            args.append(kind)
        jobs = [j for j in conn.execute(q + " ORDER BY job_id", args).fetchall()
                if answer_path(j["job_id"]).exists()]
        if not jobs:
            print("No answer files waiting for ingest.")
            return
        for job in jobs:
            conn.execute("UPDATE jobs SET runner=COALESCE(runner, 'session') WHERE job_id=?", (job["job_id"],))
            print(describe(job, ingest_job(conn, job)))
