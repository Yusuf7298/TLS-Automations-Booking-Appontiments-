# TLS Appointment Automation Bot

A Python-based automation system built with Playwright for monitoring appointment availability, managing authenticated sessions, navigating appointment workflows, and sending real-time notifications.

## Setup

### 1. Create and activate a virtual environment

On Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation scripts, run:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Then activate the environment again.

### 2. Install Python dependencies

```powershell
pip install -r requirements.txt
```

### 3. Install Playwright browsers

The bot uses Firefox through Playwright:

```powershell
python -m playwright install firefox
```

### 4. Create a `.env` file

Create a `.env` file in the project root. Do not commit this file, because it contains credentials.

Minimum required values:

```env
TLS_EMAIL=your-email@example.com
TLS_PASSWORD=your-password
TLS_LOGIN_URL=https://visas-fr.tlscontact.com/
APPLICANT_NAME=Your Applicant Name
```

Recommended values:

```env
DRY_RUN=true
HEADLESS=false
MONTHS_TO_CHECK=3
REFRESH_MIN_SECONDS=80
REFRESH_MAX_SECONDS=120
MAX_SLOT_ATTEMPTS_PER_CYCLE=5
BROWSER_TIMEOUT_MS=30000
LOG_LEVEL=INFO
LOG_FILE=tls_bot.log
SCREENSHOT_DIR=screenshots
STORAGE_STATE_PATH=storage_state.json
```

Optional Telegram notifications:

```env
TELEGRAM_BOT_TOKEN=your-telegram-bot-token
TELEGRAM_CHAT_ID=your-telegram-chat-id
```

Optional target selection values:

```env
TARGET_COUNTRY=Armenia
TARGET_CITY=Yerevan
TARGET_SERVICE=
TLS_DASHBOARD_URL=
```

### 5. Start in dry-run mode

Keep `DRY_RUN=true` until you have confirmed the bot reaches the final confirmation page correctly. In dry-run mode, the bot navigates through the flow but does not click the final booking confirmation button.

Run the bot:

```powershell
python main.py
```

### 6. Debug page selectors when needed

TLS Contact page markup changes often. If login, applicant selection, or calendar detection fails, use the inspector:

```powershell
python inspect_page.py
```

Navigate manually in the opened browser, then press Enter in the terminal to save:

* `inspect_dump.html`
* `inspect_screenshot.png`

Use those files to update selectors in `config.py`.

## Common Checks

Run a syntax check:

```powershell
python -m compileall main.py config.py notifier.py tls_bot.py inspect_page.py
```

Check the latest bot logs:

```powershell
Get-Content tls_bot.log -Tail 100
```

Check failure screenshots:

```powershell
Get-ChildItem screenshots | Sort-Object LastWriteTime -Descending
```

## Running Safely

* Use `DRY_RUN=true` first.
* Use `HEADLESS=false` while testing so you can see browser behavior.
* Confirm `APPLICANT_NAME` exactly matches the visible applicant profile text.
* If Cloudflare blocks the browser session, the bot cannot continue until access is restored.
* Review the target website's terms of service before running automated workflows.

## Features

* Automated login and session management
* Applicant profile selection
* Appointment availability monitoring
* Multi-month calendar scanning
* Automatic slot selection and booking workflow
* Randomized refresh intervals
* Session expiration detection and recovery
* Telegram notifications
* Screenshot capture and debugging tools
* Detailed logging and error handling
* Local deployment support

## Tech Stack

* Python 3.14.5
* Playwright
* Firefox Browser Automation
* Telegram Bot API
* dotenv Configuration
* Logging & Retry Framework

## Disclaimer

This project is intended for appointment monitoring and workflow automation within authorized user accounts. Users are responsible for complying with the target website's terms of service and applicable regulations.
