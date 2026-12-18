"""Command line: `snowpro <command>` (or `python -m snowpro <command>`)."""

import argparse
import sys


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(prog="snowpro", description="SnowPro Core practice-question pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("outline", help="step 1: parse the study-guide PDF into data/exam_outline.json + topics")

    links = sub.add_parser("links", help="step 2.1: doc candidates, suggestions, load topic_links.json")
    lsub = links.add_subparsers(dest="links_cmd", required=True)
    c = lsub.add_parser("candidates", help="download sitemap, filter to candidate doc pages")
    c.add_argument("--refresh", action="store_true", help="re-download the sitemap")
    s = lsub.add_parser("suggest", help="rank candidate pages for a topic by keyword overlap")
    s.add_argument("topic_id")
    s.add_argument("-n", type=int, default=20)
    lsub.add_parser("load", help="validate data/topic_links.json and load it")

    sc = sub.add_parser("scrape", help="step 2.2: fetch linked pages and split into sections")
    sc.add_argument("--refresh", action="store_true", help="refetch pages already downloaded")
    sc.add_argument("--reparse", action="store_true", help="re-split stored HTML, no network")
    sc.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default 1.0)")
    sc.add_argument("--limit", type=int)

    sub.add_parser("topics", help="list topics with link/page/question counts")

    pl = sub.add_parser("plan", help="queue generate jobs so the bank reaches --total questions")
    pl.add_argument("--total", type=int, required=True, help="target number of accepted questions")
    pl.add_argument("--per-job", type=int, default=5, help="questions per packet (default 5)")
    pl.add_argument("--multi-ratio", type=float, default=0.25, help="share of multiple-select (default 0.25)")
    pl.add_argument("--min-per-topic", type=int, default=2)

    pv = sub.add_parser("plan-verify", help="queue blind re-solve jobs for unverified questions")
    pv.add_argument("--batch-size", type=int, default=8)
    pv.add_argument("--redo", action="store_true", help="re-verify questions that already have a verdict")

    pk = sub.add_parser("packets", help="option A: write the next packets for a Claude Code session")
    pk.add_argument("--kind", choices=["generate", "verify"], default="generate")
    pk.add_argument("--limit", type=int, default=3)

    ig = sub.add_parser("ingest", help="validate answer files in work/answers and store questions")
    ig.add_argument("--kind", choices=["generate", "verify"])

    rn = sub.add_parser("run", help="option B: work pending jobs unattended with `claude -p`")
    rn.add_argument("--kind", choices=["generate", "verify"], default="generate")
    rn.add_argument("--limit", type=int, help="max jobs this run")
    rn.add_argument("--workers", type=int, default=2, help="parallel claude processes (default 2)")
    rn.add_argument("--model", help="model alias or id passed to claude (default: your Claude Code default)")
    rn.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    rn.add_argument("--timeout", type=int, default=1200, help="seconds per call (default 1200)")
    rn.add_argument("--retry-failed", action="store_true", help="also retry failed jobs")

    up = sub.add_parser("unplan", help="delete pending jobs that were never worked")
    up.add_argument("--kind", choices=["generate", "verify"], default="generate")

    rq = sub.add_parser("requeue", help="mark failed jobs pending again")
    rq.add_argument("--kind", choices=["generate", "verify"])

    sub.add_parser("stats", help="progress and quality overview")

    sh = sub.add_parser("show", help="print random accepted questions (or one by --id)")
    sh.add_argument("-n", type=int, default=1)
    sh.add_argument("--id", type=int)
    sh.add_argument("--topic")
    sh.add_argument("--hide", action="store_true", help="don't reveal answers (quiz yourself)")

    sub.add_parser("study", help="build study.html (single-file practice app) and data/questions.json")

    ex = sub.add_parser("export", help="write accepted questions to JSONL/CSV (excludes verify failures)")
    ex.add_argument("--out")
    ex.add_argument("--format", choices=["jsonl", "csv"], default="jsonl")
    ex.add_argument("--verified-only", action="store_true")
    ex.add_argument("--all", action="store_true", help="include questions that failed verification")

    a = p.parse_args(argv)

    if a.cmd == "outline":
        from snowpro import outline
        outline.run()
    elif a.cmd == "links":
        from snowpro import links
        if a.links_cmd == "candidates":
            links.build_candidates(refresh=a.refresh)
        elif a.links_cmd == "suggest":
            links.suggest(a.topic_id, a.n)
        else:
            links.load()
    elif a.cmd == "scrape":
        from snowpro import scrape
        scrape.reparse() if a.reparse else scrape.scrape(refresh=a.refresh, delay=a.delay, limit=a.limit)
    elif a.cmd == "topics":
        from snowpro import report
        report.topics()
    elif a.cmd == "plan":
        from snowpro import jobs
        jobs.plan_generate(a.total, a.per_job, a.multi_ratio, a.min_per_topic)
    elif a.cmd == "plan-verify":
        from snowpro import jobs
        jobs.plan_verify(a.batch_size, a.redo)
    elif a.cmd == "packets":
        from snowpro import jobs
        jobs.write_packets(a.kind, a.limit)
    elif a.cmd == "ingest":
        from snowpro import ingest
        ingest.ingest_all(a.kind)
    elif a.cmd == "run":
        from snowpro import runner
        runner.run(a.kind, a.limit, a.workers, a.model, a.effort, a.timeout, a.retry_failed)
    elif a.cmd == "unplan":
        from snowpro import jobs
        jobs.unplan(a.kind)
    elif a.cmd == "requeue":
        from snowpro import jobs
        jobs.requeue_failed(a.kind)
    elif a.cmd == "stats":
        from snowpro import report
        report.stats()
    elif a.cmd == "show":
        from snowpro import report
        report.show(a.n, a.id, a.topic, a.hide)
    elif a.cmd == "study":
        from snowpro import study
        study.build()
    elif a.cmd == "export":
        from snowpro import report
        report.export(a.out, a.format, a.verified_only, a.all)


if __name__ == "__main__":
    main()
