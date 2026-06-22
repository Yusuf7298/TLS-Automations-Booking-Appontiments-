"""
tls_bot.py
----------
Core Playwright automation logic for the TLS Contact appointment bot:

- Login / session management (including auto re-login on expiry)
- Applicant profile selection
- Navigation to the appointment booking page
- Calendar scanning across N months for available days
- Slot detection and booking attempts with fallback to the next slot
- Screenshot-on-error for debugging

This module is intentionally selector-driven (see config.SELECTORS) so
that adapting it to your specific country's TLS Contact portal markup
does not require touching the control-flow logic below.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from playwright.sync_api import (
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from config import SETTINGS, SELECTORS
from notifier import Notifier

logger = logging.getLogger("tls_bot.core")


class SessionExpiredError(Exception):
    """Raised when the bot detects it has been logged out mid-operation."""


class BookingFailedError(Exception):
    """Raised when a specific slot booking attempt fails (slot taken, etc)."""


class FatalBotError(Exception):
    """Raised for unrecoverable errors that should stop the bot entirely."""


@dataclass
class Slot:
    """Represents a single bookable appointment slot."""
    date_str: str
    time_str: str
    element_index: int  # position within the current slot list, for re-querying


def retry(times: int = SETTINGS.max_action_retries, base_delay: float = SETTINGS.retry_backoff_base_seconds):
    """
    Decorator that retries a function on generic exceptions with
    exponential backoff. Does NOT catch SessionExpiredError or
    FatalBotError — those need to bubble up for special handling.
    """
    def decorator(func):
        def wrapper(self, *args, **kwargs):
            last_exc: Optional[Exception] = None
            for attempt in range(1, times + 1):
                try:
                    return func(self, *args, **kwargs)
                except (SessionExpiredError, FatalBotError):
                    raise
                except Exception as exc:  # noqa: BLE001 - intentional broad catch for retry
                    last_exc = exc
                    delay = base_delay * (2 ** (attempt - 1))
                    logger.warning(
                        "Attempt %s/%s for '%s' failed: %s. Retrying in %.1fs...",
                        attempt, times, func.__name__, exc, delay,
                    )
                    try:
                        self._screenshot(f"retry_{func.__name__}_fail_attempt_{attempt}")
                    except Exception:
                        pass
                    time.sleep(delay)
            logger.error("All %s attempts for '%s' failed.", times, func.__name__)
            raise last_exc  # type: ignore[misc]
        return wrapper
    return decorator


class TLSContactBot:
    """
    Encapsulates a single browser session against TLS Contact and all
    the high-level operations needed to find and book an appointment.
    """

    def __init__(self, notifier: Optional[Notifier] = None):
        self.notifier = notifier or Notifier()
        self._playwright: Optional[Playwright] = None
        self._context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self._logged_in = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Launch the browser and create a fresh context/page."""
        logger.info("Launching browser (headless=%s)...", SETTINGS.headless)
        self._playwright = sync_playwright().start()
        browser = self._playwright.firefox.launch(
            headless=SETTINGS.headless,
            slow_mo=SETTINGS.slow_mo_ms,
        )

        storage_state = None
        if SETTINGS.storage_state_path.exists():
            logger.info("Found existing storage state at %s, will try to reuse session.", SETTINGS.storage_state_path)
            storage_state = str(SETTINGS.storage_state_path)

        proxy = {"server": SETTINGS.proxy_server} if SETTINGS.proxy_server else None

        self._context = browser.new_context(
            user_agent=SETTINGS.user_agent,
            storage_state=storage_state,
            viewport={"width": 1366, "height": 900},
            proxy=proxy, # type: ignore
        )
        self._context.set_default_timeout(SETTINGS.browser_timeout_ms)
        self.page = self._context.new_page()

    def stop(self) -> None:
        """Persist session state and tear down the browser cleanly."""
        try:
            if self._context:
                self._context.storage_state(path=str(SETTINGS.storage_state_path))
                self._context.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Error while saving storage state / closing context: %s", exc)
        finally:
            if self._playwright:
                self._playwright.stop()
            logger.info("Browser closed.")

    def __enter__(self) -> "TLSContactBot":
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    def _screenshot(self, label: str) -> Path:
        """Capture and save a full-page screenshot for debugging purposes."""
        SETTINGS.screenshot_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = SETTINGS.screenshot_dir / f"{timestamp}_{label}.png"
        try:
            assert self.page is not None
            self.page.screenshot(path=str(path), full_page=True)
            logger.debug("Saved screenshot: %s", path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to capture screenshot '%s': %s", label, exc)
        return path

    def _is_session_expired(self) -> bool:
        """Check if the session has expired by looking for specific markers on the page."""
        assert self.page is not None
        try:
            marker = self.page.locator(SELECTORS["session_expired_marker"])
            return marker.count() > 0 and marker.first.is_visible()
        except Exception:  # noqa: BLE001
            return False

    def _dismiss_cookie_banner_if_present(self) -> None:
        """Click the 'Accept' button on cookie consent banners if they appear."""
        assert self.page is not None
        try:
            btn = self.page.locator(SELECTORS["cookie_accept_button"])
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click()
                logger.debug("Dismissed cookie/consent banner.")
        except Exception as exc:  # noqa: BLE001
            logger.debug("No cookie banner to dismiss (or failed harmlessly): %s", exc)

    def _wait_for_cloudflare(self) -> None:
        """Pause execution and notify the user if a Cloudflare challenge or hard block is detected."""
        assert self.page is not None
        while True:
            try:
                blocked_marker = self.page.locator(SELECTORS.get("cloudflare_blocked_marker", "text=Sorry, you have been blocked"))
                if blocked_marker.count() > 0 and blocked_marker.first.is_visible():
                    self._screenshot("cloudflare_blocked")
                    raise FatalBotError("Cloudflare has hard-blocked this session (Sorry, you have been blocked). You cannot proceed. Try changing your IP.")

                marker = self.page.locator(SELECTORS["cloudflare_marker"])
                if marker.count() > 0 and marker.first.is_visible():
                    logger.info("Please complete Cloudflare verification in the opened browser window.")
                    self.notifier.notify_manual_action_required("Cloudflare verification detected. Please solve it in the browser.")
                    marker.first.wait_for(state="hidden", timeout=0)
                    logger.info("Cloudflare verification completed. Resuming.")
                else:
                    break
            except FatalBotError:
                raise
            except Exception:
                break

    def _log_navigation(self, action, *args, **kwargs):
        """Execute a page navigation action (e.g. click, goto), logging the URL before and after."""
        assert self.page is not None
        before_url = self.page.url
        logger.debug("URL before navigation: %s", before_url)
        res = action(*args, **kwargs)
        self._wait_for_cloudflare()
        after_url = self.page.url
        logger.debug("URL after navigation: %s", after_url)
        return res

    # ------------------------------------------------------------------
    # Debugging Utilities
    # ------------------------------------------------------------------
    def _debug_state(self, step_name: str) -> None:
        """Log the current URL, page title, and the first 500 characters of the page text if debug mode is active."""
        if not SETTINGS.debug_mode:
            return
        assert self.page is not None
        logger.debug("--- DEBUG STATE: %s ---", step_name)
        logger.debug("URL: %s", self.page.url)
        try:
            logger.debug("Title: %s", self.page.title())
            text = self.page.locator("body").inner_text()
            logger.debug("Text (first 500): %s", text[:500].replace('\n', ' '))
        except Exception as e:
            logger.debug("Failed to extract title/text: %s", e)

    def _debug_screenshot(self, step_name: str) -> None:
        """Take a screenshot tagged with the given step name if debug mode is active."""
        if not SETTINGS.debug_mode:
            return
        self._screenshot(f"debug_{step_name}")

    def _dump_dom(self, step_name: str) -> None:
        """Dump the full HTML and extract interactive elements (buttons, links, forms) to a file for analysis."""
        if not SETTINGS.debug_mode:
            return
        assert self.page is not None
        try:
            buttons = self.page.locator("button").evaluate_all(
                "els => els.map(e => ({text: e.innerText, id: e.id, class: e.className}))"
            )
            links = self.page.locator("a").evaluate_all(
                "els => els.map(e => ({text: e.innerText, href: e.href, id: e.id, class: e.className}))"
            )
            forms = self.page.locator("form").evaluate_all(
                "els => els.map(e => ({id: e.id, class: e.className, action: e.action}))"
            )
            
            logger.debug("DOM dump for '%s': Found %d buttons, %d links, %d forms.", step_name, len(buttons), len(links), len(forms))
            logger.debug("Buttons: %s", buttons)
            logger.debug("Links: %s", links)
            logger.debug("Forms: %s", forms)

            out_dir = Path("debug_html")
            out_dir.mkdir(exist_ok=True)
            html_path = out_dir / f"dom_dump_{step_name}.html"
            html_path.write_text(self.page.content(), encoding="utf-8")
            logger.debug("Saved HTML to %s", html_path)
        except Exception as e:
            logger.debug("Failed to dump DOM for %s: %s", step_name, e)

    def _handle_country_selection(self) -> None:
        """Handle the global country selection portal if it appears."""
        assert self.page is not None
        residence_text = self.page.get_by_text("Choose the France visa application centre", exact=False)
        if residence_text.count() > 0 and residence_text.first.is_visible():
            logger.info("Country selection portal detected. Selecting '%s'...", SETTINGS.target_country)
            try:
                # The dropdown might say "Choose from"
                combo = self.page.get_by_text("Choose from", exact=False)
                if combo.count() > 0:
                    combo.first.click()
                else:
                    # Fallback to combobox role
                    self.page.get_by_role("combobox").first.click()
                
                time.sleep(0.5)
                self.page.keyboard.type(SETTINGS.target_country)
                time.sleep(0.5)
                self.page.keyboard.press("Enter")
                time.sleep(1)

                confirm_btn = self.page.get_by_role("button", name=re.compile(r"confirm", re.IGNORECASE))
                if confirm_btn.count() > 0:
                    self._log_navigation(confirm_btn.first.click)
                    self.page.wait_for_load_state("networkidle")
                    logger.info("Country selected successfully.")
                else:
                    logger.warning("Could not find 'Confirm' button!")
            except Exception as e:
                logger.warning("Failed during country selection: %s", e)
                self._debug_screenshot("country_selection_failed")
                self._dump_dom("country_selection_failed")

    def _handle_center_selection(self) -> None:
        """Handle the 'Select your Visa Application Centre' page."""
        assert self.page is not None
        try:
            time.sleep(2) # Allow map or list to render
            center_text = self.page.get_by_text("Select your Visa Application Centre", exact=False)
            if center_text.count() > 0 and center_text.first.is_visible():
                logger.info("Center selection portal detected. Selecting '%s'...", SETTINGS.target_city)
                
                # Attempt to click the city name on the map or list
                city_element = self.page.get_by_text(SETTINGS.target_city, exact=False)
                if city_element.count() > 0:
                    city_element.first.click()
                    time.sleep(1)
                else:
                    # Fallback to search box
                    search_box = self.page.get_by_role("textbox")
                    if search_box.count() > 0:
                        search_box.first.fill(SETTINGS.target_city)
                        search_btn = self.page.get_by_role("button", name="Search")
                        if search_btn.count() > 0:
                            search_btn.first.click()
                            time.sleep(1)
                            # Assume it auto-selected or is now the only one visible to click
                            first_result = self.page.get_by_text(SETTINGS.target_city, exact=False)
                            if first_result.count() > 0:
                                first_result.first.click()
                                time.sleep(1)

                # Click Continue/Confirm
                continue_btn = self.page.locator("button, a").filter(has_text=re.compile(r"continue|confirm", re.IGNORECASE))
                if continue_btn.count() > 0:
                    self._log_navigation(continue_btn.first.click)
                    self.page.wait_for_load_state("networkidle")
                    logger.info("Center selected successfully.")
                else:
                    logger.warning("Could not find 'Continue' button after selecting center!")
        except Exception as e:
            logger.warning("Failed during center selection: %s", e)
            self._debug_screenshot("center_selection_failed")
            self._dump_dom("center_selection_failed")

    def _handle_center_homepage_login(self) -> None:
        """Handle clicking the 'LOG IN' button on the specific center's homepage."""
        assert self.page is not None
        try:
            time.sleep(2) # Allow page to render
            # Look for the "LOG IN" link in the top nav
            login_link = self.page.locator("a, button").filter(has_text=re.compile(r"^\s*log\s*in\s*$", re.IGNORECASE))
            if login_link.count() > 0 and login_link.first.is_visible():
                logger.info("Center homepage detected. Clicking 'LOG IN'...")
                self._log_navigation(login_link.first.click)
                self.page.wait_for_load_state("networkidle")
            else:
                # Fallback to broader text search
                login_link_alt = self.page.get_by_text("Log in", exact=False)
                if login_link_alt.count() > 0 and login_link_alt.first.is_visible():
                    logger.info("Center homepage detected. Clicking 'LOG IN' (fallback)...")
                    self._log_navigation(login_link_alt.first.click)
                    self.page.wait_for_load_state("networkidle")
        except Exception as e:
            logger.debug("No center homepage 'LOG IN' button found or needed: %s", e)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    @retry()
    def login(self) -> None:
        logger.debug("Entering login()")
        assert self.page is not None
        
        self._debug_state("before_login")
        self._debug_screenshot("before_login")
        
        logger.info("Navigating to login page: %s", SETTINGS.tls_login_url)
        self._log_navigation(self.page.goto, SETTINGS.tls_login_url, wait_until="networkidle")
        self._dismiss_cookie_banner_if_present()
        
        self._handle_country_selection()
        self._handle_center_selection()
        self._handle_center_homepage_login()

        # If reused storage state already has us logged in, the email
        # input may simply not be present — detect and short-circuit.
        email_input = self.page.locator(SELECTORS["login_email_input"])
        try:
            # Wait for the JS framework to render the login form
            email_input.first.wait_for(state="visible", timeout=10000)
        except PlaywrightTimeoutError:
            pass

        if email_input.count() == 0 or not email_input.first.is_visible():
            self._wait_for_cloudflare()
            logger.info("No login form detected; assuming existing session is still valid.")
            self._logged_in = True
            logger.debug("Exiting login()")
            return

        logger.info("Filling login form for %s", SETTINGS.tls_email)
        email_input.first.fill(SETTINGS.tls_email)
        self.page.locator(SELECTORS["login_password_input"]).first.fill(SETTINGS.tls_password)

        # Handle reCAPTCHA if present
        captcha_frames = self.page.locator("iframe[src*='recaptcha']")
        if captcha_frames.count() > 0:
            logger.info("reCAPTCHA detected! Please solve it manually in the browser window.")
            logger.info("The bot will automatically click 'Login' once the CAPTCHA is solved.")
            self.notifier.notify_manual_action_required("reCAPTCHA detected on login page. Please solve it in the browser.")
            try:
                # Wait until the hidden g-recaptcha-response textarea has a value
                self.page.wait_for_function(
                    "() => { const el = document.querySelector('[name=\"g-recaptcha-response\"]'); return el && el.value.length > 0; }",
                    timeout=0
                )
                logger.info("reCAPTCHA response detected. Proceeding to login.")
                time.sleep(1)  # Brief pause before clicking to ensure frontend state is updated
            except Exception as e:
                logger.warning("Error waiting for reCAPTCHA: %s", e)

        self._log_navigation(self.page.locator(SELECTORS["login_submit_button"]).first.click)
        self.page.wait_for_load_state("networkidle")
        self._debug_state("after_login")
        self._debug_screenshot("after_login")
        error_banner = self.page.locator(SELECTORS["login_error_banner"])
        if error_banner.count() > 0 and error_banner.first.is_visible():
            error_text = error_banner.first.inner_text().strip()
            self._screenshot("login_error")
            raise FatalBotError(f"Login failed: {error_text}")

        # Still on a login-looking page? Treat as failure.
        if self.page.locator(SELECTORS["login_email_input"]).count() > 0:
            self._screenshot("login_stuck")
            raise BookingFailedError("Login appears to have not progressed past the login form.")

        self._logged_in = True
        logger.info("Login successful.")
        logger.debug("Exiting login()")

    def ensure_logged_in(self) -> None:
        """Call before any operation that requires an active session."""
        logger.debug("Entering ensure_logged_in()")
        if not self._logged_in or self._is_session_expired():
            logger.info("Session not active or expired — (re)logging in.")
            self.notifier.notify_session_expired()
            self._logged_in = False
            self.login()
        logger.debug("Exiting ensure_logged_in()")

    @retry()
    def select_applicant(self, applicant_name: str = SETTINGS.applicant_name) -> None:
        """
        Select an existing applicant profile by (partial, case-insensitive)
        name match. Assumes login() has already navigated past the login
        form, possibly landing on an applicant list / dashboard page.
        """
        logger.debug("Entering select_applicant()")
        assert self.page is not None
        self.ensure_logged_in()

        self._debug_state("before_applicant_selection")
        self._debug_screenshot("before_applicant_selection")

        if SETTINGS.tls_dashboard_url:
            logger.info("Navigating directly to dashboard URL: %s", SETTINGS.tls_dashboard_url)
            self._log_navigation(self.page.goto, SETTINGS.tls_dashboard_url, wait_until="domcontentloaded")

        logger.info("Looking for applicant matching '%s'...", applicant_name)
        
        target = self.page.get_by_text(applicant_name, exact=False)
        
        try:
            # Wait up to 10 seconds for the application list to load and the applicant text to appear
            target.first.wait_for(state="visible", timeout=10000)
        except PlaywrightTimeoutError:
            pass
        
        if target.count() == 0:
            self._screenshot("applicant_not_found")
            self._dump_dom("applicant_not_found")
            raise FatalBotError(
                f"Could not find an applicant profile matching '{applicant_name}'. "
                "Check APPLICANT_NAME env var. HTML dumped to debug_html."
            )

        # Found the text node. Find its closest container (row, card, etc.)
        container = target.first.locator("xpath=ancestor::*[contains(@class, 'row') or contains(@class, 'card') or name()='tr']").first
        
        if container.count() > 0:
            logger.info("Found applicant inside a container (tr/card).")
            # Look for action buttons inside this container
            select_btn = container.locator("button, a").filter(has_text=re.compile(r"select|manage|continue", re.IGNORECASE))
            if select_btn.count() > 0:
                self._log_navigation(select_btn.first.click)
            else:
                self._log_navigation(container.click)
        else:
            logger.info("No explicit container found. Clicking the applicant element directly.")
            self._log_navigation(target.first.click)

        self.page.wait_for_load_state("networkidle")
        logger.info("Applicant profile selected.")
        
        self._debug_state("after_applicant_selection")
        self._debug_screenshot("after_applicant_selection")
        logger.debug("Exiting select_applicant()")

    def _handle_additional_services(self) -> None:
        """Handle the 'Select one or more additional service(s)' page if it appears."""
        assert self.page is not None
        logger.info("Additional services page detected.")
        if SETTINGS.target_service:
            logger.info("Attempting to select service: '%s'", SETTINGS.target_service)
            service_el = self.page.get_by_text(SETTINGS.target_service, exact=False)
            if service_el.count() > 0:
                container = service_el.first.locator("xpath=ancestor::*[contains(@class, 'card') or name()='label' or contains(@class, 'service') or contains(@class, 'box')]").first
                if container.count() > 0:
                    container.click()
                else:
                    service_el.first.click()
                time.sleep(1)
            else:
                logger.warning("Could not find service '%s' on the page.", SETTINGS.target_service)
        else:
            logger.info("No TARGET_SERVICE defined, proceeding without selecting extra services.")
            
        continue_btn = self.page.get_by_role("button", name=re.compile(r"continue", re.IGNORECASE))
        if continue_btn.count() > 0:
            self._log_navigation(continue_btn.first.click)
            self.page.wait_for_load_state("networkidle")
        else:
            logger.warning("Could not find Continue button on services page.")

    def _step_through_wizard_to_calendar(self) -> None:
        """Step through the wizard pages (Applicant Info -> Method -> Services -> Booking) until calendar is reached."""
        assert self.page is not None
        for step in range(5):
            time.sleep(2)
            
            # 1. Are we at the calendar?
            calendar = self.page.locator(SELECTORS["calendar_container"])
            if calendar.count() > 0 and calendar.first.is_visible():
                logger.info("Reached appointment calendar.")
                break
                
            # 2. Are we at "Select one or more additional service(s)"?
            services_header = self.page.get_by_text("Select one or more additional service(s)", exact=False)
            if services_header.count() > 0 and services_header.first.is_visible():
                self._handle_additional_services()
                continue
                
            # 3. Old behavior: maybe there's a specific "Book appointment" link?
            book_link = self.page.locator(SELECTORS["book_appointment_link"])
            if book_link.count() > 0 and book_link.first.is_visible():
                logger.info("Found 'Book appointment' link. Clicking it...")
                self._log_navigation(book_link.first.click)
                self.page.wait_for_load_state("networkidle")
                continue
                
            # 4. Are we at some other wizard page with a "Continue" button?
            continue_btn = self.page.get_by_role("button", name=re.compile(r"^\s*(continue|confirm|next)\s*$", re.IGNORECASE))
            if continue_btn.count() > 0 and continue_btn.first.is_visible():
                logger.info("Wizard step detected. Clicking 'Continue'...")
                self._log_navigation(continue_btn.first.click)
                self.page.wait_for_load_state("networkidle")
                continue
            
            # If nothing matched, stop stepping
            break

    @retry()
    def navigate_to_booking_page(self) -> None:
        logger.debug("Entering navigate_to_booking_page()")
        assert self.page is not None
        self.ensure_logged_in()

        self._debug_state("before_appointment_page")
        self._debug_screenshot("before_appointment_page")

        self._step_through_wizard_to_calendar()

        self.page.wait_for_selector(SELECTORS["calendar_container"], timeout=SETTINGS.browser_timeout_ms)
        logger.info("Reached appointment booking / calendar page.")
        
        self._debug_state("after_appointment_page")
        self._debug_screenshot("after_appointment_page")
        logger.debug("Exiting navigate_to_booking_page()")

    # ------------------------------------------------------------------
    # Calendar scanning
    # ------------------------------------------------------------------
    def get_current_month_label(self) -> str:
        """Extract the text label of the currently displayed month (e.g., 'June 2026')."""
        assert self.page is not None
        try:
            # We look for the actively selected month, which often has a specific class or aria attribute
            active_month = self.page.locator("[class*='active'], [aria-current='true'], [class*='selected'], h2, h3").filter(has_text=re.compile(r"^(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}$", re.IGNORECASE))
            if active_month.count() > 0:
                return active_month.first.inner_text().strip()
            # fallback to explicit selector
            return self.page.locator(SELECTORS["calendar_month_label"]).first.inner_text().strip()
        except Exception:  # noqa: BLE001
            return "Unknown month"

    def go_to_next_month(self) -> bool:
        """Click 'next month'. Returns False if the button is disabled/absent."""
        assert self.page is not None
        
        # 1. Try standard next buttons
        next_btn = self.page.locator("button.fc-next-button, button.next, [aria-label*='Next'], [aria-label*='next']")
        if next_btn.count() > 0 and next_btn.first.is_visible():
            try:
                if not next_btn.first.is_disabled():
                    next_btn.first.click()
                    self.page.wait_for_load_state("networkidle")
                    time.sleep(0.5)
                    return True
            except Exception:
                pass

        # 2. Try computing the next month based on the current label
        current_label = self.get_current_month_label()
        if current_label and current_label != "Unknown month":
            import datetime
            try:
                # Parse 'June 2026'
                dt = datetime.datetime.strptime(current_label.strip(), "%B %Y")
                next_month = dt.month + 1
                next_year = dt.year
                if next_month > 12:
                    next_month = 1
                    next_year += 1
                next_dt = datetime.datetime(next_year, next_month, 1)
                next_label = next_dt.strftime("%B %Y")
                
                # Look for this exact text (e.g. 'July 2026') and click it
                next_month_el = self.page.get_by_text(next_label, exact=True)
                if next_month_el.count() > 0 and next_month_el.first.is_visible():
                    next_month_el.first.click()
                    self.page.wait_for_load_state("networkidle")
                    time.sleep(0.5)
                    return True
            except Exception as e:
                logger.debug("Could not compute/click next month by label: %s", e)

        return False

    def get_available_days(self) -> List[str]:
        """Return a list of locator-friendly identifiers/text for available days in the current month view."""
        assert self.page is not None
        days = self.page.locator(SELECTORS["calendar_available_day"])
        count = days.count()
        labels = []
        for i in range(count):
            try:
                labels.append(days.nth(i).inner_text().strip())
            except Exception:  # noqa: BLE001
                labels.append(f"day_index_{i}")
        return labels

    def scan_months_for_availability(self, months_to_check: int = SETTINGS.months_to_check) -> List[dict]:
        """
        Walk forward through `months_to_check` months (including the
        current one), recording which months have at least one
        available day, and how many.

        Returns a list of dicts: [{"month": str, "available_day_count": int}, ...]
        """
        logger.debug("Entering scan_months_for_availability()")
        assert self.page is not None
        self.ensure_logged_in()

        results = []
        for month_idx in range(months_to_check):
            month_label = self.get_current_month_label()
            available_days = self.get_available_days()
            logger.info(
                "Month %d/%d ('%s'): %d available day(s).",
                month_idx + 1, months_to_check, month_label, len(available_days),
            )
            results.append({"month": month_label, "available_day_count": len(available_days)})

            if month_idx < months_to_check - 1:
                advanced = self.go_to_next_month()
                if not advanced:
                    logger.info("No further months available to navigate to; stopping scan early.")
                    break

        logger.debug("Exiting scan_months_for_availability()")
        return results

    # ------------------------------------------------------------------
    # Slot detection & booking
    # ------------------------------------------------------------------
    def find_first_available_day_in_current_month(self) -> Optional[int]:
        """Return the index (within the available-day locator set) of the first available day, or None."""
        assert self.page is not None
        days = self.page.locator(SELECTORS["calendar_available_day"])
        return 0 if days.count() > 0 else None

    @retry()
    def open_slots_for_day(self, day_index: int) -> List[Slot]:
        """Click an available day and return the list of bookable time slots found."""
        logger.debug("Entering open_slots_for_day()")
        assert self.page is not None
        days = self.page.locator(SELECTORS["calendar_available_day"])
        if day_index >= days.count():
            raise BookingFailedError(f"Day index {day_index} no longer present (page may have changed).")

        day_label = days.nth(day_index).inner_text().strip()
        days.nth(day_index).click()
        self.page.wait_for_selector(SELECTORS["slot_list_container"], timeout=SETTINGS.browser_timeout_ms)

        slot_locators = self.page.locator(SELECTORS["slot_item"])
        slots: List[Slot] = []
        for i in range(slot_locators.count()):
            try:
                time_text = slot_locators.nth(i).inner_text().strip()
            except Exception:  # noqa: BLE001
                time_text = f"slot_{i}"
            slots.append(Slot(date_str=day_label, time_str=time_text, element_index=i))

        logger.info("Day '%s' has %d open slot(s).", day_label, len(slots))
        logger.debug("Exiting open_slots_for_day()")
        return slots

    def attempt_book_slot(self, slot: Slot) -> str:
        """
        Try to book a specific slot through to the confirmation page.

        Returns the confirmation reference string on success (may be
        empty if the page doesn't expose one). Raises BookingFailedError
        if the slot turns out to be unavailable or another recoverable
        problem occurs, so the caller can move on to the next slot.
        """
        logger.debug("Entering attempt_book_slot()")
        assert self.page is not None
        self.ensure_logged_in()

        logger.info("Attempting to book slot: %s %s", slot.date_str, slot.time_str)
        self.notifier.notify_slot_found(slot.date_str, slot.time_str)

        slot_locators = self.page.locator(SELECTORS["slot_item"])
        if slot.element_index >= slot_locators.count():
            raise BookingFailedError("Slot list changed before we could click it (likely taken already).")

        target = slot_locators.nth(slot.element_index)

        try:
            select_btn = target.locator(SELECTORS["slot_select_button"])
            if select_btn.count() > 0:
                select_btn.first.click()
            else:
                target.click()
        except PlaywrightTimeoutError as exc:
            raise BookingFailedError(f"Timed out clicking slot: {exc}") from exc

        self.page.wait_for_load_state("networkidle")

        if self._is_session_expired():
            raise SessionExpiredError("Session expired while attempting to book a slot.")

        # Some flows ask for an applicant confirmation checkbox before proceeding.
        checkbox = self.page.locator(SELECTORS["applicant_confirm_checkbox"])
        if checkbox.count() > 0:
            try:
                if not checkbox.first.is_checked():
                    checkbox.first.check()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not interact with applicant confirm checkbox: %s", exc)

        proceed_btn = self.page.locator(SELECTORS["proceed_button"])
        if proceed_btn.count() > 0:
            proceed_btn.first.click()
            self.page.wait_for_load_state("networkidle")

        # Check whether the slot was rejected (e.g. "no longer available" toast/banner).
        error_banner = self.page.locator(SELECTORS["login_error_banner"])  # reused generic error style
        if error_banner.count() > 0 and error_banner.first.is_visible():
            error_text = error_banner.first.inner_text().strip()
            raise BookingFailedError(f"Slot rejected by site: {error_text}")

        final_confirm = self.page.locator(SELECTORS["final_confirm_button"])
        if final_confirm.count() == 0:
            self._screenshot("no_confirm_button")
            raise BookingFailedError("Could not find a final confirmation button on this page.")

        if SETTINGS.dry_run:
            logger.warning(
                "DRY_RUN is enabled — stopping just before clicking the final confirm "
                "button. No real booking will be made."
            )
            self._screenshot("dry_run_pre_confirm")
            logger.debug("Exiting attempt_book_slot()")
            return "DRY_RUN_NO_BOOKING_MADE"

        final_confirm.first.click()
        self.page.wait_for_load_state("networkidle")

        confirmation_marker = self.page.locator(SELECTORS["confirmation_page_marker"])
        if confirmation_marker.count() == 0 or not confirmation_marker.first.is_visible():
            self._screenshot("confirmation_not_detected")
            raise BookingFailedError(
                "After clicking confirm, the expected confirmation page marker was not found. "
                "Booking status is uncertain — check your account manually."
            )

        reference = ""
        ref_locator = self.page.locator(SELECTORS["confirmation_reference_text"])
        if ref_locator.count() > 0:
            try:
                reference = ref_locator.first.inner_text().strip()
            except Exception:  # noqa: BLE001
                pass

        self._screenshot("booking_confirmed")
        logger.info("Booking confirmed! Reference: %s", reference or "(none found)")
        logger.debug("Exiting attempt_book_slot()")
        return reference

    def try_book_any_available_slot(self, max_attempts: int = SETTINGS.max_slot_attempts_per_cycle) -> Optional[str]:
        """
        High-level orchestration for a single detection cycle:
        Loop through up to `months_to_check` months. In each, find the 
        first available day, open its slots, and try booking them until 
        one succeeds or attempts run out.
        """
        assert self.page is not None
        
        attempts = 0
        
        for month_idx in range(SETTINGS.months_to_check):
            month_label = self.get_current_month_label()
            logger.info("Checking month %d/%d ('%s') for available days...", month_idx + 1, SETTINGS.months_to_check, month_label)
            
            day_index = self.find_first_available_day_in_current_month()
            
            if day_index is not None:
                try:
                    slots = self.open_slots_for_day(day_index)
                except BookingFailedError as exc:
                    logger.warning("Could not open slots for the available day: %s", exc)
                    slots = []

                for slot in slots:
                    if attempts >= max_attempts:
                        logger.info("Reached max_slot_attempts_per_cycle (%d); stopping this cycle.", max_attempts)
                        return None
                    attempts += 1
                    try:
                        reference = self.attempt_book_slot(slot)
                        return reference
                    except SessionExpiredError:
                        raise  # let the caller handle re-login and retry the whole cycle
                    except BookingFailedError as exc:
                        logger.warning(
                            "Slot %s %s failed (%d/%d attempts this cycle): %s",
                            slot.date_str, slot.time_str, attempts, max_attempts, exc,
                        )
                        self.notifier.notify_booking_failed(str(exc))
                        continue
            
            # If no slots found or booking attempts failed in this month, advance
            if month_idx < SETTINGS.months_to_check - 1:
                logger.info("No slots booked in '%s'. Advancing to next month...", month_label)
                advanced = self.go_to_next_month()
                if not advanced:
                    logger.info("No further months available to navigate to; stopping scan.")
                    break

        return None
