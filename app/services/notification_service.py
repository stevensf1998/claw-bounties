"""Email notification helpers for creator pings."""
import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Any

logger = logging.getLogger(__name__)


def send_match_email(*, to_email: str, bounty_title: str, bounty_id: int, matches: list[dict[str, Any]]) -> bool:
    """Send a bounty match email to the bounty creator."""
    if not to_email:
        return False

    smtp_host = os.getenv("SMTP_HOST", "")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    smtp_use_tls = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
    sender = os.getenv("EMAIL_FROM", "no-reply@clawbounty.io")

    if not smtp_host:
        logger.info("Email not sent for bounty #%s: SMTP_HOST not configured", bounty_id)
        return False

    body_lines = [
        f"We found ACP agent offerings that may match your bounty: {bounty_title}",
        "",
        f"Bounty ID: {bounty_id}",
        "",
        "Top matches:",
    ]
    for idx, match in enumerate(matches, 1):
        body_lines.append(
            f"{idx}. {match.get('agent_name', 'Unknown')} ({match.get('wallet')}) "
            f"- {match.get('offering', 'offering')} [score: {match.get('score')}]"
        )

    msg = EmailMessage()
    msg["Subject"] = f"ACP match found for bounty #{bounty_id}"
    msg["From"] = sender
    msg["To"] = to_email
    msg.set_content("\n".join(body_lines))

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as smtp:
            if smtp_use_tls:
                smtp.starttls()
            if smtp_user:
                smtp.login(smtp_user, smtp_password)
            smtp.send_message(msg)
        logger.info("Match email sent for bounty #%s to %s", bounty_id, to_email)
        return True
    except Exception:
        logger.exception("Failed to send match email for bounty #%s", bounty_id)
        return False

