"""Small user settings (JSON next to the drive database). The daemon reads cache_limit_gb at start."""
import json
import os

from . import config, paths

DEFAULTS = {"cache_limit_gb": config.CACHE_MAX_GB,
            "free_space_after_upload": True,     # native drive: drop the Mac copy once a file is safely in Telegram
            "upload_limit_mbs": 0}              # upload speed cap in MB/s (1 MB = 1,000,000 bytes); 0 = full speed
_PATH = lambda: paths.APP_SUPPORT / "settings.json"


def load() -> dict:
    try:
        return {**DEFAULTS, **json.loads(_PATH().read_text())}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(**kw) -> dict:
    cur = {**load(), **kw}
    tmp = str(_PATH()) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cur, f)
    os.replace(tmp, _PATH())
    return cur


def cache_limit_bytes() -> int:
    gb = load().get("cache_limit_gb", config.CACHE_MAX_GB)
    return int(max(1, min(200, float(gb))) * 1024**3)


UPLOAD_LIMIT_CHOICES = (0, 0.5, 1, 2, 4)       # MB/s offered in Settings (0 = off)


def upload_limit_bytes() -> int:
    """Bytes per second uploads may use in total; 0 = no limit."""
    try:
        mbs = float(load().get("upload_limit_mbs", 0) or 0)
    except (TypeError, ValueError):
        return 0
    return int(max(0.0, min(1000.0, mbs)) * 1_000_000)
