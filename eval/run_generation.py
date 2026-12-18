"""Generate a report on a deployment (staging) and score it.

Fresh run (upload the data room, read, Stage 2, compile):
    python -m eval.run_generation --base $STAGING_URL --zip <dataroom.zip> --company "CARI Health" --label baseline

Re-draft only some parts of an existing job (after a drafting change):
    python -m eval.run_generation --base $STAGING_URL --job <id> --sections financial_1,financial_2 --label calc

Re-run all of Stage 2 on an existing job (after a key-facts/ledger change):
    python -m eval.run_generation --base $STAGING_URL --job <id> --restart --label ledger

Each run saves report.docx, cost_report.json and run.json under
eval/results/runs/<timestamp>-<label>/ and then scores the report
(eval/score_report.py) unless --no-score. Never deletes the job: re-drafts
reuse it, so reading is paid once.
"""
import argparse
import datetime as dt
import json
import pathlib
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[1]
POLL = 15


class Api:
    def __init__(self, base: str):
        self.c = httpx.Client(base_url=base.rstrip("/"), timeout=httpx.Timeout(600, connect=30))

    def req(self, method, path, **kw):
        r = self.c.request(method, path, **kw)
        if r.status_code >= 400:
            raise SystemExit(f"{method} {path} -> HTTP {r.status_code}: {r.text[:800]}")
        return r


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def wait(api: Api, job: str, stage: int, what: str, timeout_min: int = 120) -> None:
    t0 = time.time()
    last = None
    while True:
        try:
            r = api.c.get(f"/jobs/{job}/tasks")
            r.raise_for_status()
            tasks = r.json()
        except (httpx.HTTPError, ValueError) as exc:  # transient proxy/network errors: keep polling
            log(f"{what}: poll failed ({str(exc)[:80]}); retrying")
            time.sleep(POLL)
            continue
        rows = [t for t in tasks if t["stage"] == stage]
        done = sum(t["status"] == "completed" for t in rows)
        failed = [t["task_key"] for t in rows if t["status"] == "failed"]
        state = (done, len(rows), len(failed))
        if state != last:
            log(f"{what}: {done}/{len(rows)} done" + (f", failed {failed}" if failed else ""))
            last = state
        if failed:
            raise SystemExit(f"{what}: tasks failed: {failed}")
        if rows and done == len(rows):
            log(f"{what} done in {(time.time() - t0) / 60:.1f} min")
            return
        if time.time() - t0 > timeout_min * 60:
            raise SystemExit(f"{what}: timed out")
        time.sleep(POLL)


def coverage(api: Api, job: str, out: pathlib.Path) -> dict:
    """Pages in, pages extracted, pages read by the fact-card model, per
    file and in total; files below 100% are listed with the reason."""
    files = api.req("GET", f"/jobs/{job}").json().get("dataroom_files") or []
    tot = {"files": len(files), "pages": 0, "extracted": 0, "read": 0}
    short = []
    for f in files:
        pages, ext, read = f.get("page_count") or 0, f.get("pages_extracted") or 0, f.get("pages_read")
        tot["pages"] += pages
        tot["extracted"] += ext
        tot["read"] += read if read is not None else 0
        reason = []
        if f.get("digest_status") in (None, "unreadable") or pages == 0:
            reason.append(f.get("extraction_note") or f"not read ({f.get('digest_status')})")
        if ext < pages:
            reason.append(f"{ext}/{pages} pages extracted")
        if read is not None and read < ext:
            reason.append(f"{read}/{ext} pages read by the fact-card model"
                          + (" (routine file: key pages)" if f.get("read_mode") == "sample" else ""))
        if reason:
            short.append({"file": f["original_filename"], "why": "; ".join(reason)})
    doc = {**tot, "below_100": short}
    (out / "coverage.json").write_text(json.dumps(doc, indent=1))
    log(f"coverage: {tot['files']} files, {tot['pages']} pages, {tot['extracted']} extracted, "
        f"{tot['read']} read by the fact-card model; {len(short)} file(s) below 100%")
    for s in short[:25]:
        log(f"  - {s['file'][:70]}: {s['why']}")
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="deployment URL (staging)")
    ap.add_argument("--zip", help="data room zip, for a fresh job")
    ap.add_argument("--company", default="CARI Health")
    ap.add_argument("--job", help="existing job id to reuse")
    ap.add_argument("--sections", help="comma-separated drafting task keys to re-draft")
    ap.add_argument("--restart", action="store_true", help="re-run all of Stage 2 on --job")
    ap.add_argument("--reread", action="store_true",
                    help="with --restart: first re-read files whose reading has improved (legacy formats, long docs)")
    ap.add_argument("--update", choices=["auto", "on", "off"], default="auto",
                    help="with --restart: update mode (app/update_mode.py). auto = on when documents were uploaded "
                         "after the current draft; on = keep the current report as the previous version")
    ap.add_argument("--label", default="run")
    ap.add_argument("--no-score", action="store_true")
    ap.add_argument("--judge-runs", type=int, default=1)
    a = ap.parse_args(argv)

    api = Api(a.base)
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = ROOT / "eval/results/runs" / f"{ts}-{a.label}"
    out.mkdir(parents=True, exist_ok=True)

    if a.job:
        job = a.job
        if a.sections:
            keys = [k.strip() for k in a.sections.split(",") if k.strip()]
            r = api.req("POST", f"/jobs/{job}/redraft", json={"task_keys": keys}).json()
            log(f"re-drafting {r['task_keys']}")
        elif a.restart:
            params = (["reread=true"] if a.reread else []) + \
                ([f"update={'true' if a.update == 'on' else 'false'}"] if a.update != "auto" else [])
            api.req("POST", f"/jobs/{job}/stage2/restart" + ("?" + "&".join(params) if params else ""))
            log("Stage 2 restarted" + (" (re-reading improved files first)" if a.reread else "")
                + (f" (update mode {a.update})" if a.update != "auto" else ""))
            if a.reread:
                wait(api, job, 1, "re-reading", timeout_min=180)
        elif not [t for t in api.req("GET", f"/jobs/{job}/tasks").json() if t["stage"] == 2]:
            # resume a fresh job whose reading is still running
            wait(api, job, 1, "reading", timeout_min=180)
            api.req("POST", f"/jobs/{job}/stage2")
    else:
        if not a.zip:
            raise SystemExit("--zip is required for a fresh job")
        job = api.req("POST", "/jobs", json={"company_name": a.company}).json()["id"]
        log(f"job {job}; uploading {pathlib.Path(a.zip).stat().st_size / 1e6:.0f} MB")
        with open(a.zip, "rb") as f:
            r = api.c.post(f"/jobs/{job}/dataroom", files=[("files", (pathlib.Path(a.zip).name, f, "application/zip"))])
        if r.status_code in (502, 503, 504):
            # The proxy gave up waiting; the server keeps unpacking the zip
            # and queues the reading tasks. Carry on polling.
            log(f"upload response HTTP {r.status_code} (proxy timeout); polling the job")
        elif r.status_code >= 400:
            raise SystemExit(f"upload -> HTTP {r.status_code}: {r.text[:800]}")
        wait(api, job, 1, "reading", timeout_min=180)
        api.req("POST", f"/jobs/{job}/stage2")

    (out / "run.json").write_text(json.dumps({"job": job, "base": a.base, "label": a.label, "sections": a.sections,
                                              "restart": a.restart, "started": ts}, indent=1))
    wait(api, job, 2, "stage 2")
    api.req("POST", f"/jobs/{job}/stage3")
    wait(api, job, 3, "stage 3 compile")

    (out / "report.docx").write_bytes(api.req("GET", f"/jobs/{job}/draft.docx").content)
    cost = api.req("GET", f"/jobs/{job}/cost_report.json").json()
    (out / "cost_report.json").write_text(json.dumps(cost, indent=1))
    for name, path in (("verification_log.json", f"/jobs/{job}/verification-log"),
                       ("consistency_report.json", f"/jobs/{job}/consistency-report")):
        r = api.c.get(path)
        if r.status_code == 200:
            (out / name).write_text(r.text, encoding="utf-8")
            if name == "consistency_report.json":
                c = r.json()
                g = c.get("gate") or {}
                log(f"consistency: {c.get('conflicts_found', 0)} conflicts, {c.get('sentences_fixed', 0)} sentences "
                    f"fixed, {len(c.get('unresolved') or [])} unresolved; gate {g.get('status', '?')}"
                    + (f" ({len(g.get('unresolved_required') or [])} on required metrics)" if g.get("status") == "fail" else ""))
    coverage(api, job, out)
    log(f"report cost so far ${cost.get('report_total_usd', 0):.2f}; saved to {out}")
    for stage, v in (cost.get("by_stage") or {}).items():
        log(f"  {stage:18} ${v['cost_usd']:.3f} ({v['calls']} calls)")

    if not a.no_score:
        from eval import score_report
        score_report.main([str(out / "report.docx"), "--company", a.company, "--label", a.label,
                           "--runs", str(a.judge_runs)])
    print(f"job {job}")


if __name__ == "__main__":
    sys.exit(main())
