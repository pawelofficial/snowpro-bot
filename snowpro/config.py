"""Paths and constants shared by every pipeline step."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
WORK_DIR = ROOT / "work"
PACKETS_DIR = WORK_DIR / "packets"
ANSWERS_DIR = WORK_DIR / "answers"
PROMPTS_DIR = ROOT / "prompts"

DB_PATH = Path(os.environ.get("SNOWPRO_DB", DATA_DIR / "snowpro.db"))
PDF_PATH = ROOT / "SnowProCoreStudyGuideC03.pdf"
OUTLINE_PATH = DATA_DIR / "exam_outline.json"
TOPIC_LINKS_PATH = DATA_DIR / "topic_links.json"
CANDIDATES_PATH = CACHE_DIR / "doc_candidates.txt"
SITEMAP_CACHE = CACHE_DIR / "sitemap.xml"

DOCS_HOST = "https://docs.snowflake.com"
DOCS_BASE = DOCS_HOST + "/en/"
SITEMAP_URL = DOCS_HOST + "/sitemap.xml"
ROBOTS_URL = DOCS_HOST + "/robots.txt"
USER_AGENT = "snowpro-study-bot/0.1 (personal exam-prep project)"

# Sitemap sections that are never exam material.
EXCLUDED_DOC_PREFIXES = (
    "release-notes/",
    "migrations/",
    "user-guide/data-integration/openflow",  # Openflow: "not tested until globally GA"
)


def ensure_dirs() -> None:
    for d in (DATA_DIR, CACHE_DIR, PACKETS_DIR, ANSWERS_DIR):
        d.mkdir(parents=True, exist_ok=True)
