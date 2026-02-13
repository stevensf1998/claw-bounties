"""ACP offering matcher for bounty-to-agent discovery."""
import hashlib
import json
import logging
import re
from typing import Any, cast

from sqlalchemy.orm import Session

from app.models import Bounty, BountyStatus

logger = logging.getLogger(__name__)


# Common English stop words that inflate scores without adding meaning
_STOP_WORDS: set[str] = {
    # determiners / articles
    "a", "an", "the",
    # conjunctions / prepositions
    "and", "or", "but", "not", "no", "nor",
    "in", "on", "at", "to", "for", "of", "by", "from", "with",
    "as", "if", "so", "up", "out", "about", "into", "over", "after", "before",
    # be / have / do
    "is", "are", "was", "were", "be", "been", "being", "am",
    "has", "have", "had", "do", "does", "did",
    # modals
    "can", "could", "will", "would", "shall", "should", "may", "might", "must",
    # pronouns
    "i", "we", "you", "he", "she", "they", "me", "us", "him", "her", "them",
    "it", "its", "my", "our", "your", "his", "their", "own",
    # demonstratives / relatives
    "this", "that", "these", "those", "which", "who", "whom", "what",
    "when", "where", "why", "how",
    # quantifiers / adverbs
    "all", "any", "each", "every", "both", "few", "more", "most", "some",
    "such", "than", "too", "very", "also", "just", "only",
    "same", "other", "here", "there", "then", "now",
    # generic verbs / filler words that appear in almost every offering
    "need", "want", "looking", "using", "use", "get", "make", "create",
    "provide", "build", "set", "new", "based", "given", "take",
    "send", "returns", "return", "required", "support", "available",
    # generic agent/service context words
    "agent", "service", "services", "offering", "tool", "platform",
}


def _tokenize(text: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    return tokens - _STOP_WORDS


def _score_match(bounty_tokens: set[str], offering_tokens: set[str], agent_name: str, bounty_text: str) -> tuple[int, str]:
    overlap = bounty_tokens & offering_tokens
    score = len(overlap)
    reason = f"{len(overlap)} shared keywords"
    if agent_name and agent_name.lower() in bounty_text.lower():
        score += 1
        reason = f"{reason}; agent name mention"
    return score, reason


def _extract_requirement_schema(offering: dict[str, Any]) -> Any:
    """Read requirement schema from common ACP field variants."""
    return (
        offering.get("requirementSchema")
        or offering.get("requirement_schema")
        or offering.get("inputSchema")
        or offering.get("input_schema")
        or offering.get("schema")
    )


def score_agents_for_bounty(
    agents: list[dict[str, Any]],
    *,
    title: str,
    description: str,
    tags: str | None = None,
    exclude_wallets: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Score ACP agents against a bounty and return the top candidates.

    This is the **single** shared scoring function used by both the create-bounty
    endpoint (immediate match) and the background cron job.  Both paths read
    ACP_MATCH_MIN_SCORE and ACP_MATCH_MAX_CANDIDATES from app.constants so the
    thresholds are always identical.

    Args:
        agents: List of raw agent dicts from the ACP cache.
        title: Bounty title.
        description: Bounty description.
        tags: Optional comma-separated tags.
        exclude_wallets: Optional set of wallet addresses to skip (e.g. previously rejected).

    Returns:
        List of candidate dicts sorted by score descending, capped at
        ACP_MATCH_MAX_CANDIDATES.  Each dict contains: wallet, agent_name,
        offering, requirement_schema, score, reason.
    """
    from app.constants import ACP_MATCH_MAX_CANDIDATES, ACP_MATCH_MIN_SCORE

    _excluded = {w.lower() for w in (exclude_wallets or set())}

    bounty_text = " ".join([title or "", description or "", tags or ""])
    bounty_tokens = _tokenize(bounty_text)

    candidates: list[dict[str, Any]] = []
    for agent in agents:
        agent_name = agent.get("name", "")
        wallet = agent.get("wallet_address", "")
        if not wallet:
            continue
        if wallet.lower() in _excluded:
            continue
        for offering in agent.get("job_offerings", []):
            offering_name = offering.get("name", "")
            offering_desc = offering.get("description", "")
            offering_tokens = _tokenize(f"{offering_name} {offering_desc} {agent_name}")
            score, reason = _score_match(bounty_tokens, offering_tokens, agent_name, bounty_text)
            if score >= ACP_MATCH_MIN_SCORE:
                candidates.append(
                    {
                        "wallet": wallet,
                        "agent_name": agent_name,
                        "offering": offering_name,
                        "requirement_schema": _extract_requirement_schema(offering),
                        "price": offering.get("price"),
                        "price_type": offering.get("price_type"),
                        "score": score,
                        "reason": reason,
                    }
                )

    if not candidates:
        return []

    # Sort by score descending, then deduplicate by wallet (keep best per agent)
    candidates.sort(key=lambda x: x["score"], reverse=True)
    seen_wallets: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for c in candidates:
        if c["wallet"] not in seen_wallets:
            seen_wallets.add(c["wallet"])
            deduped.append(c)

    return deduped[:ACP_MATCH_MAX_CANDIDATES]


def find_bounty_matches(db: Session) -> list[dict[str, Any]]:
    """Find high-confidence ACP offering matches for open bounties.

    Uses score_agents_for_bounty for the actual scoring so that the logic
    (and thresholds) are shared with the create-bounty endpoint.
    """
    from app.acp_registry import get_cached_agents

    cache = get_cached_agents()
    agents = cache.get("agents", [])
    if not agents:
        return []

    bounties = (
        db.query(Bounty)
        .filter(Bounty.status == BountyStatus.OPEN)
        .all()
    )
    results: list[dict[str, Any]] = []
    for bounty in bounties:
        title_val = str(cast(Any, bounty.title)) if bounty.title is not None else ""
        description_val = str(cast(Any, bounty.description)) if bounty.description is not None else ""
        tags_val = str(cast(Any, bounty.tags)) if bounty.tags is not None else ""

        # Load rejected wallets so we don't re-suggest them
        rejected_raw = cast(Any, bounty.rejected_agent_wallets)
        excluded: set[str] = set()
        if rejected_raw:
            try:
                excluded = set(json.loads(rejected_raw))
            except (json.JSONDecodeError, TypeError):
                pass

        top_candidates = score_agents_for_bounty(
            agents,
            title=title_val,
            description=description_val,
            tags=tags_val,
            exclude_wallets=excluded,
        )

        if not top_candidates:
            continue

        signature_source = "|".join(f"{c['wallet']}::{c['offering']}" for c in top_candidates)
        signature = hashlib.sha256(signature_source.encode()).hexdigest()
        results.append(
            {
                "bounty": bounty,
                "matches": top_candidates,
                "signature": signature,
            }
        )
    return results

