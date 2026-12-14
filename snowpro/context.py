"""Assemble the documentation excerpt a packet carries for one topic.

Pages come in the curated rank order. A page that fits its share of the budget
goes in whole; a long page (e.g. a SQL reference page) contributes its intro plus
the sections that mention the topic's keywords most densely, in page order.
"""

import re
import sqlite3
from html import escape

from snowpro.links import _keywords

DEFAULT_BUDGET = 70_000   # characters of docs per packet (~17k tokens)
DEFAULT_PAGE_CAP = 30_000


def _topic_weights(topic: sqlite3.Row) -> dict[str, float]:
    weights: dict[str, float] = {}
    for word in _keywords(topic["objective_name"]):
        weights[word] = 0.5
    for word in _keywords(topic["path"]):
        weights[word] = 1.0
    for word in _keywords(topic["name"]):
        weights[word] = 3.0
    return weights


def _score(section: sqlite3.Row, weights: dict[str, float]) -> float:
    heading, text = section["heading_path"].lower(), section["text"].lower()
    raw = sum(w * (4 * heading.count(k) + min(text.count(k), 12)) for k, w in weights.items())
    return raw / (1 + len(text) / 8000) ** 0.5


def _page_weights(sections: list[sqlite3.Row], weights: dict[str, float]) -> dict[str, float]:
    """Down-weight keywords that appear in most sections of this page (e.g. 'option' on a SQL reference page)."""
    texts = [(s["heading_path"] + " " + s["text"]).lower() for s in sections]
    out = {}
    for k, w in weights.items():
        df = sum(k in t for t in texts) / len(texts)
        out[k] = w * (1.05 - df)
    return out


def _select(sections: list[sqlite3.Row], weights: dict[str, float], cap: int) -> list[tuple[sqlite3.Row, str]]:
    if sum(len(s["text"]) for s in sections) <= cap:
        return [(s, s["text"]) for s in sections]
    weights = _page_weights(sections, weights)
    chosen = {0: sections[0]["text"][:cap]}
    used = len(chosen[0])
    scores = {i: _score(sections[i], weights) for i in range(1, len(sections))}
    for i in sorted(scores, key=lambda i: -scores[i]):
        text = sections[i]["text"]
        room = cap - used
        if len(text) <= room:
            chosen[i] = text
        elif room >= 3000 and scores[i] > 0:
            chosen[i] = text[: room - 40].rsplit("\n", 1)[0] + "\n[... section truncated ...]"
        else:
            continue
        used += len(chosen[i])
    return [(sections[i], chosen[i]) for i in sorted(chosen)]


def build_context(conn: sqlite3.Connection, topic_id: str,
                  budget: int = DEFAULT_BUDGET, page_cap: int = DEFAULT_PAGE_CAP) -> tuple[str, list[str]]:
    """Return (documentation markup, list of section urls included)."""
    topic = conn.execute("SELECT * FROM topics WHERE topic_id=?", (topic_id,)).fetchone()
    weights = _topic_weights(topic)
    pages = conn.execute(
        """SELECT p.url, p.title FROM topic_links tl JOIN pages p ON p.url = tl.url
           WHERE tl.topic_id=? AND p.http_status=200 ORDER BY tl.rank""",
        (topic_id,),
    ).fetchall()
    remaining, parts, urls = budget, [], []
    for page in pages:
        if remaining < 2000:
            break
        sections = conn.execute("SELECT * FROM sections WHERE url=? ORDER BY ord", (page["url"],)).fetchall()
        sections = [s for s in sections if s["section_url"] not in urls]  # redirects can duplicate a page
        if not sections:
            continue
        picked = _select(sections, weights, min(page_cap, remaining))
        body = []
        for s, text in picked:
            body.append(f'<section url="{escape(s["section_url"])}" path="{escape(s["heading_path"])}">\n'
                        f"{text}\n</section>")
            urls.append(s["section_url"])
            remaining -= len(text)
        parts.append(f'<page title="{escape(page["title"] or "")}" url="{escape(page["url"])}">\n'
                     + "\n".join(body) + "\n</page>")
    return "<documentation>\n" + "\n".join(parts) + "\n</documentation>", urls


def build_section_context(conn: sqlite3.Connection, section_urls: list[str], budget: int = 40_000) -> str:
    """Documentation markup for specific sections (used by verification packets).

    Sections are chosen in the priority order given until the budget runs out, then printed
    grouped by page in document order."""
    chosen, remaining = {}, budget
    for url in dict.fromkeys(section_urls):
        s = conn.execute("SELECT * FROM sections WHERE section_url=?", (url,)).fetchone()
        if s is None:
            continue
        if len(s["text"]) > remaining:
            if remaining < 3000:
                break
            chosen[url] = (s, s["text"][:remaining] + "\n[...]")
            break
        chosen[url] = (s, s["text"])
        remaining -= len(s["text"])
    pages: dict[str, list] = {}
    for s, text in chosen.values():
        pages.setdefault(s["url"], []).append((s["ord"], s, text))
    parts = []
    for page_url, items in pages.items():
        title = conn.execute("SELECT title FROM pages WHERE url=?", (page_url,)).fetchone()
        body = [f'<section url="{escape(s["section_url"])}" path="{escape(s["heading_path"])}">\n{text}\n</section>'
                for _, s, text in sorted(items, key=lambda x: x[0])]
        parts.append(f'<page title="{escape(title["title"] if title else "")}" url="{escape(page_url)}">\n'
                     + "\n".join(body) + "\n</page>")
    return "<documentation>\n" + "\n".join(parts) + "\n</documentation>"


def section_text(conn: sqlite3.Connection, url: str) -> str | None:
    """Text behind a section url, or the whole page for an anchor-less page url."""
    url = normalize_url(url)
    row = conn.execute("SELECT text FROM sections WHERE section_url=?", (url,)).fetchone()
    if row:
        return row["text"]
    page = url.split("#", 1)[0]
    rows = conn.execute("SELECT text FROM sections WHERE url=? ORDER BY ord", (page,)).fetchall()
    return "\n\n".join(r["text"] for r in rows) if rows else None


def normalize_url(url: str) -> str:
    url = url.strip().replace("http://", "https://")
    url = re.sub(r"\?[^#]*", "", url)
    base, _, anchor = url.partition("#")
    base = base.rstrip("/")
    base = re.sub(r"^https://docs\.snowflake\.com/(?!en/)", "https://docs.snowflake.com/en/", base)
    return base + (f"#{anchor}" if anchor else "")
