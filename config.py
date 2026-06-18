"""
config.py
---------
Centralized, environment-driven configuration for the TLS Contact
appointment bot.

Nothing in this file should contain secrets. All credentials and
sensitive values are pulled from environment variables (optionally
loaded from a local .env file via python-dotenv).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    # python-dotenv is optional; if it's not installed we just rely on
    # whatever environment variables are already exported in the shell.
    pass


def _get_env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.getenv(name, default)
    if required and not value:
        raise RuntimeError(
            f"Missing required environment variable '{name}'. "
            f"Set it in your shell or in a .env file."
        )
    return value or ""


def _get_env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise RuntimeError(f"Environment variable '{name}' must be an integer, got '{raw}'")


def _get_env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # ------------------------------------------------------------------
    # TLS Contact credentials & target
    # ------------------------------------------------------------------
    tls_email: str = field(default_factory=lambda: _get_env("TLS_EMAIL", required=True))
    tls_password: str = field(default_factory=lambda: _get_env("TLS_PASSWORD", required=True))

    # Target Country for Global Landing Page
    target_country: str = field(default_factory=lambda: _get_env("TARGET_COUNTRY", "Armenia"))
    target_city: str = field(default_factory=lambda: _get_env("TARGET_CITY", "Yerevan"))
    target_service: str = field(default_factory=lambda: _get_env("TARGET_SERVICE", ""))

    # Base login URL for your specific country/consulate portal.
    # Example: "https://visas-fr.tlscontact.com/visa/.../login"
    tls_login_url: str = field(
        default_factory=lambda: _get_env("TLS_LOGIN_URL", required=True)
    )

    # Optional: if the applicant list page isn't reached automatically
    # after login, set the direct URL here. Leave blank to let the bot
    # navigate via on-page links.
    tls_dashboard_url: str = field(default_factory=lambda: _get_env("TLS_DASHBOARD_URL", ""))

    # Full name (or partial, case-insensitive substring) of the
    # applicant profile to select when multiple profiles are listed.
    applicant_name: str = field(
        default_factory=lambda: _get_env("APPLICANT_NAME", required=True)
    )

    # ------------------------------------------------------------------
    # Booking behaviour
    # ------------------------------------------------------------------
    # If True (default), the bot will do everything up to and including
    # filling the final confirmation page, but will NOT click the final
    # "Confirm booking" button. This lets you validate the full pipeline
    # end-to-end without risking an unwanted real booking.
    dry_run: bool = field(default_factory=lambda: _get_env_bool("DRY_RUN", True))

    # How many calendar months ahead to check, starting from the
    # current month. Requirement asks for current + next 2 => 3 total.
    months_to_check: int = field(default_factory=lambda: _get_env_int("MONTHS_TO_CHECK", 3))

    # Random refresh interval bounds, in seconds.
    refresh_min_seconds: int = field(
        default_factory=lambda: _get_env_int("REFRESH_MIN_SECONDS", 80)
    )
    refresh_max_seconds: int = field(
        default_factory=lambda: _get_env_int("REFRESH_MAX_SECONDS", 120)
    )

    # How many distinct slots to attempt before giving up on a single
    # detection cycle (in case the first available slot fails to book).
    max_slot_attempts_per_cycle: int = field(
        default_factory=lambda: _get_env_int("MAX_SLOT_ATTEMPTS_PER_CYCLE", 5)
    )

    # Generic retry/backoff controls for transient errors (network
    # blips, slow page loads, etc).
    max_action_retries: int = field(default_factory=lambda: _get_env_int("MAX_ACTION_RETRIES", 3))
    retry_backoff_base_seconds: float = field(
        default_factory=lambda: float(_get_env("RETRY_BACKOFF_BASE_SECONDS", "2"))
    )

    # Maximum total runtime in hours before the bot stops itself
    # (0 = run indefinitely). Useful as a safety valve.
    max_runtime_hours: float = field(
        default_factory=lambda: float(_get_env("MAX_RUNTIME_HOURS", "0"))
    )

    # ------------------------------------------------------------------
    # Debugging
    # ------------------------------------------------------------------
    debug_mode: bool = field(default_factory=lambda: _get_env_bool("DEBUG_MODE", False))

    # ------------------------------------------------------------------
    # Browser / Playwright
    # ------------------------------------------------------------------
    headless: bool = field(default_factory=lambda: _get_env_bool("HEADLESS", True))
    browser_timeout_ms: int = field(
        default_factory=lambda: _get_env_int("BROWSER_TIMEOUT_MS", 30000)
    )
    slow_mo_ms: int = field(default_factory=lambda: _get_env_int("SLOW_MO_MS", 0))
    user_agent: str = field(
        default_factory=lambda: _get_env(
            "USER_AGENT",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
        )
    )

    # Proxy server URL (e.g., http://user:pass@proxy.com:8080)
    proxy_server: str = field(default_factory=lambda: _get_env("PROXY_SERVER", ""))

    # Where to persist browser storage state (cookies/localStorage) so
    # re-login after session expiry can sometimes be avoided entirely.
    storage_state_path: Path = field(
        default_factory=lambda: Path(_get_env("STORAGE_STATE_PATH", "storage_state.json"))
    )

    # Where to save debug screenshots on error.
    screenshot_dir: Path = field(
        default_factory=lambda: Path(_get_env("SCREENSHOT_DIR", "screenshots"))
    )

    # ------------------------------------------------------------------
    # Notifications (Telegram)
    # ------------------------------------------------------------------
    telegram_bot_token: str = field(default_factory=lambda: _get_env("TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: _get_env("TELEGRAM_CHAT_ID", ""))

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------
    log_level: str = field(default_factory=lambda: _get_env("LOG_LEVEL", "INFO"))
    log_file: Path = field(default_factory=lambda: Path(_get_env("LOG_FILE", "tls_bot.log")))

    def validate(self) -> List[str]:
        """Return a list of human-readable problems with the current config."""
        problems: List[str] = []

        if self.refresh_min_seconds <= 0 or self.refresh_max_seconds <= 0:
            problems.append("REFRESH_MIN_SECONDS and REFRESH_MAX_SECONDS must be positive.")
        if self.refresh_min_seconds > self.refresh_max_seconds:
            problems.append("REFRESH_MIN_SECONDS must be <= REFRESH_MAX_SECONDS.")
        if self.months_to_check < 1:
            problems.append("MONTHS_TO_CHECK must be at least 1.")
        if not self.telegram_bot_token or not self.telegram_chat_id:
            problems.append(
                "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set — notifications will be "
                "logged locally only, not sent to Telegram."
            )
        return problems


def load_settings() -> Settings:
    """Load and validate settings, exiting with a clear message on hard failure."""
    try:
        settings = Settings()
    except RuntimeError as exc:
        print(f"[CONFIG ERROR] {exc}", file=sys.stderr)
        sys.exit(1)

    settings.screenshot_dir.mkdir(parents=True, exist_ok=True)
    return settings


# A module-level singleton for convenience. Other modules can do:
#   from config import SETTINGS
SETTINGS = load_settings()


# ----------------------------------------------------------------------
# Selectors
# ----------------------------------------------------------------------
# TLS Contact's HTML structure differs by country portal and changes
# over time. These selectors are written against the common/general
# structure of TLS Contact portals as of mid-2025, but you MUST verify
# and adjust them against your specific country site using your
# browser's DevTools (right-click element -> Inspect) before relying
# on this bot for real bookings.
#
# Keeping them all in one place means a markup change only requires
# editing this dictionary, not the bot logic itself.
SELECTORS = {
    # --- Cloudflare ---
    "cloudflare_marker": "#challenge-running, .cf-turnstile, text=Verify that you are human, text=Checking if the site connection is secure",
    "cloudflare_blocked_marker": "text=Sorry, you have been blocked, .cf-error-code, text=Access denied",

    # --- Login page ---
    "login_email_input": "input[name='email'], input#email, input[type='email']",
    "login_password_input": "input[name='password'], input#password, input[type='password']",
    "login_submit_button": "button[type='submit'], button:has-text('Login'), button:has-text('Se connecter')",
    "login_error_banner": ".alert-danger, .error-message, [class*='error']",

    # --- Cookie / consent banner (common on EU-hosted sites) ---
    "cookie_accept_button": "button:has-text('Accept'), button:has-text('Accepter'), #onetrust-accept-btn-handler",

    # --- Applicant / dashboard page ---
    "applicant_list_item": "[class*='applicant'], .profile-card, tr.applicant-row",
    "applicant_name_text": ".applicant-name, .profile-name, td:first-child",
    "applicant_select_button": "button:has-text('Select'), a:has-text('Manage'), button:has-text('Continue')",

    # --- Navigation to appointment booking ---
    "book_appointment_link": "a:has-text('Book'), a:has-text('Appointment'), a:has-text('Prendre un rendez-vous')",

    # --- Calendar / month view ---
    "calendar_container": ".calendar, [class*='calendar'], table.month-view",
    "calendar_next_month_button": "button[aria-label='Next month'], .calendar-next, button:has-text('Next')",
    "calendar_month_label": ".calendar-title, .month-label, [class*='month-year']",
    "calendar_available_day": ".day.available, td.available, [class*='day'][class*='available']",
    "calendar_unavailable_day": ".day.disabled, td.disabled, [class*='day'][class*='unavailable']",

    # --- Time slot list (after selecting an available day) ---
    "slot_list_container": ".slot-list, [class*='time-slot-list'], ul.slots",
    "slot_item": ".slot, [class*='time-slot']:not([class*='disabled'])",
    "slot_item_disabled": ".slot.disabled, [class*='time-slot'][class*='disabled']",
    "slot_select_button": "button:has-text('Select'), button:has-text('Choose')",

    # --- Booking confirmation flow ---
    "applicant_confirm_checkbox": "input[type='checkbox']",
    "proceed_button": "button:has-text('Proceed'), button:has-text('Continue'), button:has-text('Next')",
    "final_confirm_button": "button:has-text('Confirm'), button:has-text('Confirm booking'), button[type='submit']",
    "confirmation_page_marker": "h1:has-text('Confirmation'), h1:has-text('Booking confirmed'), .confirmation-number",
    "confirmation_reference_text": ".confirmation-number, [class*='reference']",

    # --- Session expiry indicators ---
    "session_expired_marker": "text=session has expired, text=Session expired, text=Please log in again",
}
