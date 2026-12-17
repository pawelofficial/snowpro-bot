"""Option B: work packets unattended by driving the Claude Code CLI (`claude -p`).

Each job = one `claude -p` call: rules + packet on stdin, the answer shape
enforced with --json-schema, no tools, no session saved. It runs on your Claude
Code login (subscription limits), not on API billing. Jobs of the same topic run
one after another, so each packet sees the questions the previous one produced.
Hitting a usage limit stops the run; the remaining jobs stay pending.
"""

import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from snowpro import db
from snowpro.ingest import describe, ingest_job
from snowpro.jobs import SCHEMAS, answer_path, pending_jobs, rules_text, write_packet, write_rules_files

LIMIT_RE = re.compile(r"usage limit|rate.?limit|limit reached|reached your|quota|credit balance|"
                      r"\b429\b|out of (extra )?usage|hit your .{0,20}limit|limit · resets", re.I)


@dataclass
class CallResult:
    data: dict | None
    error: str | None
    limit_hit: bool = False
    cost_usd: float | None = None
    seconds: float = 0.0


def call_claude(exe: str, prompt: str, schema: dict, model: str | None, effort: str | None,
                timeout: int, cwd: str) -> CallResult:
    args = [exe, "-p", "--output-format", "json", "--tools", "", "--safe-mode",
            "--no-session-persistence", "--json-schema", json.dumps(schema)]
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    start = time.monotonic()
    try:
        proc = subprocess.run(args, input=prompt, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, cwd=cwd)
    except subprocess.TimeoutExpired:
        return CallResult(None, f"timed out after {timeout}s", seconds=time.monotonic() - start)
    seconds = time.monotonic() - start

    out = proc.stdout.strip()
    try:
        result = json.loads(out[out.index("{"):]) if "{" in out else {}
    except json.JSONDecodeError:
        result = {}
    error_text = ""
    if proc.returncode != 0 or result.get("is_error") or result.get("subtype", "success") != "success":
        error_text = " | ".join(filter(None, [str(result.get("result") or ""), proc.stderr.strip()[-500:],
                                              f"exit {proc.returncode}" if proc.returncode else ""]))
        return CallResult(None, error_text or "claude -p failed without a message",
                          limit_hit=bool(LIMIT_RE.search(error_text)), seconds=seconds)

    data = result.get("structured_output")
    if data is None:  # fall back to parsing the text result
        text = str(result.get("result", ""))
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return CallResult(None, "no structured output in claude -p result", seconds=seconds)
    return CallResult(data, None, cost_usd=result.get("total_cost_usd"), seconds=seconds)


def run(kind: str = "generate", limit: int | None = None, workers: int = 2, model: str | None = None,
        effort: str | None = None, timeout: int = 1200, retry_failed: bool = False) -> None:
    exe = shutil.which("claude")
    if not exe:
        raise SystemExit("`claude` (Claude Code CLI) not found on PATH.")
    write_rules_files()
    rules = rules_text(kind)
    schema = SCHEMAS[kind]

    with db.connect() as conn:
        jobs = pending_jobs(conn, kind, limit, include_failed=retry_failed)
    if not jobs:
        print(f"No pending {kind} jobs. Create some with `snowpro plan` / `snowpro plan-verify`.")
        return

    groups: dict[str, list] = {}
    for j in jobs:  # same-topic generate jobs run sequentially; verify jobs are independent
        key = j["topic_id"] if kind == "generate" else str(j["job_id"])
        groups.setdefault(key, []).append(j)
    print(f"Running {len(jobs)} {kind} jobs in {len(groups)} groups with {workers} parallel "
          f"claude -p workers{f' (model {model})' if model else ''}. Ctrl+C stops after current calls.")

    stop = threading.Event()
    lock = threading.Lock()
    stats = {"done": 0, "failed": 0, "accepted": 0, "cost": 0.0, "consecutive_failures": 0}
    workdir = tempfile.mkdtemp(prefix="snowpro-claude-")  # neutral cwd: no project CLAUDE.md, no repo

    def work(group: list) -> None:
        conn = db.connect()
        try:
            for job in group:
                if stop.is_set():
                    return
                job = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job["job_id"],)).fetchone()
                if job["status"] not in ("pending", "failed"):
                    continue
                _, packet = write_packet(conn, job)
                conn.commit()
                res = call_claude(exe, f"{rules}\n\n---\n\n{packet}", schema, model, effort, timeout, workdir)
                if res.data is not None:
                    answer_path(job["job_id"]).write_text(json.dumps(res.data, indent=2, ensure_ascii=False),
                                                          encoding="utf-8", newline="\n")
                    conn.execute("UPDATE jobs SET runner='claude-cli', cost_usd=? WHERE job_id=?",
                                 (res.cost_usd, job["job_id"]))
                    # Re-read: write_packet stored the packet's context_urls in the payload.
                    job = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job["job_id"],)).fetchone()
                    counts = ingest_job(conn, job)
                    with lock:
                        stats["done"] += 1
                        stats["accepted"] += counts.get("accepted", 0)
                        stats["cost"] += res.cost_usd or 0
                        stats["consecutive_failures"] = 0
                        print(f"[{res.seconds:5.0f}s] {describe(job, counts)}", flush=True)
                    continue
                if res.limit_hit:
                    with lock:
                        print(f"Usage/rate limit hit, stopping: {res.error[:300]}", flush=True)
                    stop.set()
                    return
                conn.execute("UPDATE jobs SET status='failed', error=?, runner='claude-cli', updated_at=? "
                             "WHERE job_id=?", (res.error[:2000], db.now(), job["job_id"]))
                conn.commit()
                with lock:
                    stats["failed"] += 1
                    stats["consecutive_failures"] += 1
                    print(f"job-{job['job_id']:05d} FAILED: {res.error[:300]}", flush=True)
                    if stats["consecutive_failures"] >= 3:
                        print("3 failures in a row, stopping (fix the cause, then `snowpro requeue`).")
                        stop.set()
                        return
        finally:
            conn.close()

    pool = ThreadPoolExecutor(max_workers=workers)
    futures = [pool.submit(work, g) for g in groups.values()]
    try:
        for f in futures:
            f.result()
    except KeyboardInterrupt:
        stop.set()
        print("\nStopping after the calls in flight finish ...")
        pool.shutdown(wait=True, cancel_futures=True)
    finally:
        pool.shutdown(wait=True)
        shutil.rmtree(workdir, ignore_errors=True)
    msg = f"Finished: {stats['done']} jobs done, {stats['failed']} failed"
    if kind == "generate":
        msg += f", {stats['accepted']} questions accepted"
    if stats["cost"]:
        msg += f" (claude -p reported ${stats['cost']:.2f} notional cost; subscription usage isn't billed per call)"
    print(msg)
