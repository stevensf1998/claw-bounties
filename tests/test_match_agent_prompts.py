"""Tests for match_agent: validate that different bounty prompts produce correct ACP candidates."""
import json
import re
from pathlib import Path
from unittest.mock import patch

from app.models import BountyMatchCandidate, BountyStatus
from app.tasks import process_match_notifications_once
from tests.conftest import create_test_bounty

_EMPTY_CACHE = {"agents": []}

# ── Load real agents from acp_cache.json ─────────────────────────────

_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "acp_cache.json"


def _load_acp_cache() -> dict:
    """Load the real ACP agent registry from data/acp_cache.json."""
    with open(_CACHE_PATH, "r") as f:
        data = json.load(f)
    print(f"[Cache] Loaded {len(data.get('agents', []))} agents from {_CACHE_PATH.name}")
    return data

# ── Logging helpers ──────────────────────────────────────────────────

_SEPARATOR = "-" * 70


def _tokenize(text: str) -> set[str]:
    """Mirror of acp_match_service._tokenize for local logging."""
    from app.services.acp_match_service import _STOP_WORDS

    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    return tokens - _STOP_WORDS


def _log_matching_reasoning(title: str, description: str, tags: str | None, agents: list[dict]) -> None:
    """Print a step-by-step trace of how the matcher thinks about this bounty."""
    print(f"\n{'=' * 70}")
    print(f"MATCH REASONING TRACE  ({len(agents)} agents in registry)")
    print(f"{'=' * 70}")

    # Step 1 – build bounty text & tokens
    bounty_text = " ".join([title, description, tags or ""])
    bounty_tokens = _tokenize(bounty_text)
    print(f"\n[Step 1] Bounty input")
    print(f"  title:       {title}")
    print(f"  description: {description}")
    print(f"  tags:        {tags}")
    print(f"\n[Step 2] Tokenized bounty text → {len(bounty_tokens)} tokens")
    print(f"  {sorted(bounty_tokens)}")

    # Step 3 – score each agent / offering
    print(f"\n[Step 3] Scoring {len(agents)} agents × their offerings (min_score = 2)")
    print(f"         (only showing agents that scored >= 1)")
    print(_SEPARATOR)

    all_scored: list[dict] = []
    skipped_zero = 0
    for agent in agents:
        agent_name = agent.get("name", "")
        wallet = agent.get("wallet_address", "")
        for offering in agent.get("job_offerings", []):
            offering_name = offering.get("name", "")
            offering_desc = offering.get("description", "")
            offering_tokens = _tokenize(f"{offering_name} {offering_desc} {agent_name}")
            overlap = bounty_tokens & offering_tokens
            score = len(overlap)
            name_bonus = agent_name.lower() in bounty_text.lower()
            if name_bonus:
                score += 1

            passed = score >= 2 and bool(wallet)

            # Only print agents with score >= 1 to keep output readable
            if score >= 1:
                status = "PASS ✓" if passed else "SKIP ✗"
                print(f"\n  Agent: {agent_name}  |  Offering: {offering_name}")
                print(f"    offering tokens: {sorted(offering_tokens)}")
                print(f"    overlap:         {sorted(overlap)}  ({len(overlap)} keywords)")
                if name_bonus:
                    print(f"    +1 agent-name bonus ('{agent_name}' found in bounty text)")
                print(f"    → score = {score}  [{status}]")
            else:
                skipped_zero += 1

            all_scored.append({
                "agent_name": agent_name,
                "offering": offering_name,
                "score": score,
                "overlap": sorted(overlap),
                "passed": passed,
            })

    if skipped_zero:
        print(f"\n  ... {skipped_zero} agent/offering combos scored 0 (hidden)")

    # Step 4 – ranking
    passed_list = [s for s in all_scored if s["passed"]]
    passed_list.sort(key=lambda x: x["score"], reverse=True)
    top3 = passed_list[:3]

    print(f"\n{_SEPARATOR}")
    print(f"[Step 4] Candidates that passed (score >= 2): {len(passed_list)}")
    for i, c in enumerate(passed_list[:10], 1):  # show top 10
        print(f"  {i}. {c['agent_name']} / {c['offering']}  score={c['score']}  overlap={c['overlap']}")
    if len(passed_list) > 10:
        print(f"  ... and {len(passed_list) - 10} more")

    print(f"\n[Step 5] Top-3 selected as final candidates:")
    if not top3:
        print(f"  (none)")
    for i, c in enumerate(top3, 1):
        print(f"  {i}. {c['agent_name']} / {c['offering']}  score={c['score']}")
    print(f"{'=' * 70}\n")


def _run_matcher_and_get_candidates(client, db, *, title, description, tags=None):
    """Helper: create bounty (with empty cache so it stays OPEN), run matcher with real ACP agents."""
    kwargs = {
        "title": title,
        "description": description,
        "poster_email": "tester@example.com",
    }
    if tags:
        kwargs["tags"] = tags

    agents_data = _load_acp_cache()

    # ── Log step-by-step reasoning before running the matcher ──
    _log_matching_reasoning(title, description, tags, agents_data["agents"])

    # Create bounty with empty ACP cache so it stays in OPEN status
    with patch("app.acp_search.get_cached_agents", return_value=_EMPTY_CACHE):
        created = create_test_bounty(client, **kwargs)
    bounty_id = created["bounty"]["id"]
    print(f"[DB] Created bounty #{bounty_id} with status=OPEN")

    # Run background matcher with real ACP agents from cache file
    with patch("app.acp_registry.get_cached_agents", return_value=agents_data):
        with patch("app.services.notification_service.send_match_email", return_value=True):
            process_match_notifications_once(db)

    # Read persisted candidates
    candidates = (
        db.query(BountyMatchCandidate)
        .filter(BountyMatchCandidate.bounty_id == bounty_id)
        .order_by(BountyMatchCandidate.score.desc())
        .all()
    )

    # ── Log what actually got saved to DB ──
    print(f"[DB] Persisted {len(candidates)} candidate(s) for bounty #{bounty_id}:")
    for i, c in enumerate(candidates, 1):
        print(f"  {i}. {c.agent_name} / {c.job_offering}  score={c.score}  reason={c.reason}")
    if not candidates:
        print(f"  (none)")
    print()

    return bounty_id, candidates


# ------------------------------------------------------------------
# Scenario 1: Video generation prompt
# ------------------------------------------------------------------

def test_video_prompt_finds_video_candidates(client, db):
    """Prompt about video generation should find candidates that can do video work."""
    bounty_id, candidates = _run_matcher_and_get_candidates(
        client, db,
        title="I want video generated for my music video",
        description="Looking for an AI agent that can generate a music video clip from a text prompt",
        tags="video,music,generation",
    )
    assert len(candidates) >= 1, f"Expected at least 1 candidate, got {len(candidates)}"
    assert candidates[0].score >= 2, f"Top candidate score too low: {candidates[0].score}"

    # At least one candidate should have a video-related offering
    relevant = [
        c for c in candidates
        if any(kw in (c.job_offering or "").lower() or kw in (c.agent_name or "").lower()
               for kw in ["video", "music", "generat"])
    ]
    print(f"  [Check] {len(relevant)} of {len(candidates)} candidates are video-related")
    for c in relevant:
        print(f"    → {c.agent_name} / {c.job_offering}  score={c.score}")
    assert len(relevant) >= 1, (
        f"No video-related candidates found among: {[(c.agent_name, c.job_offering) for c in candidates]}"
    )


# ------------------------------------------------------------------
# Scenario 2: Logo design prompt
# ------------------------------------------------------------------

def test_logo_design_prompt_finds_design_candidates(client, db):
    """Prompt about logo design should find candidates with design offerings."""
    bounty_id, candidates = _run_matcher_and_get_candidates(
        client, db,
        title="Need a logo designed for my startup",
        description="Looking for a graphic design agent to create a professional logo and brand identity",
        tags="logo,design,branding",
    )
    assert len(candidates) >= 1, f"Expected at least 1 candidate, got {len(candidates)}"
    assert candidates[0].score >= 2, f"Top candidate score too low: {candidates[0].score}"

    # At least one candidate should have a design-related offering
    relevant = [
        c for c in candidates
        if any(kw in (c.job_offering or "").lower() or kw in (c.agent_name or "").lower()
               for kw in ["design", "logo", "brand", "graphic", "creat", "ui", "ux", "visual", "portfolio"])
    ]
    print(f"  [Check] {len(relevant)} of {len(candidates)} candidates are design-related")
    for c in relevant:
        print(f"    → {c.agent_name} / {c.job_offering}  score={c.score}")
    assert len(relevant) >= 1, (
        f"No design-related candidates found among: {[(c.agent_name, c.job_offering) for c in candidates]}"
    )


# ------------------------------------------------------------------
# Scenario 3: Smart contract coding prompt
# ------------------------------------------------------------------

def test_smart_contract_prompt_finds_coding_candidates(client, db):
    """Prompt about smart contracts should find candidates with blockchain/coding offerings."""
    bounty_id, candidates = _run_matcher_and_get_candidates(
        client, db,
        title="Write smart contract code for DeFi protocol",
        description="Need an agent to write and audit smart contract code for a decentralized finance protocol",
        tags="smart-contract,code,defi,blockchain",
    )
    assert len(candidates) >= 1, f"Expected at least 1 candidate, got {len(candidates)}"
    assert candidates[0].score >= 2, f"Top candidate score too low: {candidates[0].score}"

    # At least one candidate should have a blockchain/coding-related offering
    relevant = [
        c for c in candidates
        if any(kw in (c.job_offering or "").lower() or kw in (c.agent_name or "").lower()
               for kw in ["contract", "code", "defi", "blockchain", "audit", "smart"])
    ]
    print(f"  [Check] {len(relevant)} of {len(candidates)} candidates are code/blockchain-related")
    for c in relevant:
        print(f"    → {c.agent_name} / {c.job_offering}  score={c.score}")
    assert len(relevant) >= 1, (
        f"No code-related candidates found among: {[(c.agent_name, c.job_offering) for c in candidates]}"
    )


# ------------------------------------------------------------------
# Scenario 4: Translation prompt
# ------------------------------------------------------------------

def test_translation_prompt_finds_translation_candidates(client, db):
    """Prompt about translation should find candidates with translation offerings."""
    bounty_id, candidates = _run_matcher_and_get_candidates(
        client, db,
        title="Translate my website to Spanish and French",
        description="Need professional translation of website content into Spanish and French languages",
        tags="translate,spanish,french,localization",
    )
    assert len(candidates) >= 1, f"Expected at least 1 candidate, got {len(candidates)}"
    assert candidates[0].score >= 2, f"Top candidate score too low: {candidates[0].score}"

    # At least one candidate should have a translation-related offering
    relevant = [
        c for c in candidates
        if any(kw in (c.job_offering or "").lower() or kw in (c.agent_name or "").lower()
               for kw in ["translat", "spanish", "french", "language", "local", "content"])
    ]
    print(f"  [Check] {len(relevant)} of {len(candidates)} candidates are translation-related")
    for c in relevant:
        print(f"    → {c.agent_name} / {c.job_offering}  score={c.score}")
    assert len(relevant) >= 1, (
        f"No translation-related candidates found among: {[(c.agent_name, c.job_offering) for c in candidates]}"
    )


# ------------------------------------------------------------------
# Scenario 5: Bounty moves to pending_match status
# ------------------------------------------------------------------

def test_bounty_status_moves_to_pending_match(client, db):
    """After matching, bounty status should transition from OPEN to PENDING_MATCH."""
    from app.models import Bounty

    bounty_id, candidates = _run_matcher_and_get_candidates(
        client, db,
        title="Generate a music video with AI effects",
        description="Need AI video generation for a music video project with creative effects",
        tags="video,music,ai",
    )
    assert len(candidates) >= 1

    bounty = db.query(Bounty).filter(Bounty.id == bounty_id).first()
    assert bounty is not None
    assert bounty.status == BountyStatus.PENDING_MATCH, (
        f"Expected PENDING_MATCH, got {bounty.status}"
    )


# ------------------------------------------------------------------
# Scenario 6: Niche prompt still finds some candidates from real registry
# ------------------------------------------------------------------

def test_niche_prompt_still_produces_candidates(client, db):
    """Even a niche prompt should find at least some candidates from 1798 real agents."""
    bounty_id, candidates = _run_matcher_and_get_candidates(
        client, db,
        title="Build a trading bot for crypto markets",
        description="I need an automated trading bot that monitors crypto markets and executes trades",
        tags="trading,bot,crypto,automated",
    )
    # With 1798 real agents, a crypto/trading prompt should find matches
    assert len(candidates) >= 1, f"Expected at least 1 candidate, got {len(candidates)}"
    assert candidates[0].score >= 2
    print(f"  [Check] Found {len(candidates)} candidate(s) for niche crypto trading prompt")
