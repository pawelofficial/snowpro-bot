"""Step 1: turn the study-guide PDF into a structured exam outline.

Deterministic parsing (no LLM): the guide marks objectives as '1.4 ...' and
topics with bullet glyphs (● level 1, ○ level 2, ■ level 3). Each leaf of that
tree becomes a *topic*, the unit that links, packets and questions hang off.
"""

import json
import re
from pathlib import Path

from pypdf import PdfReader

from snowpro import config, db

BULLETS = {"●": 1, "○": 2, "■": 3}
NOT_TESTED_RE = re.compile(r"\(\s*Feature will not be tested[^)]*\)", re.I)
WEIGHT_RE = re.compile(r"^\s*(\d)\.0\s+(.+?)\s+(\d{1,3})%\s*$")
DOMAIN_RE = re.compile(r"^Domain (\d)\.0:\s*(.+)$")
RESOURCES_RE = re.compile(r"^Domain \d\.0 Study Resources")


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    text = text.replace("IcebergTM", "Iceberg").replace("’", "'")
    return text


def _finish_item(item: dict) -> dict:
    name = _clean(item["name"])
    note = None
    m = NOT_TESTED_RE.search(name)
    if m:
        note = m.group(0).strip("() ")
        name = _clean(NOT_TESTED_RE.sub("", name))
    name = name.rstrip("*").strip()
    return {
        "name": name,
        "note": note,
        "children": [_finish_item(c) for c in item["children"]],
    }


def _parse_weights(pages: list[str]) -> tuple[dict, int]:
    for i, page in enumerate(pages):
        weights = {}
        for line in page.splitlines():
            m = WEIGHT_RE.match(line)
            if m:
                weights[m.group(1) + ".0"] = {"name": _clean(m.group(2)), "weight": int(m.group(3))}
        if len(weights) >= 3:
            return weights, i
    raise ValueError("Could not find the domain weightings table in the PDF")


def _parse_domains(pages: list[str], start_page: int) -> list[dict]:
    domains: list[dict] = []
    domain = objective = last = None
    stack: list[dict] = []
    in_resources = False

    for page in pages[start_page:]:
        for raw in page.splitlines():
            line = raw.strip()
            if not line or line.isdigit():  # blank / page number
                continue
            m = DOMAIN_RE.match(line)
            if m:
                domain = {"id": m.group(1) + ".0", "name": _clean(m.group(2)), "objectives": []}
                domains.append(domain)
                objective = last = None
                in_resources = False
                continue
            if RESOURCES_RE.match(line):
                in_resources = True
                continue
            if in_resources or domain is None:
                continue
            m = re.match(r"^(\d)\.(\d+)\s+(.+)$", line)
            if m and m.group(1) + ".0" == domain["id"]:
                objective = {"id": f"{m.group(1)}.{m.group(2)}", "name": m.group(3), "items": []}
                domain["objectives"].append(objective)
                last, stack = objective, []
                continue
            if objective is None:
                continue
            level = BULLETS.get(line[0])
            if level:
                item = {"name": line[1:].strip(), "children": []}
                stack = stack[: level - 1]
                (stack[-1]["children"] if stack else objective["items"]).append(item)
                stack.append(item)
                last = item
                continue
            # Wrapped line: continue the previous objective/bullet text.
            last["name"] += " " + line

    for d in domains:
        for o in d["objectives"]:
            o["name"] = _clean(o["name"])
            o["items"] = [_finish_item(i) for i in o["items"]]
    return domains


def _parse_samples(pages: list[str]) -> list[dict]:
    questions: list[dict] = []
    active = False
    current_q = current_opt = None
    pending_break = False
    for page in pages:
        for raw in page.splitlines():
            line = raw.strip()
            if not active:
                active = bool(re.search(r"SAMPLE QUESTIONS\s*$", line))
                continue
            if re.match(r"^NEXT STEPS\s*$", line):
                active = False
                break
            if not line:
                pending_break = True
                continue
            if line.isdigit():
                continue
            m = re.match(r"^(\d+)\.\s+(.*)$", line)
            if m:
                current_q = {"number": int(m.group(1)), "stem": m.group(2), "options": []}
                questions.append(current_q)
                current_opt, pending_break = None, False
                continue
            m = re.match(r"^([A-F])\.\s+(.*)$", line)
            if m and current_q is not None:
                current_opt = {"letter": m.group(1), "text": m.group(2)}
                current_q["options"].append(current_opt)
                continue
            if current_opt is not None:
                current_opt["text"] += " " + line
            elif current_q is not None:
                current_q["stem"] += ("\n\n" if pending_break else " ") + line
            pending_break = False
        if questions and not active:
            break

    for q in questions:
        q["stem"] = "\n\n".join(_clean(p) for p in q["stem"].split("\n\n"))
        for o in q["options"]:
            text = _clean(o["text"])
            o["correct"] = text.endswith("*")
            o["text"] = text.rstrip("*").strip()
    return questions


def _leaves(items: list[dict], parents: list[str]):
    for item in items:
        path = parents + [item["name"]]
        if item["children"]:
            yield from _leaves(item["children"], path)
        else:
            yield path, item["note"]


def build_outline(pdf_path: Path = config.PDF_PATH) -> dict:
    pages = [p.extract_text() or "" for p in PdfReader(str(pdf_path)).pages]
    weights, weights_page = _parse_weights(pages)
    domains = _parse_domains(pages, weights_page + 1)

    topics = []
    for d in domains:
        w = weights.get(d["id"])
        if not w:
            raise ValueError(f"No weight found for domain {d['id']}")
        d["weight"] = w["weight"]
        for o in d["objectives"]:
            for i, (path, note) in enumerate(_leaves(o["items"], []), start=1):
                topics.append({
                    "topic_id": f"{o['id']}-{i:02d}",
                    "domain_id": d["id"],
                    "objective_id": o["id"],
                    "path": " > ".join(path),
                    "name": path[-1],
                    "excluded": note is not None,
                    "note": note,
                })

    # Sanity checks: fail loudly if a new guide version breaks the parser.
    total = sum(d["weight"] for d in domains)
    problems = []
    if len(domains) != len(weights):
        problems.append(f"found {len(domains)} domain sections but {len(weights)} weights")
    if total != 100:
        problems.append(f"domain weights sum to {total}, not 100")
    problems += [f"domain {d['id']} has no objectives" for d in domains if not d["objectives"]]
    problems += [
        f"objective {o['id']} has no topics"
        for d in domains for o in d["objectives"] if not o["items"]
    ]
    if problems:
        raise ValueError("Outline parse looks wrong: " + "; ".join(problems))

    updated = next((m.group(1).strip() for p in pages[:2]
                    if (m := re.search(r"Last Updated:\s*(.+)", p))), None)
    return {
        "exam": "SnowPro Core COF-C03",
        "source_pdf": pdf_path.name,
        "guide_last_updated": updated,
        "domains": domains,
        "topics": topics,
        "sample_questions": _parse_samples(pages),
    }


def load_outline() -> dict:
    if not config.OUTLINE_PATH.exists():
        raise SystemExit("No outline yet - run `snowpro outline` first.")
    return json.loads(config.OUTLINE_PATH.read_text(encoding="utf-8"))


def run(pdf_path: Path = config.PDF_PATH) -> dict:
    outline = build_outline(pdf_path)
    config.ensure_dirs()
    config.OUTLINE_PATH.write_text(json.dumps(outline, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    domains = {d["id"]: d for d in outline["domains"]}
    objectives = {o["id"]: o for d in outline["domains"] for o in d["objectives"]}
    with db.connect() as conn:
        for t in outline["topics"]:
            d, o = domains[t["domain_id"]], objectives[t["objective_id"]]
            conn.execute(
                """INSERT INTO topics (topic_id, domain_id, domain_name, domain_weight, objective_id,
                                       objective_name, path, name, excluded, note)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(topic_id) DO UPDATE SET
                     domain_id=excluded.domain_id, domain_name=excluded.domain_name,
                     domain_weight=excluded.domain_weight, objective_id=excluded.objective_id,
                     objective_name=excluded.objective_name, path=excluded.path,
                     name=excluded.name, excluded=excluded.excluded, note=excluded.note""",
                (t["topic_id"], d["id"], d["name"], d["weight"], o["id"], o["name"],
                 t["path"], t["name"], int(t["excluded"]), t["note"]),
            )

    n_obj = len(objectives)
    n_excl = sum(t["excluded"] for t in outline["topics"])
    print(f"Wrote {config.OUTLINE_PATH.relative_to(config.ROOT)}: {len(domains)} domains, "
          f"{n_obj} objectives, {len(outline['topics'])} topics ({n_excl} excluded as not-yet-tested), "
          f"{len(outline['sample_questions'])} sample questions")
    for d in outline["domains"]:
        n = sum(1 for t in outline["topics"] if t["domain_id"] == d["id"] and not t["excluded"])
        print(f"  {d['id']} {d['name']} - {d['weight']}% - {len(d['objectives'])} objectives, {n} topics")
    return outline
