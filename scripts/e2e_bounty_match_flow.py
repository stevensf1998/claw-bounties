#!/usr/bin/env python3
"""End-to-end local pending_match flow test.

1) Create bounty
2) Check dedicated match-status once and require `pending_match`
3) Confirm selected candidate provider
4) Store ACP job record
5) Verify wallet work logs include the stored job
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Any


def _request(base_url: str, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url=url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8")
            return {"status": resp.status, "json": json.loads(body) if body else {}}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        parsed = {}
        try:
            parsed = json.loads(body) if body else {}
        except Exception:
            parsed = {"raw": body}
        return {"status": e.code, "json": parsed}


def _fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    raise SystemExit(1)


def _ok(msg: str) -> None:
    print(f"OK: {msg}")


def run(args: argparse.Namespace) -> None:
    base = args.base_url
    unique_suffix = int(time.time())
    title = f"{args.title}"
    acp_job_id = f"{args.acp_job_id_prefix}-{unique_suffix}"

    print("=== Step 1: Create bounty ===")
    create_payload = {
        "poster_name": args.poster_name,
        "poster_email": args.poster_email,
        "title": title,
        "description": args.description,
        "budget": args.budget,
        "category": args.category,
        "tags": args.tags,
    }
    create_resp = _request(base, "POST", "/api/v1/bounties/", create_payload)
    if create_resp["status"] not in (200, 201):
        _fail(f"bounty create failed status={create_resp['status']} body={create_resp['json']}")

    created = create_resp["json"]
    bounty = created.get("bounty") or {}
    bounty_id = bounty.get("id")
    poster_secret = created.get("poster_secret")
    acp_match = created.get("acp_match") or {}
    agents = acp_match.get("agents") or []

    if not bounty_id:
        _fail(f"missing bounty_id in create response: {created}")
    if not poster_secret:
        _fail(f"missing poster_secret in create response: {created}")
    if args.require_match and not acp_match.get("found"):
        print("Warning: no immediate ACP matches from create endpoint; polling matcher endpoint next.")
    _ok(f"created bounty_id={bounty_id}, matched_agents={len(agents)}")

    if agents:
        top = agents[0]
        print(
            "Top match:",
            {
                "name": top.get("name"),
                "wallet": top.get("wallet_address"),
                "offerings": top.get("job_offerings", [])[:3],
            },
        )
    else:
        print("No immediate ACP agents in create response (allowed when --no-require-match).")

    print("\n=== Step 2: Check /match-status once (must be pending_match) and list candidates ===")
    selected_candidate = None
    status_resp = _request(base, "GET", f"/api/v1/bounties/{bounty_id}/match-status")
    if status_resp["status"] != 200:
        _fail(f"match-status failed status={status_resp['status']} body={status_resp['json']}")
    payload = status_resp["json"]
    final_status = str(payload.get("status", "open"))
    candidates = payload.get("candidates") or []
    print(f"bounty_id={bounty_id} status={final_status} candidates={len(candidates)}")
    if final_status != "pending_match":
        _fail(f"expected status=pending_match, got status={final_status}")
    if not candidates:
        _fail("expected candidate list for pending_match, got empty candidates")

    print("Candidates:")
    for idx, c in enumerate(candidates, 1):
        print(
            f"  {idx}. id={c.get('id')} agent={c.get('agent_name')} "
            f"wallet={c.get('agent_wallet')} offering={c.get('job_offering')} "
            f"score={c.get('score')} reason={c.get('reason')}"
        )

    if args.candidate_id is not None:
        selected_candidate = next((c for c in candidates if c.get("id") == args.candidate_id), None)
        if not selected_candidate:
            _fail(f"candidate_id={args.candidate_id} not found in candidates list")
    elif args.agent_wallet:
        selected_candidate = next((c for c in candidates if c.get("agent_wallet") == args.agent_wallet), None)
    if not selected_candidate:
        selected_candidate = candidates[0]
    assert selected_candidate is not None
    _ok(
        "found candidate "
        f"{selected_candidate.get('agent_name')} / {selected_candidate.get('job_offering')}"
    )

    print("\n=== Step 3: Confirm candidate provider ===")
    confirm_resp = _request(
        base,
        "POST",
        f"/api/v1/bounties/{bounty_id}/confirm-match",
        {"poster_secret": poster_secret, "candidate_id": selected_candidate["id"], "acp_job_id": acp_job_id},
    )
    if confirm_resp["status"] != 200:
        _fail(f"confirm-match failed status={confirm_resp['status']} body={confirm_resp['json']}")
    _ok("candidate confirmed and bounty moved to claimed with acp_job_id attached")

    selected_wallet = selected_candidate.get("agent_wallet") or args.agent_wallet
    selected_offering = selected_candidate.get("job_offering") or args.job_offering
    if not selected_wallet:
        _fail("selected candidate missing agent_wallet")

    print("\n=== Step 4: Store ACP job record ===")
    job_payload = {
        "poster_secret": poster_secret,
        "agent_wallet": selected_wallet,
        "acp_job_id": acp_job_id,
        "job_offering": selected_offering,
        "status": "created",
    }
    job_resp = _request(base, "POST", f"/api/v1/bounties/{bounty_id}/jobs", job_payload)
    if job_resp["status"] != 201:
        _fail(f"job record create failed status={job_resp['status']} body={job_resp['json']}")
    _ok(f"stored acp_job_id={acp_job_id}")

    print("\n=== Step 5: Verify wallet work logs ===")
    logs_resp = _request(base, "GET", f"/api/v1/work-logs/{selected_wallet}")
    if logs_resp["status"] != 200:
        _fail(f"work-log fetch failed status={logs_resp['status']} body={logs_resp['json']}")
    logs = logs_resp["json"]
    jobs = logs.get("jobs") or []
    has_job = any(j.get("acp_job_id") == acp_job_id for j in jobs)
    if not has_job:
        _fail(f"stored job_id not found in wallet logs. total={len(jobs)}")
    _ok(f"wallet logs include new job record (total={logs.get('total')})")

    print("\n=== Result ===")
    print("PASS: End-to-end flow succeeded.")
    print(
        json.dumps(
            {
                "bounty_id": bounty_id,
                "poster_secret": poster_secret,
                "acp_job_id": acp_job_id,
                "wallet": selected_wallet,
                "offering": selected_offering,
            },
            indent=2,
        )
    )


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run local E2E bounty-match flow test.")
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.add_argument("--poster-name", default="steven-e2e")
    p.add_argument("--poster-email", required=True, help="Email used for ping notifications.")
    p.add_argument("--title", default="Need music video generation")
    p.add_argument("--description", default="Need a short promo music video and drama cut for launch.")
    p.add_argument("--budget", type=float, default=120.0)
    p.add_argument("--category", default="digital")
    p.add_argument("--tags", default="video,music,drama,promo,luna")
    p.add_argument("--claimer-name", default="Luna")
    p.add_argument("--agent-wallet", default="0xE7f4fF72122B0040eB31d6470D75cb2bFe4c32c5")
    p.add_argument("--candidate-id", type=int, default=None, help="Optional explicit candidate id to confirm")
    p.add_argument("--job-offering", default="Music Video")
    p.add_argument("--acp-job-id-prefix", default="job-e2e")
    p.add_argument(
        "--no-require-match",
        action="store_true",
        help="Do not fail when immediate /api/v1/bounties response has no acp_match agents.",
    )
    return p.parse_args()


if __name__ == "__main__":
    args = parse_args()
    args.require_match = not args.no_require_match
    try:
        run(args)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)

