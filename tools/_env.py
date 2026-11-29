"""Dev tools: make TGDRIVE_API_ID / TGDRIVE_API_HASH available. Order: already in the environment, else a git-ignored `.env`
file in the project folder (lines like TGDRIVE_API_ID=123456). Get your own free pair at https://my.telegram.org."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load() -> None:
    if os.environ.get("TGDRIVE_API_ID") and os.environ.get("TGDRIVE_API_HASH"):
        return
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                k = k.strip()
                k = k if k.startswith("TGDRIVE_") else "TGDRIVE_" + k          # accept API_ID= too
                if k in ("TGDRIVE_API_ID", "TGDRIVE_API_HASH"):
                    os.environ.setdefault(k, v.strip().strip('"').strip("'"))
    if not (os.environ.get("TGDRIVE_API_ID") and os.environ.get("TGDRIVE_API_HASH")):
        sys.exit("Telegram API credentials missing: set TGDRIVE_API_ID / TGDRIVE_API_HASH or put them in ./.env "
                 "(free from https://my.telegram.org).")
