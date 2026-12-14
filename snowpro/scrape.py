"""Step 2.2: download the linked doc pages and split them into anchored sections.

Each page's <article> is converted to markdown and cut at every h1/h2/h3 that
has an id, so a question can link straight to e.g.
https://docs.snowflake.com/en/user-guide/warehouses-multicluster#setting-the-scaling-policy-for-a-multi-cluster-warehouse
Raw HTML is kept (compressed) so `scrape --reparse` can re-split without refetching.
"""

import re
import time
import zlib

import requests
from bs4 import BeautifulSoup, NavigableString
from markdownify import markdownify

from snowpro import config, db
from snowpro.links import fetch_robots

MARK = "⁣@A:"   # invisible separator + tag; survives markdownify untouched
MARK_END = "@⁣"
NOISE_SELECTORS = [
    "a.headerlink", "button", "svg", "script", "style", "noscript", ".sr-only",
    ".codeblock-actions-bar", ".codeblock-bottom-fade",
    ".scrollable-table-toggle-fab", ".scrollable-table-show-more-fab", ".scrollable-table-bottom-fade",
]
HEADING_RE = re.compile(rf"^(#{{1,6}})\s*{re.escape(MARK)}(.+?){re.escape(MARK_END)}\s*(.*)$")


def html_to_sections(html: str, url: str) -> tuple[str, str, list[dict]]:
    """Return (title, canonical_url, sections)."""
    soup = BeautifulSoup(html, "lxml")
    canonical = soup.find("link", rel="canonical")
    canonical_url = canonical["href"] if canonical and canonical.get("href") else url
    article = soup.find("article") or soup.find("main")
    if article is None:
        return "", canonical_url, []

    for sel in NOISE_SELECTORS:
        for tag in article.select(sel):
            tag.decompose()
    # Edition badges ("Enterprise Edition Feature") are exam-relevant: keep as one line.
    for aside in article.select("aside.sfedition"):
        label = aside.select_one(".sidebar-title")
        p = soup.new_tag("p")
        p.string = f"[{(label or aside).get_text(' ', strip=True)}]"
        aside.replace_with(p)

    h1 = article.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else (soup.title.get_text(strip=True) if soup.title else "")
    for h in article.find_all(["h1", "h2", "h3"]):
        if h.get("id"):
            h.insert(0, NavigableString(f"{MARK}{h['id']}{MARK_END} "))

    md = markdownify(
        str(article), heading_style="ATX", bullets="-", strip=["a", "img"],
        escape_underscores=False, escape_asterisks=False, escape_misc=False,
    )

    sections: list[dict] = []
    trail: dict[int, str] = {}
    current = None
    for line in md.splitlines():
        m = HEADING_RE.match(line.strip())
        if m:
            level, anchor, heading = len(m.group(1)), m.group(2), m.group(3).strip()
            trail = {k: v for k, v in trail.items() if k < level}
            trail[level] = heading
            current = {
                "anchor": anchor if (level > 1 or sections) else None,
                "level": level,
                "heading": heading,
                "heading_path": " > ".join(trail[k] for k in sorted(trail)),
                "lines": [f"{'#' * level} {heading}"],
            }
            sections.append(current)
            continue
        if current is None:  # content before the first heading
            current = {"anchor": None, "level": 1, "heading": title, "heading_path": title, "lines": []}
            sections.append(current)
        current["lines"].append(line.replace(MARK, "").replace(MARK_END, ""))

    page_url = canonical_url.split("#")[0]
    out = []
    for i, s in enumerate(sections):
        text = "\n".join(l.rstrip() for l in s.pop("lines"))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if len(text) <= len(s["heading"]) + 4 and i + 1 < len(sections):
            continue  # heading-only stub (e.g. an h2 directly followed by an h3)
        s["text"] = text
        s["section_url"] = page_url + (f"#{s['anchor']}" if s["anchor"] else "")
        out.append(s)
    return title, page_url, out


def _store_sections(conn, url: str, sections: list[dict]) -> None:
    conn.execute("DELETE FROM sections WHERE url=?", (url,))
    conn.executemany(
        """INSERT INTO sections (url, ord, anchor, level, heading, heading_path, section_url, text)
           VALUES (?,?,?,?,?,?,?,?)""",
        [(url, i, s["anchor"], s["level"], s["heading"], s["heading_path"], s["section_url"], s["text"])
         for i, s in enumerate(sections)],
    )


def _get(session: requests.Session, url: str) -> requests.Response:
    for attempt in range(4):
        try:
            resp = session.get(url, timeout=30)
        except requests.RequestException:
            if attempt == 3:
                raise
        else:
            if resp.status_code not in (429, 500, 502, 503, 504):
                return resp
            if attempt == 3:
                return resp
            retry_after = resp.headers.get("Retry-After", "")
            time.sleep(int(retry_after) if retry_after.isdigit() else 5 * (attempt + 1))
            continue
        time.sleep(5 * (attempt + 1))
    raise RuntimeError("unreachable")


def scrape(refresh: bool = False, delay: float = 1.0, limit: int | None = None) -> None:
    with db.connect() as conn:
        query = "SELECT DISTINCT url FROM topic_links"
        if not refresh:
            query += " WHERE url NOT IN (SELECT url FROM pages WHERE http_status = 200)"
        urls = [r["url"] for r in conn.execute(query + " ORDER BY url")]
    if limit:
        urls = urls[:limit]
    if not urls:
        print("Nothing to scrape (all linked pages already fetched; use --refresh to refetch).")
        return

    robots = fetch_robots()
    session = requests.Session()
    session.headers["User-Agent"] = config.USER_AGENT
    print(f"Fetching {len(urls)} pages (~{len(urls) * delay / 60:.0f}+ min at {delay}s between requests)")
    ok = failed = 0
    for i, url in enumerate(urls, start=1):
        if not robots.allowed(url):
            print(f"  [{i}/{len(urls)}] SKIP (robots.txt) {url}")
            continue
        error, status, html, title, final_url, sections = None, None, None, None, None, []
        try:
            resp = _get(session, url)
            status = resp.status_code
            if status == 200:
                html = resp.text
                title, final_url, sections = html_to_sections(html, resp.url)
                if not sections:
                    error = "no <article> content found"
            else:
                error = f"HTTP {status}"
        except Exception as exc:  # network errors: record and move on
            error = f"{type(exc).__name__}: {exc}"
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO pages (url, final_url, title, http_status, fetched_at, html_z, error)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(url) DO UPDATE SET final_url=excluded.final_url, title=excluded.title,
                     http_status=excluded.http_status, fetched_at=excluded.fetched_at,
                     html_z=COALESCE(excluded.html_z, pages.html_z), error=excluded.error""",
                (url, final_url, title, status, db.now(),
                 zlib.compress(html.encode("utf-8")) if html else None, error),
            )
            if sections:
                _store_sections(conn, url, sections)
        if error:
            failed += 1
            print(f"  [{i}/{len(urls)}] FAIL {url}: {error}")
        else:
            ok += 1
            chars = sum(len(s["text"]) for s in sections)
            print(f"  [{i}/{len(urls)}] ok   {url}  ({len(sections)} sections, {chars:,} chars)")
        time.sleep(delay)
    print(f"Done: {ok} fetched, {failed} failed")


def reparse() -> None:
    """Re-split stored HTML (after changing the parser) without hitting the network."""
    with db.connect() as conn:
        rows = conn.execute("SELECT url, html_z FROM pages WHERE html_z IS NOT NULL").fetchall()
        for r in rows:
            title, _, sections = html_to_sections(zlib.decompress(r["html_z"]).decode("utf-8"), r["url"])
            conn.execute("UPDATE pages SET title=? WHERE url=?", (title, r["url"]))
            _store_sections(conn, r["url"], sections)
    print(f"Re-parsed {len(rows)} pages")
