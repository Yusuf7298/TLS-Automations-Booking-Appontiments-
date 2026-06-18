"""
notifier.py
-----------
Sends notifications about bot activity. Primary channel is Telegram
(via the Bot API's sendMessage / sendPhoto endpoints, called directly
over HTTPS with `requests` — no extra SDK dependency needed).

If Telegram is not configured (missing token/chat id), notifications
are simply logged locally so the bot keeps running without crashing.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import requests

from config import SETTINGS

logger = logging.getLogger("tls_bot.notifier")

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}/{method}"


class Notifier:
    """Thin wrapper around the Telegram Bot API with graceful local fallback."""

    def __init__(self, bot_token: str = SETTINGS.telegram_bot_token, chat_id: str = SETTINGS.telegram_chat_id):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.enabled = bool(bot_token and chat_id)

        if not self.enabled:
            logger.warning(
                "Telegram notifier is NOT configured (TELEGRAM_BOT_TOKEN / "
                "TELEGRAM_CHAT_ID missing). Notifications will only be logged."
            )

    def _post(self, method: str, payload: dict, files: Optional[dict] = None) -> bool:
        url = TELEGRAM_API_BASE.format(token=self.bot_token, method=method)
        try:
            response = requests.post(url, data=payload, files=files, timeout=15)
            if response.status_code != 200:
                logger.error(
                    "Telegram API call to '%s' failed: status=%s body=%s",
                    method,
                    response.status_code,
                    response.text[:500],
                )
                return False
            return True
        except requests.RequestException as exc:
            logger.error("Telegram API call to '%s' raised an exception: %s", method, exc)
            return False

    def send(self, message: str) -> bool:
        """Send a plain text message. Always logs locally regardless of outcome."""
        logger.info("NOTIFICATION: %s", message)

        if not self.enabled:
            return False

        return self._post(
            "sendMessage",
            {
                "chat_id": self.chat_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    def send_photo(self, photo_path: Path, caption: str = "") -> bool:
        """Send a screenshot/image alongside an optional caption."""
        logger.info("NOTIFICATION (photo): %s | caption=%s", photo_path, caption)

        if not self.enabled:
            return False

        if not photo_path.exists():
            logger.error("Cannot send photo notification, file does not exist: %s", photo_path)
            return False

        with open(photo_path, "rb") as fh:
            return self._post(
                "sendPhoto",
                {"chat_id": self.chat_id, "caption": caption},
                files={"photo": fh},
            )

    # ------------------------------------------------------------------
    # Convenience helpers for specific bot events
    # ------------------------------------------------------------------
    def notify_slot_found(self, date_str: str, time_str: str) -> None:
        self.send(f"🔎 <b>Slot found</b>\nDate: {date_str}\nTime: {time_str}\nAttempting to book now…")

    def notify_booking_reached_confirmation(self, reference: str, dry_run: bool) -> None:
        mode = "DRY RUN — not actually confirmed" if dry_run else "LIVE"
        self.send(
            f"✅ <b>Reached booking confirmation page</b> ({mode})\n"
            f"Reference: {reference or 'N/A'}\n"
            f"Please verify your TLS Contact account."
        )

    def notify_booking_failed(self, reason: str) -> None:
        self.send(f"⚠️ <b>Booking attempt failed</b>\nReason: {reason}")

    def notify_session_expired(self) -> None:
        self.send("🔄 Session expired — bot is re-logging in automatically.")

    def notify_fatal_error(self, error: str) -> None:
        self.send(f"🛑 <b>Bot stopped due to a fatal error</b>\n{error}")

    def notify_started(self) -> None:
        self.send("🤖 TLS Contact appointment bot started.")

    def notify_stopped(self, reason: str = "manual stop") -> None:
        self.send(f"🛑 TLS Contact appointment bot stopped ({reason}).")

    def notify_manual_action_required(self, action: str) -> None:
        self.send(f"⚠️ <b>Manual Action Required</b>\n{action}")
