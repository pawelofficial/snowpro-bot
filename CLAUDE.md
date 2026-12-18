# CLAUDE.md

SnowPro Core (COF-C03) study bot. This repo currently holds the question-generation pipeline (steps 1-4 in README.md); the Telegram bot comes later and will read `data/questions.json` (written by `snowpro export`, also read by `study.html`).

## Environment

- Python 3.13 project venv managed by uv: `uv sync`, then `uv run snowpro <command>`. Don't use the shared venvs in `C:\gh`.
- The LLM is Claude Code itself, never the Anthropic API/SDK: either this session (option A) or `claude -p` driven by `snowpro run` (option B).
- State lives in `data/snowpro.db` (SQLite, gitignored). `data/exam_outline.json` and `data/topic_links.json` are committed artifacts.

## Generating questions in a session (option A)

When asked to "generate N questions" (or "verify questions"):

1. `uv run snowpro stats` - see what's queued. If nothing is pending, `uv run snowpro plan --total <target>` (or `plan-verify`).
2. `uv run snowpro packets --limit 3` (add `--kind verify` for verification). It prints packet -> answer-file pairs and the rules file `work/RULES-generate.md` / `work/RULES-verify.md`.
3. Read the rules file once, then each packet. Follow the rules exactly: questions grounded in the packet's documentation, `source_url` copied from a `<section url=...>`, `evidence_quote` copied verbatim from that section.
4. Write the JSON answer to the path the packet names (`work/answers/job-NNNNN.json`), shaped like the rules file's "Output format".
5. `uv run snowpro ingest` and read the result: fix and re-ingest if questions were rejected for shape or quote problems (rewrite the answer file, then `uv run snowpro ingest` again - failed jobs are retried).
6. Repeat from step 2. Spot-check with `uv run snowpro show -n 2`.

Don't edit the database by hand; go through `ingest`.

## Changing the pipeline

- Prompts are `prompts/generate.md` and `prompts/verify.md`; the sample questions and output format are appended by `snowpro/jobs.py:rules_text`.
- Validation rules live in `snowpro/ingest.py`; doc context selection in `snowpro/context.py`.
- After changing the HTML parser in `snowpro/scrape.py`, run `uv run snowpro scrape --reparse` (no network).
- Scraping must respect docs.snowflake.com robots.txt (handled in `links.Robots`) and stay at ~1 request/second.
