"""Step 2.1: find the documentation pages relevant to each topic.

Flow:
  1. `links candidates` - download docs.snowflake.com/sitemap.xml, drop sections
     that are never exam material (release notes, migrations, Openflow) and paths
     robots.txt disallows -> data/cache/doc_candidates.txt
  2. Curate data/topic_links.json (topic_id -> doc paths). `links suggest <topic>`
     ranks candidate paths by keyword overlap to help with that.
  3. `links load` - validate every path against the candidates and load them
     into the topic_links table (the scraper reads from there).
"""

import json
import re

import requests

from snowpro import config, db

STOPWORDS = {
    "and", "the", "for", "with", "use", "using", "based", "different", "snowflake", "types",
    "type", "data", "e.g.", "of", "on", "in", "to", "a", "an", "vs", "best", "practices",
}


# --------------------------------------------------------------------------- robots.txt
class Robots:
    """Minimal robots.txt matcher that understands '*' and '$' (urllib's doesn't)."""

    def __init__(self, text: str, agent: str = "*"):
        self.rules: list[tuple[bool, re.Pattern]] = []
        applies = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (s.strip() for s in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                applies = value == agent or value == "*"
            elif applies and key in ("allow", "disallow") and value:
                pattern = re.escape(value).replace(r"\*", ".*")
                if pattern.endswith(r"\$"):
                    pattern = pattern[:-2] + "$"
                self.rules.append((key == "allow", re.compile(pattern)))

    def allowed(self, url: str) -> bool:
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        best = None  # longest matching rule wins
        for allow, rx in self.rules:
            m = rx.match(path)
            if m and (best is None or len(rx.pattern) > best[0]):
                best = (len(rx.pattern), allow)
        return True if best is None else best[1]


def fetch_robots() -> Robots:
    resp = requests.get(config.ROBOTS_URL, headers={"User-Agent": config.USER_AGENT}, timeout=30)
    resp.raise_for_status()
    return Robots(resp.text)


# --------------------------------------------------------------------------- candidates
def to_path(url_or_path: str) -> str:
    """Normalise a docs URL or path to the sitemap-relative form, e.g. 'user-guide/warehouses'."""
    p = url_or_path.strip().split("#", 1)[0].split("?", 1)[0]
    p = re.sub(r"^https?://docs\.snowflake\.com", "", p)
    p = re.sub(r"^/?(en/)?", "", p)
    return p.strip("/")


def to_url(path: str) -> str:
    return config.DOCS_BASE + to_path(path)


def build_candidates(refresh: bool = False) -> list[str]:
    config.ensure_dirs()
    if refresh or not config.SITEMAP_CACHE.exists():
        print(f"Downloading {config.SITEMAP_URL} ...")
        resp = requests.get(config.SITEMAP_URL, headers={"User-Agent": config.USER_AGENT}, timeout=120)
        resp.raise_for_status()
        config.SITEMAP_CACHE.write_bytes(resp.content)
    xml = config.SITEMAP_CACHE.read_text(encoding="utf-8")
    urls = re.findall(r"<loc>\s*(.*?)\s*</loc>", xml)
    robots = fetch_robots()

    paths, dropped_section, dropped_robots = [], 0, 0
    for url in urls:
        if not url.startswith(config.DOCS_BASE):
            continue
        path = to_path(url)
        if not path:
            continue
        if path.startswith(config.EXCLUDED_DOC_PREFIXES):
            dropped_section += 1
            continue
        if not robots.allowed(url):
            dropped_robots += 1
            continue
        paths.append(path)
    paths = sorted(set(paths))
    config.CANDIDATES_PATH.write_text("\n".join(paths) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(urls)} sitemap URLs -> {len(paths)} candidate pages "
          f"({dropped_section} in excluded sections, {dropped_robots} disallowed by robots.txt)")
    print(f"Wrote {config.CANDIDATES_PATH.relative_to(config.ROOT)}")
    return paths


def load_candidates() -> set[str]:
    if not config.CANDIDATES_PATH.exists():
        build_candidates()
    return {l.strip() for l in config.CANDIDATES_PATH.read_text(encoding="utf-8").splitlines() if l.strip()}


# --------------------------------------------------------------------------- suggest
def _keywords(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for w in words:
        if w in STOPWORDS or len(w) < 3:
            continue
        out.append(w[:-1] if w.endswith("s") and len(w) > 4 else w)
    return out


def suggest(topic_id: str, n: int = 20) -> list[tuple[float, str]]:
    with db.connect() as conn:
        t = conn.execute("SELECT * FROM topics WHERE topic_id=?", (topic_id,)).fetchone()
    if not t:
        raise SystemExit(f"Unknown topic {topic_id}")
    leaf = set(_keywords(t["name"]))
    context = set(_keywords(t["path"] + " " + t["objective_name"])) - leaf
    scored = []
    for path in load_candidates():
        tokens = set(_keywords(path.replace("/", " ").replace("-", " ").replace("_", " ")))
        score = 2 * len(leaf & tokens) + 0.5 * len(context & tokens)
        if path.startswith(("user-guide/", "guides-overview")):
            score += 0.25  # conceptual pages beat reference pages for exam prep
        if score > 0:
            scored.append((score - 0.01 * path.count("/"), path))
    scored.sort(key=lambda x: (-x[0], x[1]))
    print(f"{t['topic_id']}  {t['objective_name']} > {t['path']}")
    for score, path in scored[:n]:
        print(f"  {score:5.2f}  {path}")
    return scored[:n]


# --------------------------------------------------------------------------- load
def load() -> None:
    if not config.TOPIC_LINKS_PATH.exists():
        raise SystemExit(f"{config.TOPIC_LINKS_PATH} not found - curate it first (see README).")
    spec = json.loads(config.TOPIC_LINKS_PATH.read_text(encoding="utf-8"))["topics"]
    candidates = load_candidates()
    with db.connect() as conn:
        topics = {r["topic_id"]: r for r in conn.execute("SELECT * FROM topics")}
        bad, n_links = [], 0
        conn.execute("DELETE FROM topic_links")
        for topic_id, entry in spec.items():
            if topic_id not in topics:
                bad.append(f"{topic_id}: unknown topic id")
                continue
            seen = set()
            for rank, raw in enumerate(entry["urls"], start=1):
                path = to_path(raw)
                if path not in candidates:
                    bad.append(f"{topic_id}: '{raw}' is not a candidate doc page")
                    continue
                if path in seen:
                    continue
                seen.add(path)
                conn.execute("INSERT INTO topic_links (topic_id, url, rank) VALUES (?,?,?)",
                             (topic_id, to_url(path), rank))
                n_links += 1
        missing = [tid for tid, t in topics.items() if not t["excluded"]
                   and not conn.execute("SELECT 1 FROM topic_links WHERE topic_id=?", (tid,)).fetchone()]
        n_pages = conn.execute("SELECT COUNT(DISTINCT url) FROM topic_links").fetchone()[0]
    print(f"Loaded {n_links} links ({n_pages} distinct pages) for {len(spec)} topics")
    for b in bad:
        print("  WARN", b)
    if missing:
        print(f"  WARN {len(missing)} active topics have no links: {', '.join(missing)}")
