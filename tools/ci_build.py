#!/usr/bin/env python3
"""Trigger/reuse a PocketWin GitHub Actions run, print the job log tail, download an artifact.

Usage:
  python tools/ci_build.py --workflow build-ipa.yml \
      --artifact PocketWin-unsigned-ipa --out artifacts/PocketWin-unsigned.ipa
  python tools/ci_build.py --workflow build-win-shell.yml \
      --artifact pocketwin-windows-builder --out artifacts/win-shell.zip --no-dispatch

Token comes from .env in the repo root (single line, ghp_...).
"""
import argparse
import io
import json
import os
import pathlib
import sys
import time
import urllib.request
import zipfile

REPO = "MotefiBranch/pocketwin-ios"
API = "https://api.github.com"


def token() -> str:
    env = os.environ.get("GH_TOKEN")
    if env:
        return env.strip()
    path = pathlib.Path(__file__).resolve().parent.parent / ".env"
    return path.read_text(encoding="utf-8").strip()


TOKEN = token()


class _NoAuthRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub artifact URLs 302 to signed blob storage that rejects any Authorization header."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.remove_header("Authorization")
            new.unredirected_hdrs.pop("Authorization", None)
            new.headers.pop("Authorization", None)
        return new


def api(path: str, method: str = "GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        API + path,
        method=method,
        data=data,
        headers={
            "Authorization": f"token {TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "pocketwin-tools",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = resp.read()
    return json.loads(body) if body else {}


def latest_run(workflow: str):
    runs = api(f"/repos/{REPO}/actions/workflows/{workflow}/runs?per_page=1")["workflow_runs"]
    return runs[0] if runs else None


def wait_for(run_id: int, timeout: int = 45 * 60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = api(f"/repos/{REPO}/actions/runs/{run_id}")
        if run["status"] == "completed":
            return run
        print(f"  {run['status']} ...", flush=True)
        time.sleep(20)
    raise TimeoutError(f"run {run_id} did not finish in {timeout}s")


def print_log_tail(run_id: int, lines: int = 60) -> None:
    jobs = api(f"/repos/{REPO}/actions/runs/{run_id}/jobs?per_page=20")["jobs"]
    for job in jobs:
        if job.get("conclusion") != "success":
            continue
        req = urllib.request.Request(
            f"{API}/repos/{REPO}/actions/jobs/{job['id']}/logs",
            headers={"Authorization": f"token {TOKEN}", "User-Agent": "pocketwin-tools"},
        )
        try:
            opener = urllib.request.build_opener(_NoAuthRedirect())
            with opener.open(req, timeout=120) as resp:
                text = resp.read().decode("utf-8", "replace")
        except Exception as exc:  # logs can 404 while still uploading
            print(f"[{job['name']}] log unavailable: {exc}")
            continue
        tail = "\n".join(text.splitlines()[-lines:])
        print(f"--- {job['name']} (last {lines} lines) ---")
        print(tail)


def download_artifact(run_id: int, name: str, out: str) -> pathlib.Path:
    arts = api(f"/repos/{REPO}/actions/runs/{run_id}/artifacts")["artifacts"]
    match = [a for a in arts if a["name"] == name]
    if not match:
        raise RuntimeError(f"artifact '{name}' not found; have: {[a['name'] for a in arts]}")
    art = match[0]
    req = urllib.request.Request(
        f"{API}/repos/{REPO}/actions/artifacts/{art['id']}/zip",
        headers={"Authorization": f"token {TOKEN}", "User-Agent": "pocketwin-tools"},
    )
    opener = urllib.request.build_opener(_NoAuthRedirect())
    with opener.open(req, timeout=600) as resp:
        blob = resp.read()
    outer = zipfile.ZipFile(io.BytesIO(blob))
    target = pathlib.Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    members = outer.namelist()
    if len(members) == 1:
        target.write_bytes(outer.read(members[0]))
    else:  # multi-file artifact (e.g. the windows builder) -> keep as zip
        target.write_bytes(blob)
    print(f"wrote {target} ({target.stat().st_size} bytes)")
    return target


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workflow", default="build-ipa.yml")
    ap.add_argument("--artifact", default="PocketWin-unsigned-ipa")
    ap.add_argument("--out", default="artifacts/PocketWin-unsigned.ipa")
    ap.add_argument("--no-dispatch", action="store_true", help="reuse latest run, do not trigger")
    ap.add_argument("--logs", action="store_true", default=True)
    args = ap.parse_args()

    if not args.no_dispatch:
        api(f"/repos/{REPO}/actions/workflows/{args.workflow}/dispatches", "POST", {"ref": "main"})
        time.sleep(10)
        print("dispatch sent")

    run = latest_run(args.workflow)
    if run is None:
        print("no runs found", file=sys.stderr)
        return 1
    print(f"run {run['id']}: {run['html_url']}")
    final = wait_for(run["id"])
    if args.logs:
        print_log_tail(run["id"])
    if final["conclusion"] != "success":
        print(f"CI FAILED: {final['conclusion']} {final['html_url']}", file=sys.stderr)
        return 2
    download_artifact(run["id"], args.artifact, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
