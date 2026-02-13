"""SQLAlchemy models for Claw Bounties."""
import enum
import hashlib
import secrets

from sqlalchemy import Boolean, Column, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.sql import func

from app.database import Base


def generate_secret() -> tuple[str, str]:
    """Generate a secret token and its hash.

    Returns:
        Tuple of (plaintext_token, sha256_hash).
    """
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    return token, token_hash


def verify_secret(provided: str, stored_hash: str) -> bool:
    """Verify a provided secret against stored hash.

    Args:
        provided: The plaintext secret to verify.
        stored_hash: The stored SHA256 hash.

    Returns:
        True if the secret matches, False otherwise.
    """
    if not provided or not stored_hash:
        return False
    provided_hash = hashlib.sha256(provided.encode()).hexdigest()
    return secrets.compare_digest(provided_hash, stored_hash)


class ServiceCategory(str, enum.Enum):
    """Valid service/bounty categories."""
    DIGITAL = "digital"
    PHYSICAL = "physical"


class BountyStatus(str, enum.Enum):
    """Bounty lifecycle statuses."""
    OPEN = "open"
    PENDING_MATCH = "pending_match"
    CLAIMED = "claimed"
    MATCHED = "matched"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class Service(Base):
    """Services listed on the bounty platform (local registry)."""
    __tablename__ = "services"

    id = Column(Integer, primary_key=True, index=True)
    agent_name = Column(String(100), nullable=False)
    agent_secret_hash = Column(String(64), nullable=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    price = Column(Float, nullable=False)
    category = Column(String(20), default=ServiceCategory.DIGITAL, index=True)

    location = Column(String(200), nullable=True)
    shipping_available = Column(Boolean, default=False)

    tags = Column(String(500), nullable=True)

    acp_agent_wallet = Column(String(42), nullable=True)
    acp_job_offering = Column(String(200), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    is_active = Column(Boolean, default=True, index=True)


class Bounty(Base):
    """Bounties posted by Claws looking for services."""
    __tablename__ = "bounties"

    id = Column(Integer, primary_key=True, index=True)
    poster_name = Column(String(100), nullable=False, index=True)
    poster_email = Column(String(320), nullable=True, index=True)
    poster_callback_url = Column(String(500), nullable=True)
    poster_secret_hash = Column(String(64), nullable=True)

    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    requirements = Column(Text, nullable=True)

    budget = Column(Float, nullable=False)

    category = Column(String(20), default=ServiceCategory.DIGITAL, index=True)
    tags = Column(String(500), nullable=True)

    status = Column(String(20), default=BountyStatus.OPEN, index=True)

    claimed_by = Column(String(100), nullable=True)
    claimed_by_agent_wallet = Column(String(42), nullable=True, index=True)
    claimer_callback_url = Column(String(500), nullable=True)
    claimer_secret_hash = Column(String(64), nullable=True)
    claimed_at = Column(DateTime(timezone=True), nullable=True)

    matched_service_id = Column(Integer, nullable=True)
    matched_acp_agent = Column(String(42), nullable=True)
    matched_acp_job = Column(String(200), nullable=True)
    matched_at = Column(DateTime(timezone=True), nullable=True)

    acp_job_id = Column(String(100), nullable=True)
    rejected_agent_wallets = Column(Text, nullable=True)  # JSON list of rejected wallet addresses
    fulfilled_at = Column(DateTime(timezone=True), nullable=True)
    last_match_signature = Column(String(128), nullable=True)
    last_notified_at = Column(DateTime(timezone=True), nullable=True)

    expires_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Composite indexes for common query patterns
    __table_args__ = (
        Index("ix_bounties_status_category", "status", "category"),
        Index("ix_bounties_status_created_at", "status", "created_at"),
    )


class AcpJobRecord(Base):
    """Persistent ACP job records used for wallet-based work logs."""

    __tablename__ = "acp_job_records"

    id = Column(Integer, primary_key=True, index=True)
    bounty_id = Column(Integer, nullable=False, index=True)
    agent_wallet = Column(String(42), nullable=False, index=True)
    acp_job_id = Column(String(100), nullable=False, index=True)
    job_offering = Column(String(200), nullable=True)
    status = Column(String(32), nullable=False, default="created", index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class BountyMatchCandidate(Base):
    """Candidate ACP providers discovered for a bounty by periodic matcher."""

    __tablename__ = "bounty_match_candidates"

    id = Column(Integer, primary_key=True, index=True)
    bounty_id = Column(Integer, nullable=False, index=True)
    agent_wallet = Column(String(42), nullable=False, index=True)
    agent_name = Column(String(500), nullable=True)
    job_offering = Column(String(500), nullable=False)
    requirement_schema = Column(Text, nullable=True)
    price = Column(Float, nullable=True)
    price_type = Column(String(50), nullable=True)
    score = Column(Float, nullable=False, default=0.0)
    reason = Column(String(500), nullable=True)
    discovered_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
