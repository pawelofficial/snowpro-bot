"""Step 3: plan work and write packets.

A *job* asks for N questions on one topic (kind 'generate') or for a blind
re-solve of a handful of existing questions (kind 'verify'). Packets are
written just before they are worked on, so a generate packet always lists the
questions that already exist for its topic.

Whoever works a packet (you in a Claude Code session, or `snowpro run` driving
`claude -p`) writes JSON to work/answers/job-NNNNN.json; `ingest` validates it.
"""

import json
import math
import sqlite3
from pathlib import Path

from snowpro import config, db
from snowpro.context import build_context, build_section_context
from snowpro.outline import load_outline

FOCUS_ANGLES = [
    "Core behavior: what the feature does and how it works.",
    "Scenario and decision: a practitioner has a requirement; pick the right feature, setting or approach.",
    "Defaults, limits and edge cases the docs state (what happens when ..., what is not supported).",
    "Privileges, roles, editions and security implications.",
    "Cost and performance trade-offs, and documented best practices.",
    "Troubleshooting: explain an observed behavior or choose the fix.",
    "Comparison: tell this feature apart from related or easily confused features.",
    "Command and parameter behavior: what a given command, parameter or option does (no memorizing syntax).",
]

GENERATE_SCHEMA = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["single", "multiple"]},
                    "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"]},
                    "stem": {"type": "string"},
                    "options": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "correct": {"type": "boolean"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["text", "correct", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    "explanation": {"type": "string"},
                    "source_url": {"type": "string"},
                    "evidence_quote": {"type": "string"},
                },
                "required": ["type", "difficulty", "stem", "options", "explanation",
                             "source_url", "evidence_quote"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["questions"],
    "additionalProperties": False,
}

VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question_id": {"type": "integer"},
                    "selected": {"type": "array", "items": {"type": "string", "enum": list("ABCDEF")}},
                    "ambiguous": {"type": "boolean"},
                    "supported_by_docs": {"type": "boolean"},
                    "comment": {"type": "string"},
                },
                "required": ["question_id", "selected", "ambiguous", "supported_by_docs", "comment"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["answers"],
    "additionalProperties": False,
}

SCHEMAS = {"generate": GENERATE_SCHEMA, "verify": VERIFY_SCHEMA}

GENERATE_FORMAT = """## Output format

Return one JSON object and nothing else:

```json
{"questions": [
  {"type": "single",                 // "single" (4 options, 1 correct) or "multiple" (5 options, 2-3 correct)
   "difficulty": "medium",           // "easy" | "medium" | "hard"
   "stem": "A Snowflake practitioner ... Which ...?",
   "options": [{"text": "...", "correct": true,  "rationale": "Why this is right."},
               {"text": "...", "correct": false, "rationale": "Why this is wrong."}],
   "explanation": "Short teaching note on the underlying concept.",
   "source_url": "https://docs.snowflake.com/en/...#anchor",
   "evidence_quote": "Verbatim sentence(s) from that section."}
]}
```
"""

VERIFY_FORMAT = """## Output format

Return one JSON object and nothing else:

```json
{"answers": [{"question_id": 123, "selected": ["B"], "ambiguous": false,
              "supported_by_docs": true, "comment": ""}]}
```
"""


# --------------------------------------------------------------------------- paths & rules
def packet_path(job_id: int) -> Path:
    return config.PACKETS_DIR / f"job-{job_id:05d}.md"


def answer_path(job_id: int) -> Path:
    return config.ANSWERS_DIR / f"job-{job_id:05d}.json"


def _format_samples() -> str:
    out = ["## Official sample questions (style reference only; don't reuse their content)", ""]
    for q in load_outline()["sample_questions"]:
        out.append(f"**Sample {q['number']}.** {q['stem']}")
        out.append("")
        for o in q["options"]:
            out.append(f"- {o['letter']}. {o['text']}{'  <- correct' if o['correct'] else ''}")
        out.append("")
    return "\n".join(out)


def rules_text(kind: str) -> str:
    base = (config.PROMPTS_DIR / f"{kind}.md").read_text(encoding="utf-8").strip()
    if kind == "generate":
        return f"{base}\n\n{_format_samples()}\n{GENERATE_FORMAT}"
    return f"{base}\n\n{VERIFY_FORMAT}"


def write_rules_files() -> dict[str, Path]:
    config.ensure_dirs()
    paths = {}
    for kind in ("generate", "verify"):
        p = config.WORK_DIR / f"RULES-{kind}.md"
        p.write_text(rules_text(kind) + "\n", encoding="utf-8", newline="\n")
        paths[kind] = p
    return paths


# --------------------------------------------------------------------------- planning
def _new_job(conn: sqlite3.Connection, kind: str, topic_id: str | None, payload: dict) -> int:
    ts = db.now()
    cur = conn.execute(
        "INSERT INTO jobs (kind, topic_id, payload, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (kind, topic_id, json.dumps(payload), "pending", ts, ts),
    )
    return cur.lastrowid


def topic_targets(conn: sqlite3.Connection, total: int, min_per_topic: int) -> dict[str, int]:
    """Spread `total` questions over topics: domain weight first, then evenly within a domain."""
    topics = conn.execute(
        """SELECT t.topic_id, t.domain_id, t.domain_weight FROM topics t
           WHERE t.excluded = 0 AND EXISTS (
               SELECT 1 FROM topic_links tl JOIN sections s ON s.url = tl.url WHERE tl.topic_id = t.topic_id)
           ORDER BY t.topic_id"""
    ).fetchall()
    if not topics:
        raise SystemExit("No topics with scraped docs yet - run `links load` and `scrape` first.")
    by_domain: dict[str, list] = {}
    for t in topics:
        by_domain.setdefault(t["domain_id"], []).append(t)
    weight_sum = sum(ts[0]["domain_weight"] for ts in by_domain.values())

    raw = {}
    for ts in by_domain.values():
        share = total * ts[0]["domain_weight"] / weight_sum / len(ts)
        for t in ts:
            raw[t["topic_id"]] = share
    targets = {k: math.floor(v) for k, v in raw.items()}
    leftover = total - sum(targets.values())
    for k in sorted(raw, key=lambda k: raw[k] - targets[k], reverse=True)[:leftover]:
        targets[k] += 1
    return {k: max(v, min_per_topic) for k, v in targets.items()}


def plan_generate(total: int, per_job: int = 5, multi_ratio: float = 0.25, min_per_topic: int = 2) -> None:
    with db.connect() as conn:
        targets = topic_targets(conn, total, min_per_topic)
        have = dict(conn.execute(
            "SELECT topic_id, COUNT(*) FROM questions WHERE status='accepted' GROUP BY topic_id").fetchall())
        queued: dict[str, int] = {}
        for r in conn.execute("SELECT topic_id, payload FROM jobs WHERE kind='generate' AND status='pending'"):
            queued[r["topic_id"]] = queued.get(r["topic_id"], 0) + json.loads(r["payload"])["n"]
        n_jobs_so_far = dict(conn.execute(
            "SELECT topic_id, COUNT(*) FROM jobs WHERE kind='generate' GROUP BY topic_id").fetchall())

        # Per-topic list of job sizes still needed.
        todo: dict[str, list[int]] = {}
        for topic_id, target in targets.items():
            need = target - have.get(topic_id, 0) - queued.get(topic_id, 0)
            if need > 0:
                todo[topic_id] = [per_job] * (need // per_job) + ([need % per_job] if need % per_job else [])

        # Insert round-robin across topics so a partial run still covers everything evenly.
        created = n_questions = 0
        expected_multi = assigned_multi = 0.0
        round_no = 0
        while any(todo.values()):
            for topic_id in sorted(todo):
                if not todo[topic_id]:
                    continue
                n = todo[topic_id].pop(0)
                expected_multi += n * multi_ratio
                n_multi = max(0, min(n, round(expected_multi - assigned_multi)))
                assigned_multi += n_multi
                idx = n_jobs_so_far.get(topic_id, 0) + round_no
                focus = FOCUS_ANGLES[(idx + int(topic_id.replace(".", "").replace("-", ""))) % len(FOCUS_ANGLES)]
                _new_job(conn, "generate", topic_id, {"n": n, "n_multi": n_multi, "focus": focus})
                created += 1
                n_questions += n
            round_no += 1

    print(f"Target {total} questions over {len(targets)} topics; "
          f"already accepted {sum(have.get(t, 0) for t in targets)}, already queued {sum(queued.values())}")
    print(f"Created {created} generate jobs for {n_questions} questions "
          f"(~{multi_ratio:.0%} multiple-select)")


def plan_verify(batch_size: int = 8, redo: bool = False) -> None:
    """Queue accepted questions for blind verification (redo: also ones already verified)."""
    with db.connect() as conn:
        in_flight = set()
        for r in conn.execute("SELECT payload FROM jobs WHERE kind='verify' AND status='pending'"):
            in_flight.update(json.loads(r["payload"])["question_ids"])
        rows = conn.execute(
            """SELECT question_id, topic_id FROM questions
               WHERE status='accepted' AND (verify_status IS NULL OR ?) ORDER BY topic_id, question_id""",
            (redo,)).fetchall()
        by_topic: dict[str, list[int]] = {}
        for r in rows:
            if r["question_id"] not in in_flight:
                by_topic.setdefault(r["topic_id"], []).append(r["question_id"])
        # One topic per batch: the packet carries the docs the questions were generated from.
        batches = []
        for topic_id in sorted(by_topic):
            qids = by_topic[topic_id]
            n_chunks = -(-len(qids) // batch_size)
            size = -(-len(qids) // n_chunks)  # even split: 9 -> 5+4, not 8+1
            batches += [qids[i:i + size] for i in range(0, len(qids), size)]
        for b in batches:
            _new_job(conn, "verify", None, {"question_ids": b})
    print(f"Created {len(batches)} verify jobs covering {sum(map(len, batches))} questions")


# --------------------------------------------------------------------------- packets
def _interleave_domains(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Order jobs so any prefix (a --limit run, a run cut short by a usage limit) covers all
    domains in proportion: round r holds each topic's r-th job, spread evenly by domain."""
    rounds: dict[int, dict[str, list]] = {}
    seen: dict[str, int] = {}
    for r in rows:
        rnd = seen.get(r["topic_id"], 0)
        seen[r["topic_id"]] = rnd + 1
        rounds.setdefault(rnd, {}).setdefault(r["topic_id"].split(".")[0], []).append(r)
    out = []
    for rnd in sorted(rounds):
        keyed = [((i + 0.5) / len(js), dom, j) for dom, js in rounds[rnd].items() for i, j in enumerate(js)]
        out += [j for _, _, j in sorted(keyed, key=lambda x: (x[0], x[1]))]
    return out


def pending_jobs(conn: sqlite3.Connection, kind: str, limit: int | None = None,
                 include_failed: bool = False, distinct_topics: bool = False) -> list[sqlite3.Row]:
    statuses = ("pending", "failed") if include_failed else ("pending",)
    rows = conn.execute(
        f"SELECT * FROM jobs WHERE kind=? AND status IN ({','.join('?' * len(statuses))}) ORDER BY job_id",
        (kind, *statuses),
    ).fetchall()
    if kind == "generate":
        rows = _interleave_domains(rows)
    if distinct_topics:
        seen, picked = set(), []
        for r in rows:
            if r["topic_id"] not in seen:
                seen.add(r["topic_id"])
                picked.append(r)
        rows = picked
    return rows[:limit] if limit else rows


def _existing_stems(conn: sqlite3.Connection, topic_id: str, limit: int = 40) -> list[str]:
    rows = conn.execute(
        """SELECT stem FROM questions WHERE topic_id=? AND status IN ('accepted', 'duplicate')
           ORDER BY question_id DESC LIMIT ?""", (topic_id, limit)).fetchall()
    out = []
    for r in rows:
        s = " ".join(r["stem"].split())
        out.append(s if len(s) <= 220 else s[:217] + "...")
    return out


def _generate_packet(conn: sqlite3.Connection, job: sqlite3.Row) -> str:
    payload = json.loads(job["payload"])
    t = conn.execute("SELECT * FROM topics WHERE topic_id=?", (job["topic_id"],)).fetchone()
    docs, urls = build_context(conn, t["topic_id"])
    payload["context_urls"] = urls
    conn.execute("UPDATE jobs SET payload=?, updated_at=? WHERE job_id=?",
                 (json.dumps(payload), db.now(), job["job_id"]))

    n, n_multi = payload["n"], payload["n_multi"]
    mix = f"{n - n_multi} multiple choice (single answer)"
    if n_multi:
        mix += f" and {n_multi} multiple select"
    existing = _existing_stems(conn, t["topic_id"])
    lines = [
        f"# Packet job-{job['job_id']:05d} (generate)",
        "",
        f"Write your JSON answer to: work/answers/job-{job['job_id']:05d}.json",
        "",
        "## Assignment",
        "",
        f"- Exam domain: {t['domain_id']} {t['domain_name']} ({t['domain_weight']:.0f}% of the exam)",
        f"- Objective: {t['objective_id']} {t['objective_name']}",
        f"- Topic: {t['path']}",
        f"- Write {n} questions: {mix}.",
        "- Difficulty: mostly medium, at least one hard, at most one easy.",
        f"- Angle for this packet: {payload['focus']}",
        "",
        "## Questions that already exist for this topic (don't duplicate them)",
        "",
    ]
    lines += [f"- {s}" for s in existing] or ["- (none yet)"]
    lines += ["", "## Documentation", "", docs, ""]
    return "\n".join(lines)


def _verify_packet(conn: sqlite3.Connection, job: sqlite3.Row) -> str:
    qids = json.loads(job["payload"])["question_ids"]
    rows = conn.execute(
        f"SELECT * FROM questions WHERE question_id IN ({','.join('?' * len(qids))}) ORDER BY question_id",
        qids).fetchall()
    # Same evidence the generator had: cited sections first (always fit), then the rest of
    # each question's generation context, in order, until the budget runs out.
    urls = [r["source_url"] for r in rows if r["source_url"]]
    for job_id in dict.fromkeys(r["job_id"] for r in rows):
        gen = conn.execute("SELECT payload FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if gen:
            urls += json.loads(gen["payload"]).get("context_urls", [])
    lines = [
        f"# Packet job-{job['job_id']:05d} (verify)",
        "",
        f"Write your JSON answer to: work/answers/job-{job['job_id']:05d}.json",
        "",
        "## Documentation",
        "",
        build_section_context(conn, urls, budget=70_000),
        "",
        "## Questions",
        "",
    ]
    for r in rows:
        lines += [f"### question_id {r['question_id']}", "", r["stem"], ""]
        lines += [f"{o['letter']}. {o['text']}" for o in json.loads(r["options"])]
        lines.append("")
    return "\n".join(lines)


def write_packet(conn: sqlite3.Connection, job: sqlite3.Row) -> tuple[Path, str]:
    text = _generate_packet(conn, job) if job["kind"] == "generate" else _verify_packet(conn, job)
    path = packet_path(job["job_id"])
    config.ensure_dirs()
    path.write_text(text, encoding="utf-8", newline="\n")
    return path, text


def write_packets(kind: str = "generate", limit: int = 3) -> None:
    rules = write_rules_files()
    with db.connect() as conn:
        jobs = pending_jobs(conn, kind, limit, distinct_topics=(kind == "generate"))
        if not jobs:
            print(f"No pending {kind} jobs. Create some with `snowpro plan` / `snowpro plan-verify`.")
            return
        print(f"Rules: {rules[kind].relative_to(config.ROOT)}")
        for job in jobs:
            path, text = write_packet(conn, job)
            print(f"  {path.relative_to(config.ROOT)}  ->  "
                  f"{answer_path(job['job_id']).relative_to(config.ROOT)}  ({len(text):,} chars)")


def unplan(kind: str = "generate") -> None:
    """Delete pending jobs that were never worked (no answer file), e.g. to re-plan with other settings."""
    with db.connect() as conn:
        rows = conn.execute("SELECT job_id FROM jobs WHERE kind=? AND status='pending'", (kind,)).fetchall()
        ids = [r["job_id"] for r in rows if not answer_path(r["job_id"]).exists()]
        for job_id in ids:
            conn.execute("DELETE FROM jobs WHERE job_id=?", (job_id,))
            packet_path(job_id).unlink(missing_ok=True)
    print(f"Removed {len(ids)} pending {kind} jobs")


def requeue_failed(kind: str | None = None) -> None:
    with db.connect() as conn:
        q = "UPDATE jobs SET status='pending', error=NULL, updated_at=? WHERE status='failed'"
        args: list = [db.now()]
        if kind:
            q += " AND kind=?"
            args.append(kind)
        n = conn.execute(q, args).rowcount
    print(f"Re-queued {n} failed jobs")
