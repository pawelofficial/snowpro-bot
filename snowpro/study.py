"""Build the study app: data/questions.json plus study.html, one file with the data embedded.

study.html works offline by double-click (no server, no fetch). Progress is kept in the
browser's localStorage and can be moved between machines as a CSV from the app's Data tab.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from snowpro import config, db
from snowpro.report import question_records

TEMPLATE = Path(__file__).with_name("study_template.html")
HTML_PATH = config.ROOT / "study.html"
JSON_PATH = config.DATA_DIR / "questions.json"
PLACEHOLDER = "__SNOWPRO_DATA__"


def build() -> None:
    records = question_records()  # accepted questions, verify failures left out
    for r in records:
        r["domain_id"] = r["domain"].split(" ", 1)[0]
        r.pop("verified", None)  # verify_status says the same
    counts = Counter(r["domain_id"] for r in records)
    with db.connect() as conn:
        domains = [
            {"id": d["domain_id"], "name": d["domain_name"], "weight": d["weight"], "count": counts[d["domain_id"]]}
            for d in conn.execute(
                """SELECT domain_id, domain_name, MAX(domain_weight) AS weight FROM topics
                   GROUP BY domain_id ORDER BY domain_id""")
        ]
    payload = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "domains": domains,
        "questions": records,
    }
    JSON_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")

    html = TEMPLATE.read_text(encoding="utf-8")
    if html.count(PLACEHOLDER) != 1:
        raise SystemExit(f"{TEMPLATE} must contain {PLACEHOLDER} exactly once")
    # "<" only occurs inside JSON strings; escaping it keeps "</script>" in a question harmless.
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    HTML_PATH.write_text(html.replace(PLACEHOLDER, blob), encoding="utf-8", newline="\n")

    verified = sum(r["verify_status"] == "pass" for r in records)
    print(f"Wrote {JSON_PATH} and {HTML_PATH} ({len(records)} questions, {verified} verified, "
          f"{HTML_PATH.stat().st_size / 1e6:.1f} MB). Open study.html in a browser.")
