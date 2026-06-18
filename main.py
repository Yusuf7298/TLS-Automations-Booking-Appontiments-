"""
main.py
-------
Entry point for the TLS Contact appointment bot.

Orchestrates the full lifecycle:
  1. Start browser, log in, select applicant, reach booking page.
  2. Loop:
       a. Scan current month + next N months for availability.
       b. If any slot is found, attempt to book it (falling back to
          other slots if one fails).
       c. On success, notify and stop (or keep going, configurable
          below via CONTINUE_AFTER_BOOKING).
       d. On session expiry, transparently re-login and resume.
       e. Sleep a random interval (config.REFRESH_MIN/MAX_SECONDS)
          before the next cycle.
  3. Handle Ctrl+C and fatal errors gracefully, always notifying.

Run with:
    python main.py
"""

from __future__ import annotations

import logging
import random
import signal
import sys
import time
from datetime import datetime, timedelta
from types import FrameType
from typing import Optional

from config import SETTINGS
from notifier import Notifier
from tls_bot import (
    FatalBotError,
    SessionExpiredError,
    TLSContactBot,
)

# If True, the bot keeps running and looking for additional /better
# slots even after a successful booking. If False (default), it stops
# right after the first successful booking.
CONTINUE_AFTER_BOOKING = False


def setup_logging() -> None:
    level = getattr(logging, SETTINGS.log_level.upper(), logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    file_handler = logging.FileHandler(SETTINGS.log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)


logger = logging.getLogger("tls_bot.main")


class GracefulShutdown:
    """Catches SIGINT/SIGTERM so we can clean up the browser and notify before exiting."""

    def __init__(self) -> None:
        self.shutdown_requested = False
        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

    def _handle_signal(self, signum: int, frame: Optional[FrameType]) -> None:
        logger.info("Received shutdown signal (%s). Will stop after the current step.", signum)
        self.shutdown_requested = True


def random_refresh_delay() -> float:
    return random.uniform(SETTINGS.refresh_min_seconds, SETTINGS.refresh_max_seconds)


def run() -> None:
    setup_logging()

    problems = SETTINGS.validate()
    for problem in problems:
        logger.warning("Config check: %s", problem)

    notifier = Notifier()
    notifier.notify_started()

    if SETTINGS.dry_run:
        logger.warning(
            "DRY_RUN mode is ENABLED. The bot will navigate all the way to the final "
            "confirm button but will NOT click it. Set DRY_RUN=false to allow real bookings."
        )

    shutdown = GracefulShutdown()
    start_time = datetime.now()
    max_runtime = (
        timedelta(hours=SETTINGS.max_runtime_hours) if SETTINGS.max_runtime_hours > 0 else None
    )

    cycle_number = 0

    with TLSContactBot(notifier=notifier) as bot:
        # ------------------------------------------------------------
        # Initial setup: login, applicant selection, reach booking page
        # ------------------------------------------------------------
        try:
            bot.login()
            bot.select_applicant()
            bot.navigate_to_booking_page()
        except FatalBotError as exc:
            logger.error("Fatal error during initial setup: %s", exc)
            notifier.notify_fatal_error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected error during initial setup.")
            notifier.notify_fatal_error(f"Unexpected error during setup: {exc}")
            return

        # ------------------------------------------------------------
        # Main polling loop
        # ------------------------------------------------------------
        while not shutdown.shutdown_requested:
            cycle_number += 1

            if max_runtime and (datetime.now() - start_time) > max_runtime:
                logger.info("Reached MAX_RUNTIME_HOURS limit (%.1fh). Stopping.", SETTINGS.max_runtime_hours)
                break

            logger.info("=== Cycle %d: refreshing and scanning for availability ===", cycle_number)

            try:
                bot.ensure_logged_in()
                bot.navigate_to_booking_page()

                reference = bot.try_book_any_available_slot(SETTINGS.max_slot_attempts_per_cycle)

                if reference:
                    notifier.notify_booking_reached_confirmation(reference, dry_run=SETTINGS.dry_run)
                    logger.info("Booking cycle complete. Reference: %s", reference)

                    if not CONTINUE_AFTER_BOOKING:
                        logger.info("CONTINUE_AFTER_BOOKING is False — stopping bot after successful booking.")
                        break
                else:
                    logger.info("No availability found, or could not successfully book any slot this cycle.")

            except SessionExpiredError:
                logger.info("Session expired mid-cycle — re-logging in and retrying this cycle.")
                try:
                    bot.login()
                    bot.select_applicant()
                    bot.navigate_to_booking_page()
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Re-login after session expiry failed.")
                    notifier.notify_fatal_error(f"Re-login after session expiry failed: {exc}")
                    break
                continue  # retry this cycle fresh on the next loop iteration

            except FatalBotError as exc:
                logger.error("Fatal error encountered: %s", exc)
                notifier.notify_fatal_error(str(exc))
                break

            except Exception as exc:  # noqa: BLE001
                # Catch-all so a single bad cycle (network blip, unexpected
                # popup, etc) doesn't crash the whole long-running bot.
                logger.exception("Unexpected error during cycle %d. Will retry next cycle.", cycle_number)
                notifier.notify_booking_failed(f"Unexpected error in cycle {cycle_number}: {exc}")

            if shutdown.shutdown_requested:
                break

            delay = random_refresh_delay()
            logger.info("Sleeping for %.1f seconds before next cycle...", delay)
            _interruptible_sleep(delay, shutdown)

    notifier.notify_stopped(reason="shutdown requested" if shutdown.shutdown_requested else "loop ended")
    logger.info("Bot has stopped.")


def _interruptible_sleep(seconds: float, shutdown: GracefulShutdown) -> None:
    """Sleep in small increments so a shutdown signal is honored promptly."""
    end_time = time.monotonic() + seconds
    while time.monotonic() < end_time and not shutdown.shutdown_requested:
        time.sleep(min(1.0, end_time - time.monotonic()))


if __name__ == "__main__":
    run()
