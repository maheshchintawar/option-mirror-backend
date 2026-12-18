"""
Sends WhatsApp alerts via Meta's Cloud API directly (not a paid reseller
like Twilio/Gupshup/Wati -- those add a markup on top of Meta's own
rate, which matters here since the requirement was "cheapest option").
At this personal-scale message volume, Meta's own "utility" category
rate in India is roughly Rs. 0.02-0.03/message when charged at all, and
free when sent within a 24h window opened by the recipient messaging
first.

Requires WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_ACCESS_TOKEN, and
WHATSAPP_ALERT_TO_NUMBER to be set (see .env.example) -- these come from
a one-time manual setup on Meta's developer dashboard that only the user
can do (creating the app, verifying a number, approving message
templates). If they're not set, send_alert() no-ops rather than failing
loudly, so the rest of the app keeps working fine without WhatsApp
configured.

Alerts use pre-approved UTILITY-category templates (cheaper than
marketing templates) with simple {{1}}, {{2}}... placeholders. The exact
template names below must match whatever the user actually created and
got approved in Meta's dashboard -- if they used different names,
update TEMPLATE_NAMES below to match.
"""

from datetime import datetime, timedelta, timezone

import requests

from app.core.config import settings
from app.db.base import SessionLocal
from app.db.models.alert_log import AlertLog

THROTTLE_WINDOW_MINUTES = 30

TEMPLATE_NAMES = {
    "trade_failed": "trade_skipped_alert",
    "loss_limit_breach": "loss_limit_breach_alert",
    "margin_scale_down": "loss_limit_breach_alert",  # reuse same template shape unless a dedicated one exists
    "reconciliation_correction": "reconciliation_correction_alert",
    "daily_reminder": "daily_position_reminder",
    "weekly_summary": "weekly_summary_alert",
    "monthly_summary": "monthly_summary_alert",
}


def _is_configured() -> bool:
    return bool(settings.WHATSAPP_PHONE_NUMBER_ID and settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_ALERT_TO_NUMBER)


def _is_throttled(db, alert_key: str) -> bool:
    entry = db.query(AlertLog).filter(AlertLog.alert_key == alert_key).first()
    if entry is None:
        return False
    last_sent = entry.last_sent_at.replace(tzinfo=timezone.utc) if entry.last_sent_at.tzinfo is None else entry.last_sent_at
    return (datetime.now(timezone.utc) - last_sent) < timedelta(minutes=THROTTLE_WINDOW_MINUTES)


def _record_sent(db, alert_key: str):
    entry = db.query(AlertLog).filter(AlertLog.alert_key == alert_key).first()
    if entry is None:
        db.add(AlertLog(alert_key=alert_key, last_sent_at=datetime.now(timezone.utc)))
    else:
        entry.last_sent_at = datetime.now(timezone.utc)
    db.commit()


def send_alert(alert_type: str, alert_key: str, params: list[str]) -> bool:
    """
    alert_type: one of TEMPLATE_NAMES' keys, selects which approved
                template to use.
    alert_key:  dedup identifier for throttling -- same key within the
                throttle window won't send twice (e.g. "loss_limit_breach"
                for an account-wide alert, or f"trade_failed:{symbol}"
                so different symbols don't suppress each other).
    params:     ordered list of strings filling the template's {{1}},
                {{2}}... placeholders.

    Returns True if actually sent, False if skipped (not configured,
    throttled, or the request failed).
    """
    if not _is_configured():
        return False

    template_name = TEMPLATE_NAMES.get(alert_type)
    if template_name is None:
        return False

    db = SessionLocal()
    try:
        if _is_throttled(db, alert_key):
            return False

        url = f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": settings.WHATSAPP_ALERT_TO_NUMBER,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": "en"},
                "components": [
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": p} for p in params],
                    }
                ],
            },
        }
        headers = {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}", "Content-Type": "application/json"}

        response = requests.post(url, json=payload, headers=headers, timeout=10)
        if response.status_code >= 400:
            return False

        _record_sent(db, alert_key)
        return True
    except Exception:
        return False
    finally:
        db.close()
