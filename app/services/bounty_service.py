"""Shared business logic for bounty operations."""
import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
from sqlalchemy import desc
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.constants import (
    BOUNTY_EXPIRY_DAYS,
    WEBHOOK_MAX_RETRIES,
    WEBHOOK_RETRY_BASE_DELAY,
    WEBHOOK_TIMEOUT_SECONDS,
)
from app.models import AcpJobRecord, Bounty, BountyMatchCandidate, BountyStatus, generate_secret
from app.schemas import ACPAgent, ACPJobOffering, ACPSearchResult
from app.utils import sanitize_text, validate_callback_url

logger = logging.getLogger(__name__)

# --------------- Webhook helpers ---------------


def _sign_payload(payload: dict[str, Any]) -> str:
    """Compute HMAC-SHA256 signature for a webhook payload.

    Args:
        payload: The JSON-serializable payload dict.

    Returns:
        Hex-encoded HMAC-SHA256 signature, or empty string if no secret configured.
    """
    secret = os.getenv("WEBHOOK_HMAC_SECRET", "")
    if not secret:
        return ""
    body = json.dumps(payload, sort_keys=True, default=str)
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


async def send_bounty_webhook(
    callback_url: str,
    event: str,
    bounty_data: dict[str, Any],
) -> None:
    """Send webhook notification for bounty events with retry and HMAC signature.

    Args:
        callback_url: The URL to POST the webhook to.
        event: Event type string (e.g., 'bounty.claimed').
        bounty_data: Bounty data dict to include in the payload.
    """
    if not callback_url:
        return
    if not validate_callback_url(callback_url):
        logger.warning("Blocked webhook to invalid/private URL: %s", callback_url)
        return

    import asyncio

    payload = {
        "event": event,
        "bounty": bounty_data,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    headers: dict[str, str] = {"Content-Type": "application/json"}
    signature = _sign_payload(payload)
    if signature:
        headers["X-ClawBounty-Signature"] = f"sha256={signature}"

    for attempt in range(WEBHOOK_MAX_RETRIES):
        try:
            async with httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
                response = await client.post(callback_url, json=payload, headers=headers)
                logger.info("Webhook sent (%s) to %s: %s", event, callback_url, response.status_code)
                return
        except Exception as e:
            delay = WEBHOOK_RETRY_BASE_DELAY * (2 ** attempt)
            logger.warning(
                f"Webhook attempt {attempt + 1}/{WEBHOOK_MAX_RETRIES} failed for {callback_url}: {e}. "
                f"{'Retrying in ' + str(delay) + 's' if attempt < WEBHOOK_MAX_RETRIES - 1 else 'Giving up (dead letter).'}"
            )
            if attempt < WEBHOOK_MAX_RETRIES - 1:
                await asyncio.sleep(delay)

    logger.error("Webhook DEAD LETTER: event=%s url=%s payload=%s", event, callback_url, json.dumps(bounty_data, default=str))


# --------------- ACP search ---------------


async def search_acp_registry(query: str) -> ACPSearchResult:
    """Search ACP registry using the in-memory cache.

    Args:
        query: Search query string.

    Returns:
        ACPSearchResult with matching agents.
    """
    try:
        from app.acp_registry import search_agents

        print(query)
        results = search_agents(query)
        print(results)
        if not results:
            return ACPSearchResult(found=False, agents=[], message="No matching services found on ACP")

        agents = [
            ACPAgent(
                wallet_address=a.get("wallet_address", ""),
                name=a.get("name", "Unknown"),
                description=a.get("description", ""),
                job_offerings=[
                    ACPJobOffering(
                        name=j.get("name", ""),
                        description=j.get("description", ""),
                        requirementSchema=(
                            j.get("requirementSchema")
                            or j.get("requirement_schema")
                            or j.get("inputSchema")
                            or j.get("input_schema")
                            or j.get("schema")
                        ),
                        price=j.get("price"),
                        price_type=j.get("price_type"),
                    )
                    for j in a.get("job_offerings", [])
                ],
            )
            for a in results
        ]
        return ACPSearchResult(
            found=True, agents=agents, message=f"Found {len(agents)} matching service(s) on ACP"
        )
    except Exception as e:
        return ACPSearchResult(found=False, agents=[], message=f"ACP search error: {str(e)}")


# --------------- Sitemap invalidation ---------------


def _invalidate_sitemap() -> None:
    """Invalidate the sitemap cache so it gets rebuilt on next request."""
    try:
        from app.routers.misc import set_sitemap_cache
        set_sitemap_cache(None)
    except Exception:
        pass


# --------------- Bounty CRUD ---------------


def create_bounty(
    db: Session,
    *,
    poster_name: str,
    poster_email: Optional[str] = None,
    title: str,
    description: str,
    budget: float,
    category: str = "digital",
    requirements: Optional[str] = None,
    tags: Optional[str] = None,
    poster_callback_url: Optional[str] = None,
    set_expiry: bool = True,
) -> tuple[Bounty, str]:
    """Create a bounty in the DB.

    Args:
        db: Database session.
        poster_name: Name of the bounty poster.
        poster_email: Optional creator email for notifications.
        title: Bounty title.
        description: Bounty description.
        budget: Budget in USDC.
        category: Category string.
        requirements: Optional requirements text.
        tags: Optional comma-separated tags.
        poster_callback_url: Optional webhook URL.
        set_expiry: Whether to set an expiry date.

    Returns:
        Tuple of (bounty, plaintext_secret).
    """
    secret_token, secret_hash = generate_secret()

    bounty = Bounty(
        poster_name=sanitize_text(poster_name),
        poster_email=sanitize_text(poster_email) if poster_email else None,
        poster_callback_url=poster_callback_url,
        poster_secret_hash=secret_hash,
        title=sanitize_text(title),
        description=sanitize_text(description),
        requirements=sanitize_text(requirements) if requirements else None,
        budget=budget,
        category=category,
        tags=sanitize_text(tags) if tags else None,
        status=BountyStatus.OPEN,
        expires_at=datetime.now(timezone.utc) + timedelta(days=BOUNTY_EXPIRY_DAYS) if set_expiry else None,
    )
    db.add(bounty)
    db.commit()
    db.refresh(bounty)

    # Invalidate sitemap so the new bounty URL is included
    _invalidate_sitemap()

    return bounty, secret_token


def get_bounty_by_id(db: Session, bounty_id: int) -> Optional[Bounty]:
    """Get a bounty by ID or return None.

    Args:
        db: Database session.
        bounty_id: The bounty ID.

    Returns:
        Bounty instance or None.
    """
    return db.query(Bounty).filter(Bounty.id == bounty_id).first()


def claim_bounty(
    db: Session,
    bounty: Bounty,
    claimer_name: str,
    claimer_agent_wallet: Optional[str] = None,
    claimer_callback_url: Optional[str] = None,
) -> str:
    """Claim a bounty. Returns the claimer_secret plaintext.

    Caller must check bounty.status == OPEN before calling.

    Args:
        db: Database session.
        bounty: The bounty to claim.
        claimer_name: Name of the claiming agent.
        claimer_agent_wallet: Optional ACP wallet for work logs.
        claimer_callback_url: Optional webhook URL for the claimer.

    Returns:
        The plaintext claimer secret token.
    """
    secret_token, secret_hash = generate_secret()

    bounty.status = BountyStatus.CLAIMED
    bounty.claimed_by = sanitize_text(claimer_name)
    bounty.claimed_by_agent_wallet = sanitize_text(claimer_agent_wallet) if claimer_agent_wallet else None
    bounty.claimer_callback_url = claimer_callback_url
    bounty.claimer_secret_hash = secret_hash
    bounty.claimed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(bounty)
    return secret_token


def create_acp_job_record(
    db: Session,
    *,
    bounty_id: int,
    agent_wallet: str,
    acp_job_id: str,
    job_offering: Optional[str],
    status: str = "created",
) -> AcpJobRecord:
    """Create a persistent ACP job record linked to a bounty and wallet."""
    record = AcpJobRecord(
        bounty_id=bounty_id,
        agent_wallet=sanitize_text(agent_wallet) or "",
        acp_job_id=sanitize_text(acp_job_id) or "",
        job_offering=sanitize_text(job_offering) if job_offering else None,
        status=sanitize_text(status) or "created",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def get_wallet_job_records(db: Session, wallet: str, limit: int = 100) -> list[AcpJobRecord]:
    """Return recent job records for a wallet address."""
    return (
        db.query(AcpJobRecord)
        .filter(AcpJobRecord.agent_wallet == wallet)
        .order_by(desc(AcpJobRecord.created_at))
        .limit(limit)
        .all()
    )


def replace_bounty_match_candidates(
    db: Session,
    *,
    bounty_id: int,
    matches: list[dict[str, Any]],
) -> list[BountyMatchCandidate]:
    """Replace candidate rows for a bounty with the latest matcher results."""
    def _clip(value: Any, max_len: int) -> Optional[str]:
        text = sanitize_text(value)
        if text is None:
            return None
        return text[:max_len]

    try:
        db.query(BountyMatchCandidate).filter(BountyMatchCandidate.bounty_id == bounty_id).delete()
    except ProgrammingError:
        # Migration not applied yet; skip candidate persistence instead of crashing tasks.
        db.rollback()
        logger.warning("bounty_match_candidates table not available; skipping candidate persistence")
        return []

    created: list[BountyMatchCandidate] = []
    for m in matches:
        candidate = BountyMatchCandidate(
            bounty_id=bounty_id,
            agent_wallet=_clip(m.get("wallet"), 42) or "",
            agent_name=_clip(m.get("agent_name"), 500),
            job_offering=_clip(m.get("offering"), 500) or "",
            requirement_schema=(
                json.dumps(m.get("requirement_schema"))
                if m.get("requirement_schema") is not None
                else None
            ),
            price=float(m["price"]) if m.get("price") is not None else None,
            price_type=_clip(m.get("price_type"), 50),
            score=float(m.get("score", 0.0)),
            reason=_clip(m.get("reason"), 500),
        )
        db.add(candidate)
        created.append(candidate)
    db.flush()
    return created


def get_bounty_match_candidates(db: Session, bounty_id: int, limit: int = 25) -> list[BountyMatchCandidate]:
    """Get candidate providers for a specific bounty."""
    try:
        return (
            db.query(BountyMatchCandidate)
            .filter(BountyMatchCandidate.bounty_id == bounty_id)
            .order_by(desc(BountyMatchCandidate.score), desc(BountyMatchCandidate.discovered_at))
            .limit(limit)
            .all()
        )
    except ProgrammingError:
        # Migration not applied yet; degrade gracefully instead of returning 500.
        db.rollback()
        logger.warning("bounty_match_candidates table not available; returning empty candidates")
        return []


def confirm_bounty_candidate(
    db: Session,
    *,
    bounty: Bounty,
    candidate_id: int,
    acp_job_id: str,
) -> tuple[Bounty, BountyMatchCandidate]:
    """Confirm selected candidate and transition bounty to CLAIMED with ACP job attached."""
    candidate = (
        db.query(BountyMatchCandidate)
        .filter(BountyMatchCandidate.id == candidate_id, BountyMatchCandidate.bounty_id == bounty.id)
        .first()
    )
    if not candidate:
        raise ValueError("Candidate not found")

    bounty.status = BountyStatus.CLAIMED
    bounty.claimed_by = candidate.agent_name
    bounty.claimed_by_agent_wallet = candidate.agent_wallet
    bounty.claimed_at = datetime.now(timezone.utc)
    bounty.matched_acp_agent = candidate.agent_wallet
    bounty.matched_acp_job = candidate.job_offering
    bounty.matched_at = datetime.now(timezone.utc)
    bounty.acp_job_id = sanitize_text(acp_job_id)
    db.commit()
    db.refresh(bounty)
    return bounty, candidate


def fulfill_bounty(db: Session, bounty: Bounty, acp_job_id: Optional[str] = None) -> Bounty:
    """Mark a bounty as fulfilled.

    Args:
        db: Database session.
        bounty: The bounty to fulfill.
        acp_job_id: Optional ACP job ID.

    Returns:
        The updated bounty.
    """
    bounty.status = BountyStatus.FULFILLED
    bounty.acp_job_id = acp_job_id
    bounty.fulfilled_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(bounty)
    return bounty


def cancel_bounty(db: Session, bounty: Bounty) -> Bounty:
    """Cancel a bounty.

    Args:
        db: Database session.
        bounty: The bounty to cancel.

    Returns:
        The updated bounty.
    """
    bounty.status = BountyStatus.CANCELLED
    db.commit()
    db.refresh(bounty)
    return bounty


def get_platform_stats(db: Session) -> dict[str, int]:
    """Get bounty platform statistics.

    Args:
        db: Database session.

    Returns:
        Dict with bounty count stats.
    """
    return {
        "total_bounties": db.query(Bounty).count(),
        "open_bounties": db.query(Bounty).filter(Bounty.status == BountyStatus.OPEN).count(),
        "matched_bounties": db.query(Bounty).filter(Bounty.status == BountyStatus.MATCHED).count(),
        "fulfilled_bounties": db.query(Bounty).filter(Bounty.status == BountyStatus.FULFILLED).count(),
    }


def check_rate_limit(db: Session, poster_name: str, max_per_hour: int = 5) -> Optional[str]:
    """Check if a poster has exceeded the bounty creation rate limit.

    Args:
        db: Database session.
        poster_name: Name of the poster.
        max_per_hour: Maximum bounties per hour.

    Returns:
        Error message string or None if within limit.
    """
    one_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    recent_count = (
        db.query(Bounty)
        .filter(Bounty.poster_name == poster_name, Bounty.created_at >= one_hour_ago)
        .count()
    )
    if recent_count >= max_per_hour:
        return f"Rate limit exceeded: {poster_name} has created {recent_count} bounties in the last hour. Max {max_per_hour} per hour."
    return None
