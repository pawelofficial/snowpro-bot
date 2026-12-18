"""Inspect and export the question bank."""

import csv
import json
from datetime import datetime, timezone
from collections import Counter
import random
import textwrap

from snowpro import config, db


def stats() -> None:
    with db.connect() as conn:
        print("Questions by domain")
        print(f"  {'domain':<58} {'topics':>6} {'accepted':>8} {'verified':>8} {'v-flag':>6} {'v-fail':>6} "
              f"{'rejected':>8} {'dupes':>6} {'queued':>6}")
        rows = conn.execute(
            """SELECT t.domain_id, t.domain_name, t.domain_weight,
                      COUNT(DISTINCT CASE WHEN t.excluded=0 THEN t.topic_id END) AS topics,
                      SUM(q.status='accepted') AS accepted,
                      SUM(q.status='accepted' AND q.verify_status='pass') AS verified,
                      SUM(q.status='accepted' AND q.verify_status='fail') AS vfail,
                      SUM(q.status='accepted' AND q.verify_status='flag') AS vflag,
                      SUM(q.status='rejected') AS rejected,
                      SUM(q.status='duplicate') AS dupes
               FROM topics t LEFT JOIN questions q ON q.topic_id = t.topic_id
               GROUP BY t.domain_id ORDER BY t.domain_id""").fetchall()
        queued = dict(conn.execute(
            """SELECT t.domain_id, SUM(json_extract(j.payload, '$.n')) FROM jobs j
               JOIN topics t ON t.topic_id = j.topic_id
               WHERE j.kind='generate' AND j.status IN ('pending','failed') GROUP BY t.domain_id""").fetchall())
        tot = [0] * 8
        for r in rows:
            vals = [r["topics"], r["accepted"] or 0, r["verified"] or 0, r["vflag"] or 0, r["vfail"] or 0,
                    r["rejected"] or 0, r["dupes"] or 0, queued.get(r["domain_id"]) or 0]
            tot = [a + b for a, b in zip(tot, vals)]
            name = f"{r['domain_id']} {r['domain_name']} ({r['domain_weight']:.0f}%)"
            print(f"  {name[:58]:<58} " + " ".join(f"{v:>{w}}" for v, w in zip(vals, (6, 8, 8, 6, 6, 8, 6, 6))))
        print(f"  {'total':<58} " + " ".join(f"{v:>{w}}" for v, w in zip(tot, (6, 8, 8, 6, 6, 8, 6, 6))))

        print("\nJobs")
        for r in conn.execute("SELECT kind, status, COUNT(*) n FROM jobs GROUP BY kind, status ORDER BY kind, status"):
            print(f"  {r['kind']:<9} {r['status']:<8} {r['n']}")
        cost = conn.execute("SELECT SUM(cost_usd) FROM jobs").fetchone()[0]
        if cost:
            print(f"  claude -p notional cost so far: ${cost:.2f}")

        reasons = conn.execute(
            """SELECT reject_reason, COUNT(*) n FROM questions WHERE status='rejected'
               GROUP BY reject_reason ORDER BY n DESC LIMIT 6""").fetchall()
        if reasons:
            print("\nTop reject reasons")
            for r in reasons:
                print(f"  {r['n']:>4}  {r['reject_reason'][:110]}")
        pages = conn.execute("SELECT COUNT(*), SUM(http_status=200) FROM pages").fetchone()
        print(f"\nDocs: {pages[1] or 0}/{pages[0]} pages fetched, "
              f"{conn.execute('SELECT COUNT(*) FROM sections').fetchone()[0]} sections")


def topics() -> None:
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT t.topic_id, t.path, t.excluded,
                      (SELECT COUNT(*) FROM topic_links tl WHERE tl.topic_id=t.topic_id) AS links,
                      (SELECT COUNT(*) FROM topic_links tl JOIN pages p ON p.url=tl.url
                        WHERE tl.topic_id=t.topic_id AND p.http_status=200) AS fetched,
                      (SELECT COUNT(*) FROM questions q WHERE q.topic_id=t.topic_id AND q.status='accepted') AS qs
               FROM topics t ORDER BY t.topic_id""").fetchall()
    print(f"{'topic':<8} {'links':>5} {'pages':>5} {'qs':>4}  path")
    for r in rows:
        flag = "  [excluded]" if r["excluded"] else ""
        print(f"{r['topic_id']:<8} {r['links']:>5} {r['fetched']:>5} {r['qs']:>4}  {r['path']}{flag}")


def _load_questions(conn, where: str = "", args: tuple = ()) -> list[dict]:
    rows = conn.execute(
        f"""SELECT q.*, t.domain_id, t.domain_name, t.objective_id, t.objective_name, t.path, t.name
            FROM questions q JOIN topics t ON t.topic_id = q.topic_id
            WHERE q.status='accepted' {where} ORDER BY q.question_id""", args).fetchall()
    return [dict(r) for r in rows]


def format_question(q: dict, reveal: bool = True) -> str:
    opts = json.loads(q["options"]) if isinstance(q["options"], str) else q["options"]
    wrap = lambda s, ind="": textwrap.fill(s, 100, initial_indent=ind, subsequent_indent=ind + "   ")  # noqa: E731
    out = [f"#{q['question_id']}  [{q['domain_id']} > {q['objective_id']} {q['objective_name']} > {q['path']}]"
           f"  {q['qtype']}, {q['difficulty']}" + (f", verify: {q['verify_status']}" if q.get("verify_status") else ""),
           ""]
    out += [textwrap.fill(p, 100) for p in q["stem"].split("\n\n")]
    out.append("")
    out += [wrap(f"{o['letter']}. {o['text']}") for o in opts]
    if reveal:
        out += ["", f"Answer: {q['correct']}", "", textwrap.fill(q["explanation"], 100), ""]
        out += [wrap(f"{o['letter']}{'*' if o['correct'] else ' '} {o['rationale']}", "  ") for o in opts]
        out += ["", f"Docs: {q['source_url']}"]
        if q.get("verify_notes") and q.get("verify_status") in ("fail", "flag"):
            out.append(f"Verifier: {q['verify_notes']}")
    return "\n".join(out)


def show(n: int = 1, question_id: int | None = None, topic: str | None = None, hide: bool = False) -> None:
    with db.connect() as conn:
        if question_id:
            qs = [dict(r) for r in conn.execute(
                """SELECT q.*, t.domain_id, t.domain_name, t.objective_id, t.objective_name, t.path, t.name
                   FROM questions q JOIN topics t ON t.topic_id=q.topic_id WHERE q.question_id=?""",
                (question_id,))]
        elif topic:
            qs = _load_questions(conn, "AND q.topic_id = ?", (topic,))
        else:
            qs = _load_questions(conn, "AND COALESCE(q.verify_status, '') != 'fail'")
    if not qs:
        print("No questions found.")
        return
    for q in (qs if question_id else random.sample(qs, min(n, len(qs)))):
        print(format_question(q, reveal=not hide))
        print("\n" + "-" * 100 + "\n")


def question_records(verified_only: bool = False, include_failed: bool = False) -> list[dict]:
    """Accepted questions as export records; verify failures are left out unless include_failed."""
    if verified_only:
        where = "AND q.verify_status = 'pass'"
    elif include_failed:
        where = ""
    else:
        where = "AND COALESCE(q.verify_status, '') != 'fail'"
    with db.connect() as conn:
        qs = _load_questions(conn, where)
    records = []
    for q in qs:
        opts = json.loads(q["options"])
        records.append({
            "id": q["question_id"],
            "domain": f"{q['domain_id']} {q['domain_name']}",
            "objective": f"{q['objective_id']} {q['objective_name']}",
            "topic_id": q["topic_id"],
            "topic": q["path"],
            "type": q["qtype"],
            "difficulty": q["difficulty"],
            "question": q["stem"],
            "options": [{"letter": o["letter"], "text": o["text"]} for o in opts],
            "answer": q["correct"].split(","),
            "explanation": q["explanation"],
            "option_rationales": {o["letter"]: o["rationale"] for o in opts},
            "doc_url": q["source_url"],
            "evidence_quote": q["evidence_quote"],
            "verified": q["verify_status"] == "pass",
            "verify_status": q["verify_status"] or "unverified",
            "verify_comment": (json.loads(q["verify_notes"]).get("comment", "") if q["verify_notes"] else ""),
        })
    return records


def export(verified_only: bool = False, include_failed: bool = False) -> None:
    """Write data/questions.json (read by study.html and later the bot) and data/questions.csv.

    Accepted questions; verify failures are left out unless include_failed."""
    records = question_records(verified_only, include_failed)
    for r in records:
        r["domain_id"] = r["domain"].split(" ", 1)[0]
    counts = Counter(r["domain_id"] for r in records)
    with db.connect() as conn:
        domains = [{"id": d["domain_id"], "name": d["domain_name"], "weight": d["weight"], "count": counts[d["domain_id"]]}
                   for d in conn.execute("""SELECT domain_id, domain_name, MAX(domain_weight) AS weight FROM topics
                                            GROUP BY domain_id ORDER BY domain_id""")]
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    json_path = config.DATA_DIR / "questions.json"
    payload = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "domains": domains, "questions": records}
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    # Same data as a script: a page opened from disk may load a <script> beside it, but not fetch a JSON file.
    js_path = config.DATA_DIR / "questions.js"
    js_path.write_text("window.SNOWPRO_DATA = " + json.dumps(payload, ensure_ascii=False) + ";\n",
                       encoding="utf-8", newline="\n")

    csv_path = config.DATA_DIR / "questions.csv"
    letters = "ABCDEF"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:  # BOM so Excel reads UTF-8
        w = csv.writer(f)
        w.writerow(["id", "domain", "objective", "topic_id", "topic", "type", "difficulty", "question",
                    *[f"option_{x}" for x in letters], "answer", "explanation",
                    *[f"why_{x}" for x in letters], "doc_url", "evidence_quote",
                    "verify_status", "verify_comment"])
        for r in records:
            texts = {o["letter"]: o["text"] for o in r["options"]}
            w.writerow([r["id"], r["domain"], r["objective"], r["topic_id"], r["topic"], r["type"],
                        r["difficulty"], r["question"], *[texts.get(x, "") for x in letters],
                        ",".join(r["answer"]), r["explanation"],
                        *[r["option_rationales"].get(x, "") for x in letters], r["doc_url"],
                        r["evidence_quote"], r["verify_status"], r["verify_comment"]])
    verified = sum(r["verify_status"] == "pass" for r in records)
    print(f"Exported {len(records)} questions ({verified} verified) to {js_path} (for study.html), {json_path} and {csv_path}")
