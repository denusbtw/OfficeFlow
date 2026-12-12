"""Register the bot webhook with Telegram (ADR-0015).

Usage (from services/platform-api, with OFFICEFLOW_TELEGRAM_* set, mode=live):
    PYTHONPATH=. .venv/bin/python ../../scripts/telegram_set_webhook.py https://host/api/v1/telegram/webhook

Sends the configured secret as `secret_token`, so Telegram echoes it in every
update and the API rejects anything else. Prints Telegram's answer; never the token.
"""

import json
import sys

from app.core import telegram
from app.core.config import get_settings


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        print("usage: telegram_set_webhook.py https://<public host>/api/v1/telegram/webhook")
        return 2
    if get_settings().telegram_mode != "live":
        print("OFFICEFLOW_TELEGRAM_MODE must be 'live'")
        return 2
    print(json.dumps(telegram.set_webhook(sys.argv[1]), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
