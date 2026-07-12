#!/usr/bin/env bash
# Sets up biosimilar.py to run daily via cron.
# Run this yourself when you're ready: ./install.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
CRON_TIME="0 6 * * *"
SNAPSHOT_DIR="$HOME/.biosimilars"
CRON_CMD="$VENV_DIR/bin/python $SCRIPT_DIR/biosimilar.py >> $SNAPSHOT_DIR/run.log 2>&1"
REQUIRED_ENV_VARS=(GEMINI_API_KEY EMAIL_FROM GMAIL_APP_PASSWORD EMAIL_TO)

# A shell `export` doesn't survive a new session, and cron never sources .bashrc/.profile
# at all - a .env file next to the script is the durable way to hand these vars to this
# installer (biosimilar.py loads the same file itself, see _load_dotenv()).
if [[ -f "$SCRIPT_DIR/.env" ]]; then
    echo "==> Loading environment variables from .env"
    set -a
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/.env"
    set +a
fi

echo "==> Creating virtualenv at $VENV_DIR"
python3 -m venv "$VENV_DIR"

echo "==> Installing Playwright and the Gemini SDK"
"$VENV_DIR/bin/pip" install --quiet playwright google-genai

echo "==> Downloading Chromium"
"$VENV_DIR/bin/python" -m playwright install chromium

echo "==> Installing Chromium's system dependencies (requires sudo)"
sudo "$VENV_DIR/bin/python" -m playwright install-deps

mkdir -p "$SNAPSHOT_DIR"

echo "==> Registering daily cron job (6:00 AM)"
if crontab -l 2>/dev/null | grep -qF "$SCRIPT_DIR/biosimilar.py"; then
    echo "    Cron job already present, leaving it as-is."
else
    EXISTING_CRONTAB="$(crontab -l 2>/dev/null || true)"
    for var in "${REQUIRED_ENV_VARS[@]}"; do
        if [[ -n "${!var:-}" ]] && ! grep -qF "$var=" <<<"$EXISTING_CRONTAB"; then
            EXISTING_CRONTAB="$(printf '%s=%s\n%s' "$var" "${!var}" "$EXISTING_CRONTAB")"
        fi
    done
    printf '%s\n%s %s\n' "$EXISTING_CRONTAB" "$CRON_TIME" "$CRON_CMD" | crontab -
    echo "    Installed: $CRON_TIME $CRON_CMD"
fi

MISSING_ENV_VARS=()
for var in "${REQUIRED_ENV_VARS[@]}"; do
    [[ -z "${!var:-}" ]] && MISSING_ENV_VARS+=("$var")
done
if (( ${#MISSING_ENV_VARS[@]} )); then
    echo
    echo "==> WARNING: the following environment variables aren't set in this shell:"
    printf '        %s\n' "${MISSING_ENV_VARS[@]}"
    echo "    The summary/email steps will fail until cron can see them."
    echo "    Add them with: crontab -e, then add lines like: VAR_NAME=value"
fi

echo "==> Done. Snapshots and logs will be written to $SNAPSHOT_DIR"
