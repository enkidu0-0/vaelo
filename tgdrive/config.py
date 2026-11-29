"""Constants. API id/hash come from the environment or a git-ignored build file, never from the repo."""
import os

CHUNK_ENC = 524288                   # 512 KiB stored per chunk in Telegram
OVERHEAD = 12 + 16                   # AES-GCM nonce + tag
CHUNK_PLAIN = CHUNK_ENC - OVERHEAD   # 524260 plaintext bytes per chunk
CACHE_MAX_GB = 5
PREFETCH = 16                          # chunks prefetched ahead on sequential reads (measured: 8 -> 1.7 MB/s, 16 -> 2.2 MB/s)
UPLOAD_CONNECTIONS = 4               # extra TCP connections used for uploads (measured: 1 conn ~0.2 MB/s, 4 conns ~1.7 MB/s)
UPLOAD_PER_CONN = 2                  # 512 KiB parts in flight per connection
UPLOAD_WORKERS = UPLOAD_CONNECTIONS * UPLOAD_PER_CONN
# Telegram accepts at most 4000 x 512 KiB = 2,097,152,000 bytes per upload (8000 with Premium). Bigger files are stored as
# several uploads ("parts") of PART_CHUNKS chunks each. The env override is for tests/dev checks only.
UPLOAD_PARALLEL_FILES = int(os.environ.get("TGDRIVE_UPLOAD_PARALLEL", "4"))  # (env override: dev/A-B tests)            # small files uploaded at the same time (one big file at a time: it already fills the line)
SMALL_FILE_ENC_MAX = 64 * 1024 * 1024  # above this a file is 'big': one big file uploads at a time
SMALL_BESIDE_BIG = 2                   # small files that may upload next to a big one (so they don't wait for it)
PART_CHUNKS = int(os.environ.get("TGDRIVE_PART_CHUNKS", "3990"))
PART_BYTES = PART_CHUNKS * CHUNK_ENC
FUSE_LIB = "/usr/local/lib/libfuse-t.dylib"
from . import paths as _paths

_DEV = _paths.DEV
VOLNAME = "Vaelo Dev" if _DEV else "Vaelo"          # the name shown in Finder
def _service() -> str:
    if not _DEV:
        return "Vaelo"
    try:                                                  # a dev .app uses its OWN Keychain items: macOS ties each item to
        from . import _build_flags                        # the program that made it, and asks for the login password when
        return getattr(_build_flags, "KEYCHAIN_SERVICE", None) or "TGDrive-dev"   # a different program reads it
    except ImportError:
        return "TGDrive-dev"


KEYCHAIN_SERVICE = _service()

# Telegram limits counted on the ENCRYPTED size: 4000 parts of 512 KiB (8000 with Premium, confirm in Phase 6)
LIMIT_FREE = 4000 * 524288          # Telegram's limit for ONE upload (kept for reference; files can be bigger now: multi-part)
LIMIT_PREMIUM = 8000 * 524288
MAX_FILE_ENC = 1 << 40               # largest file the drive accepts (1 TiB): a sanity cap, the Mac's free disk space is the real limit


def api_credentials() -> tuple[int, str]:
    """TGDRIVE_API_ID / TGDRIVE_API_HASH env vars, else a git-ignored ./.env, else tgdrive/_secrets_build.py (baked into a built app)."""
    api_id, api_hash = os.environ.get("TGDRIVE_API_ID"), os.environ.get("TGDRIVE_API_HASH")
    if not (api_id and api_hash):                              # running from source: a git-ignored .env in the project folder
        from pathlib import Path
        env = Path(__file__).resolve().parent.parent / ".env"
        if env.exists():
            vals = {k.strip(): v.strip().strip('"').strip("'") for k, v in
                    (l.split("=", 1) for l in env.read_text().splitlines() if "=" in l and not l.startswith("#"))}
            api_id = vals.get("TGDRIVE_API_ID") or vals.get("API_ID")
            api_hash = vals.get("TGDRIVE_API_HASH") or vals.get("API_HASH")
    if not (api_id and api_hash):
        try:
            from . import _secrets_build as b
            api_id, api_hash = str(b.API_ID), b.API_HASH
        except ImportError:
            raise RuntimeError("missing telegram api credentials: set TGDRIVE_API_ID and TGDRIVE_API_HASH "
                               "(a free pair from https://my.telegram.org - see README.md)")
    return int(api_id), api_hash
