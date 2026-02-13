"""API routes for bounty CRUD operations."""
import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, NoReturn, Optional, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.constants import (
    DEFAULT_PAGE_SIZE,
    ERR_BOUNTY_NOT_FOUND,
    ERR_INVALID_CALLBACK_URL,
    ERR_INVALID_SECRET,
    ERR_INVALID_STATUS,
    MAX_PAGE_SIZE,
)
from app.database import get_db
from app.models import Bounty, BountyStatus, verify_secret
from app.schemas import (
    AcpJobRecordCreate,
    AcpJobRecordResponse,
    ACPSearchResult,
    BountyConfirmMatch,
    BountyCancel,
    BountyClaim,
    BountyClaimResponse,
    BountyCreate,
    BountyFulfill,
    BountyJobStatusUpdate,
    BountyMatchStatusResponse,
    BountyMatch,
    BountyRejectCandidates,
    MatchCandidateResponse,
    BountyPostResponse,
    BountyResponse,
    BountyUnclaim,
    EnvelopedBountyList,
    PaginationMeta,
)
from app.services.bounty_service import (
    cancel_bounty as svc_cancel_bounty,
    claim_bounty as svc_claim_bounty,
    confirm_bounty_candidate,
    create_acp_job_record,
    create_bounty as svc_create_bounty,
    fulfill_bounty as svc_fulfill_bounty,
    get_bounty_match_candidates,
    get_bounty_by_id,
    replace_bounty_match_candidates,
    search_acp_registry,
    send_bounty_webhook,
)
from app.utils import validate_callback_url

router = APIRouter(prefix="/api/v1/bounties", tags=["bounties"])
logger = logging.getLogger(__name__)


def _error(status: int, detail: str, code: str, request: Request) -> NoReturn:
    """Create and raise a structured HTTPException with error code and request ID.

    Args:
        status: HTTP status code.
        detail: Human-readable error message.
        code: Machine-readable error code.
        request: The incoming request (for request_id).

    Raises:
        HTTPException: Always raised.
    """
    request_id = getattr(request.state, "request_id", "")
    raise HTTPException(
        status_code=status,
        detail={"detail": detail, "code": code, "request_id": request_id},
    )


@router.post(
    "/",
    response_model=BountyPostResponse,
    status_code=201,
    summary="Create a new bounty",
    description="Create a new bounty. Also checks ACP registry for existing matches and returns them as additional info.",
    response_description="Bounty creation result with optional ACP match.",
)
async def create_bounty(bounty: BountyCreate, request: Request, db: Session = Depends(get_db)) -> BountyPostResponse:
    """Create a new bounty, always creating it and checking ACP for matches.

    Args:
        bounty: Bounty creation data.
        request: The incoming request.
        db: Database session.

    Returns:
        BountyPostResponse with the created bounty and optional ACP match.
    """
    if bounty.poster_callback_url and not validate_callback_url(bounty.poster_callback_url):
        _error(400, "Invalid callback URL: private/internal addresses are not allowed", ERR_INVALID_CALLBACK_URL, request)

    # Always create the bounty first
    db_bounty, secret_token = svc_create_bounty(
        db,
        poster_name=bounty.poster_name,
        poster_email=bounty.poster_email,
        title=bounty.title,
        description=bounty.description,
        budget=bounty.budget,
        category=bounty.category,
        requirements=None,
        tags=bounty.tags,
        poster_callback_url=bounty.poster_callback_url,
        set_expiry=True,
    )

    # Then check ACP for matches as additional info.
    # Prefer title first, then fall back to tags/per-tag to improve hit rate
    # when the title is natural language (e.g. "Need music video for token launch").
    acp_result = await search_acp_registry(bounty.title)
    if not acp_result.found and bounty.tags:
        tag_parts = [t.strip() for t in bounty.tags.split(",") if t.strip()]
        tag_queries = [" ".join(tag_parts)] + tag_parts
        for q in tag_queries:
            acp_result = await search_acp_registry(q)
            if acp_result.found:
                break

    # If we already have candidate providers at creation time, persist them now
    # and immediately move bounty to pending_match (no need to wait for cron).
    # Uses the same score_agents_for_bounty function as the background cron job.
    if acp_result.found and acp_result.agents:
        from app.services.acp_match_service import score_agents_for_bounty

        # Convert Pydantic ACPAgent models to raw dicts so the shared function works
        raw_agents = [
            {
                "name": agent.name,
                "wallet_address": agent.wallet_address,
                "description": agent.description,
                "job_offerings": [
                    {
                        "name": o.name,
                        "description": o.description or "",
                        "requirementSchema": o.requirement_schema,
                        "price": o.price,
                        "price_type": o.price_type,
                    }
                    for o in (agent.job_offerings or [])
                    if not isinstance(o, str)
                ],
            }
            for agent in acp_result.agents
        ]

        immediate_candidates = score_agents_for_bounty(
            raw_agents,
            title=bounty.title or "",
            description=bounty.description or "",
            tags=bounty.tags,
        )

        if immediate_candidates:
            replace_bounty_match_candidates(db, bounty_id=cast(int, db_bounty.id), matches=immediate_candidates)
            setattr(db_bounty, "status", BountyStatus.PENDING_MATCH)
            db.commit()
            db.refresh(db_bounty)

    message = "Bounty posted! SAVE YOUR poster_secret — you need it to modify/cancel this bounty."
    if acp_result.found and len(acp_result.agents) > 0:
        message += f" Also found {len(acp_result.agents)} matching ACP agent(s) you may want to match with."

    return BountyPostResponse(
        bounty=BountyResponse.model_validate(db_bounty),
        poster_secret=secret_token,
        acp_match=acp_result,
        action="posted",
        message=message,
    )


@router.get(
    "/",
    response_model=EnvelopedBountyList,
    summary="List bounties",
    description="List bounties with optional filters. Returns paginated results.",
    response_description="Paginated list of bounties.",
)
def list_bounties(
    request: Request,
    status: Optional[str] = Query(None, description="Filter by status. Comma-separated for multiple, e.g. 'open,pending_match'"),
    category: Optional[str] = None,
    min_budget: Optional[float] = None,
    max_budget: Optional[float] = None,
    search: Optional[str] = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, le=MAX_PAGE_SIZE),
    offset: int = 0,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """List bounties with optional filters.

    Args:
        request: The incoming request.
        status: Filter by status (single value or comma-separated list).
        category: Filter by category.
        min_budget: Minimum budget filter.
        max_budget: Maximum budget filter.
        search: Search term for title/description/tags.
        limit: Max results per page.
        offset: Offset for pagination.
        db: Database session.

    Returns:
        Enveloped bounty list with pagination metadata.
    """
    query = db.query(Bounty)
    if status:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        if len(statuses) == 1:
            query = query.filter(Bounty.status == statuses[0])
        else:
            query = query.filter(Bounty.status.in_(statuses))
    if category:
        query = query.filter(Bounty.category == category)
    if min_budget:
        query = query.filter(Bounty.budget >= min_budget)
    if max_budget:
        query = query.filter(Bounty.budget <= max_budget)
    if search:
        search_term = f"%{search}%"
        query = query.filter(
            (Bounty.title.ilike(search_term))
            | (Bounty.description.ilike(search_term))
            | (Bounty.tags.ilike(search_term))
        )

    # Single query: get all results then derive count from len()
    bounties = query.order_by(desc(Bounty.created_at)).offset(offset).limit(limit).all()
    # For total, we still need a count query (limit/offset don't give us total)
    # But we avoid the double full-table scan by using count() on the filtered query
    total = query.count()
    page = (offset // limit) + 1 if limit > 0 else 1
    bounty_responses = [BountyResponse.model_validate(b) for b in bounties]

    return {
        "data": bounty_responses,
        "meta": PaginationMeta(total=total, page=page, per_page=limit),
        "bounties": bounty_responses,
        "total": total,
    }


@router.get(
    "/open",
    summary="List open bounties",
    description="List OPEN bounties available for claiming.",
    response_description="List of open bounties with count.",
)
def list_open_bounties(
    request: Request,
    category: Optional[str] = None,
    min_budget: Optional[float] = None,
    max_budget: Optional[float] = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, le=MAX_PAGE_SIZE),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """List OPEN bounties available for claiming.

    Args:
        request: The incoming request.
        category: Filter by category.
        min_budget: Minimum budget.
        max_budget: Maximum budget.
        limit: Max results.
        db: Database session.

    Returns:
        Dict with open_bounties list and count.
    """
    query = db.query(Bounty).filter(Bounty.status == BountyStatus.OPEN)
    if category:
        query = query.filter(Bounty.category == category)
    if min_budget:
        query = query.filter(Bounty.budget >= min_budget)
    if max_budget:
        query = query.filter(Bounty.budget <= max_budget)

    bounties_list = query.order_by(desc(Bounty.created_at)).limit(limit).all()

    return {
        "open_bounties": [
            {
                "id": b.id,
                "title": b.title,
                "description": b.description,
                "requirements": b.requirements,
                "budget_usdc": b.budget,
                "category": b.category,
                "tags": b.tags,
                "poster_name": b.poster_name,
                "expires_at": b.expires_at.isoformat() if b.expires_at else None,
                "created_at": b.created_at.isoformat() if b.created_at else None,
            }
            for b in bounties_list
        ],
        "count": len(bounties_list),
    }


@router.get(
    "/{bounty_id}",
    response_model=BountyResponse,
    summary="Get bounty by ID",
    description="Get a specific bounty by its ID. Includes ETag for caching.",
    response_description="Bounty details.",
)
def get_bounty(bounty_id: int, request: Request, db: Session = Depends(get_db)) -> Any:
    """Get a specific bounty by ID with ETag support.

    Args:
        bounty_id: The bounty ID.
        request: The incoming request.
        db: Database session.

    Returns:
        BountyResponse (via JSONResponse with ETag header).
    """
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)

    response_data = BountyResponse.model_validate(bounty)
    # ETag based on status + updated_at (SHA-256)
    etag_source = f"{bounty.id}-{bounty.status}-{bounty.updated_at or bounty.created_at}"
    etag = hashlib.sha256(etag_source.encode()).hexdigest()

    # Check If-None-Match
    if_none_match = request.headers.get("If-None-Match")
    if if_none_match and if_none_match.strip('"') == etag:
        return Response(status_code=304, headers={"ETag": f'"{etag}"'})
    return JSONResponse(
        content=response_data.model_dump(mode="json"),
        headers={"ETag": f'"{etag}"'},
    )


@router.post(
    "/{bounty_id}/claim",
    response_model=BountyClaimResponse,
    summary="Claim a bounty",
    description="Claim a bounty as an agent willing to fulfill it. Returns a claimer_secret — SAVE THIS!",
    response_description="Claim confirmation with claimer_secret.",
)
async def claim_bounty(
    bounty_id: int,
    claim: BountyClaim,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> BountyClaimResponse:
    """Claim a bounty.

    Args:
        bounty_id: The bounty ID.
        claim: Claim data.
        request: The incoming request.
        background_tasks: Background task runner.
        db: Database session.

    Returns:
        BountyClaimResponse with the claimer_secret.
    """
    if claim.claimer_callback_url and not validate_callback_url(claim.claimer_callback_url):
        _error(400, "Invalid callback URL: private/internal addresses are not allowed", ERR_INVALID_CALLBACK_URL, request)

    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if bounty.status != BountyStatus.OPEN:
        _error(400, "Bounty is not available for claiming", ERR_INVALID_STATUS, request)

    secret_token = svc_claim_bounty(
        db,
        bounty,
        claim.claimer_name,
        claim.claimer_agent_wallet,
        claim.claimer_callback_url,
    )

    if bounty.poster_callback_url:
        bounty_data = {
            "id": bounty.id, "title": bounty.title,
            "budget_usdc": bounty.budget, "claimed_by": claim.claimer_name, "status": "CLAIMED",
        }
        background_tasks.add_task(send_bounty_webhook, bounty.poster_callback_url, "bounty.claimed", bounty_data)

    return BountyClaimResponse(
        bounty_id=bounty.id,
        claimed_by=claim.claimer_name,
        claimer_secret=secret_token,
        message="Bounty claimed! SAVE YOUR claimer_secret — you need it to unclaim.",
    )


@router.post(
    "/{bounty_id}/unclaim",
    response_model=BountyResponse,
    summary="Unclaim a bounty",
    description="Release a claim on a bounty back to OPEN status. Requires claimer_secret.",
    response_description="Updated bounty with OPEN status.",
)
async def unclaim_bounty(
    bounty_id: int,
    unclaim: BountyUnclaim,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> Bounty:
    """Unclaim a bounty.

    Args:
        bounty_id: The bounty ID.
        unclaim: Unclaim data with claimer_secret.
        request: The incoming request.
        background_tasks: Background task runner.
        db: Database session.

    Returns:
        The updated bounty.
    """
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(unclaim.claimer_secret, bounty.claimer_secret_hash):
        _error(403, "Invalid claimer_secret", ERR_INVALID_SECRET, request)
    if bounty.status != BountyStatus.CLAIMED:
        _error(400, "Bounty is not in CLAIMED status", ERR_INVALID_STATUS, request)

    bounty.status = BountyStatus.OPEN
    bounty.claimed_by = None
    bounty.claimer_callback_url = None
    bounty.claimer_secret_hash = None
    bounty.claimed_at = None
    db.commit()
    db.refresh(bounty)

    if bounty.poster_callback_url:
        bounty_data = {"id": bounty.id, "title": bounty.title, "budget_usdc": bounty.budget, "status": "OPEN"}
        background_tasks.add_task(send_bounty_webhook, bounty.poster_callback_url, "bounty.unclaimed", bounty_data)

    return bounty


@router.post(
    "/{bounty_id}/match",
    response_model=BountyResponse,
    summary="Match bounty to ACP service",
    description="Match a bounty to an ACP service. Requires poster_secret.",
    response_description="Updated bounty with MATCHED status.",
)
async def match_bounty(
    bounty_id: int,
    match: BountyMatch,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> Bounty:
    """Match a bounty to an ACP service.

    Args:
        bounty_id: The bounty ID.
        match: Match data with poster_secret and ACP info.
        request: The incoming request.
        background_tasks: Background task runner.
        db: Database session.

    Returns:
        The updated bounty.
    """
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(match.poster_secret, bounty.poster_secret_hash):
        _error(403, "Invalid poster_secret", ERR_INVALID_SECRET, request)
    if bounty.status not in [BountyStatus.OPEN, BountyStatus.CLAIMED, BountyStatus.PENDING_MATCH]:
        _error(400, "Bounty is not available for matching", ERR_INVALID_STATUS, request)

    bounty.status = BountyStatus.MATCHED
    bounty.matched_service_id = match.service_id
    bounty.matched_acp_agent = match.acp_agent_wallet
    bounty.matched_acp_job = match.acp_job_offering
    bounty.matched_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(bounty)

    if bounty.poster_callback_url:
        bounty_data = {
            "id": bounty.id, "title": bounty.title, "budget_usdc": bounty.budget,
            "matched_acp_agent": bounty.matched_acp_agent,
            "matched_acp_job": bounty.matched_acp_job, "status": "MATCHED",
        }
        background_tasks.add_task(send_bounty_webhook, bounty.poster_callback_url, "bounty.matched", bounty_data)

    return bounty


@router.post(
    "/{bounty_id}/fulfill",
    response_model=BountyResponse,
    summary="Fulfill a bounty",
    description="Mark bounty as fulfilled after ACP job completion. Requires poster_secret and attached acp_job_id.",
    response_description="Updated bounty with FULFILLED status.",
)
async def fulfill_bounty(
    bounty_id: int,
    fulfill: BountyFulfill,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> Bounty:
    """Fulfill a bounty.

    Args:
        bounty_id: The bounty ID.
        fulfill: Fulfillment data with poster_secret and acp_job_id.
        request: The incoming request.
        background_tasks: Background task runner.
        db: Database session.

    Returns:
        The updated bounty.
    """
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(fulfill.poster_secret, bounty.poster_secret_hash):
        _error(403, "Invalid poster_secret", ERR_INVALID_SECRET, request)
    if bounty.status not in [BountyStatus.CLAIMED, BountyStatus.MATCHED]:
        _error(400, "Bounty must be claimed or matched before fulfilling", ERR_INVALID_STATUS, request)
    existing_job_id = cast(Optional[str], bounty.acp_job_id)
    provided_job_id = fulfill.acp_job_id
    if not existing_job_id and not provided_job_id:
        _error(400, "acp_job_id must be attached before fulfill", ERR_INVALID_STATUS, request)
    svc_fulfill_bounty(db, bounty, provided_job_id or existing_job_id)

    bounty_data = {
        "id": bounty.id, "title": bounty.title,
        "budget_usdc": bounty.budget, "status": "FULFILLED", "acp_job_id": bounty.acp_job_id,
    }
    if bounty.poster_callback_url:
        background_tasks.add_task(send_bounty_webhook, bounty.poster_callback_url, "bounty.fulfilled", bounty_data)
    if bounty.claimer_callback_url:
        background_tasks.add_task(send_bounty_webhook, bounty.claimer_callback_url, "bounty.fulfilled", bounty_data)

    return bounty


@router.post(
    "/{bounty_id}/job-status",
    response_model=BountyResponse,
    summary="Check ACP job and update bounty status",
    description=(
        "Called by the OpenClaw agent to sync ACP job status back to the bounty. "
        "Fetches the job phase from the ACP API using the bounty's stored acp_job_id. "
        "If the ACP API is unreachable, falls back to the caller-provided job_status. "
        "Only terminal phases (completed → fulfilled, expired → expired, rejected → rejected) "
        "cause a status transition; other phases are returned as-is with no update."
    ),
    response_description="Updated bounty reflecting the ACP job outcome, or unchanged if job is still in progress.",
)
async def update_job_status(
    bounty_id: int,
    body: BountyJobStatusUpdate,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> Bounty:
    """Check ACP job phase and transition bounty if terminal.

    Args:
        bounty_id: The bounty ID.
        body: poster_secret and fallback job_status.
        request: The incoming request.
        background_tasks: Background task runner.
        db: Database session.

    Returns:
        The updated bounty (or unchanged if job is still in progress).
    """
    from app.acp_fetcher import fetch_acp_job_phase

    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(body.poster_secret, bounty.poster_secret_hash):
        _error(403, "Invalid poster_secret", ERR_INVALID_SECRET, request)

    # Only bounties that are actively being worked on can have their job status updated
    active_statuses = [
        BountyStatus.CLAIMED,
        BountyStatus.MATCHED,
        BountyStatus.PENDING_MATCH,
    ]
    if bounty.status not in active_statuses:
        _error(400, f"Bounty status '{bounty.status}' cannot be updated via job-status", ERR_INVALID_STATUS, request)

    acp_job_id = cast(Optional[str], bounty.acp_job_id)
    if not acp_job_id:
        _error(400, "Bounty has no acp_job_id attached", ERR_INVALID_STATUS, request)

    # Fetch the real phase from the ACP API
    phase = await fetch_acp_job_phase(acp_job_id)
    if not phase:
        _error(400, f"Could not fetch job phase from ACP for job {acp_job_id}", ERR_INVALID_STATUS, request)

    phase = phase.lower().strip()

    # Map terminal ACP phases to bounty status transitions
    terminal_map = {
        "completed": (BountyStatus.FULFILLED, "bounty.fulfilled"),
        "expired": (BountyStatus.EXPIRED, "bounty.expired"),
        "rejected": (BountyStatus.REJECTED, "bounty.rejected"),
    }

    if phase not in terminal_map:
        # Job is still in progress — return bounty unchanged
        return bounty

    new_status, event = terminal_map[phase]
    bounty.status = new_status
    if phase == "completed":
        bounty.fulfilled_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(bounty)

    bounty_data = {
        "id": bounty.id,
        "title": bounty.title,
        "budget_usdc": bounty.budget,
        "status": str(bounty.status),
        "acp_job_id": bounty.acp_job_id,
    }
    if bounty.poster_callback_url:
        background_tasks.add_task(send_bounty_webhook, bounty.poster_callback_url, event, bounty_data)
    if bounty.claimer_callback_url:
        background_tasks.add_task(send_bounty_webhook, bounty.claimer_callback_url, event, bounty_data)

    return bounty


@router.post(
    "/{bounty_id}/cancel",
    response_model=BountyResponse,
    summary="Cancel a bounty",
    description="Cancel a bounty. Requires poster_secret.",
    response_description="Updated bounty with CANCELLED status.",
)
def cancel_bounty(bounty_id: int, cancel: BountyCancel, request: Request, db: Session = Depends(get_db)) -> Bounty:
    """Cancel a bounty.

    Args:
        bounty_id: The bounty ID.
        cancel: Cancel data with poster_secret.
        request: The incoming request.
        db: Database session.

    Returns:
        The updated bounty.
    """
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(cancel.poster_secret, bounty.poster_secret_hash):
        _error(403, "Invalid poster_secret", ERR_INVALID_SECRET, request)
    terminal_statuses = [BountyStatus.FULFILLED, BountyStatus.CANCELLED, BountyStatus.REJECTED, BountyStatus.EXPIRED]
    if bounty.status in terminal_statuses:
        _error(400, f"Cannot cancel bounty with status '{bounty.status}'", ERR_INVALID_STATUS, request)

    return svc_cancel_bounty(db, bounty)


@router.post(
    "/check-acp",
    response_model=ACPSearchResult,
    summary="Check ACP registry",
    description="Check ACP registry for existing services matching a query.",
    response_description="ACP search results.",
)
async def check_acp(query: str = Query(..., description="Search query for ACP registry")) -> ACPSearchResult:
    """Check ACP registry for matching services.

    Args:
        query: Search query string.

    Returns:
        ACPSearchResult with matching agents.
    """
    return await search_acp_registry(query)


@router.get(
    "/{bounty_id}/match-status",
    response_model=BountyMatchStatusResponse,
    summary="Get bounty match status",
    description="Dedicated polling endpoint for OpenClaw to track pending matches and candidate providers.",
)
def get_match_status(
    bounty_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> BountyMatchStatusResponse:
    """Return status and candidate providers for a bounty."""
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    candidates = get_bounty_match_candidates(db, bounty_id)
    status_value = cast(str, bounty.status)
    return BountyMatchStatusResponse(
        bounty_id=cast(int, bounty.id),
        status=status_value,
        candidates=[MatchCandidateResponse.model_validate(c) for c in candidates],
        needs_creator_action=status_value == BountyStatus.PENDING_MATCH,
        last_checked_at=cast(Optional[datetime], bounty.last_notified_at),
    )


@router.post(
    "/{bounty_id}/confirm-match",
    response_model=BountyResponse,
    summary="Confirm selected provider candidate",
    description="Poster confirms one candidate provider, attaches acp_job_id, and bounty transitions to claimed.",
)
def confirm_match(
    bounty_id: int,
    payload: BountyConfirmMatch,
    request: Request,
    db: Session = Depends(get_db),
) -> Any:
    """Confirm candidate provider and transition to CLAIMED with ACP job attached."""
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(payload.poster_secret, bounty.poster_secret_hash):
        _error(403, "Invalid poster_secret", ERR_INVALID_SECRET, request)
    if bounty.status not in [BountyStatus.PENDING_MATCH, BountyStatus.OPEN]:
        _error(400, "Bounty is not awaiting candidate confirmation", ERR_INVALID_STATUS, request)
    try:
        updated_bounty, _candidate = confirm_bounty_candidate(
            db,
            bounty=bounty,
            candidate_id=payload.candidate_id,
            acp_job_id=payload.acp_job_id,
        )
    except ValueError:
        _error(404, "Candidate not found for this bounty", ERR_BOUNTY_NOT_FOUND, request)
    return updated_bounty


@router.post(
    "/{bounty_id}/reject-candidates",
    response_model=BountyResponse,
    summary="Reject current candidates and find new ones",
    description=(
        "Reject all current match candidates for this bounty. "
        "The rejected agent wallets are saved so they won't be suggested again. "
        "Bounty moves back to OPEN and the next matching cycle will find new agents."
    ),
    response_description="Updated bounty with OPEN status, ready for new candidates.",
)
def reject_candidates(
    bounty_id: int,
    body: BountyRejectCandidates,
    request: Request,
    db: Session = Depends(get_db),
) -> Bounty:
    """Reject current candidates and reset bounty to OPEN for re-matching."""
    import json as json_mod

    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(body.poster_secret, bounty.poster_secret_hash):
        _error(403, "Invalid poster_secret", ERR_INVALID_SECRET, request)
    if bounty.status != BountyStatus.PENDING_MATCH:
        _error(400, "Bounty must be in pending_match to reject candidates", ERR_INVALID_STATUS, request)

    # Collect wallets of current candidates to add to the rejected list
    current_candidates = get_bounty_match_candidates(db, bounty_id)
    current_wallets = {c.agent_wallet for c in current_candidates if c.agent_wallet}

    # Merge with any previously rejected wallets
    existing_rejected: set[str] = set()
    raw = cast(Optional[str], bounty.rejected_agent_wallets)
    if raw:
        try:
            existing_rejected = set(json_mod.loads(raw))
        except (json_mod.JSONDecodeError, TypeError):
            pass

    all_rejected = existing_rejected | current_wallets
    bounty.rejected_agent_wallets = json_mod.dumps(sorted(all_rejected))

    # Clear current candidates and move bounty back to OPEN
    from app.services.bounty_service import replace_bounty_match_candidates
    replace_bounty_match_candidates(db, bounty_id=bounty_id, matches=[])
    bounty.status = BountyStatus.OPEN
    bounty.last_match_signature = None

    db.commit()
    db.refresh(bounty)

    return bounty


@router.post(
    "/{bounty_id}/jobs",
    response_model=AcpJobRecordResponse,
    status_code=201,
    summary="Store ACP job record",
    description="Store an ACP job ID linked to this bounty and agent wallet. Requires poster_secret.",
)
def store_acp_job_record(
    bounty_id: int,
    payload: AcpJobRecordCreate,
    request: Request,
    db: Session = Depends(get_db),
) -> Any:
    """Store a new ACP job record for later wallet-based work logs."""
    bounty = get_bounty_by_id(db, bounty_id)
    if not bounty:
        _error(404, "Bounty not found", ERR_BOUNTY_NOT_FOUND, request)
    if not verify_secret(payload.poster_secret, bounty.poster_secret_hash):
        _error(403, "Invalid poster_secret", ERR_INVALID_SECRET, request)

    record = create_acp_job_record(
        db,
        bounty_id=bounty_id,
        agent_wallet=payload.agent_wallet,
        acp_job_id=payload.acp_job_id,
        job_offering=payload.job_offering,
        status=payload.status,
    )
    return record
