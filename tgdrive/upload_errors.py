"""Why an upload failed, in words a person understands, and whether trying again later can fix it on its own.

Transient = the internet or Telegram is having a moment (no connection, timeouts, "wait N seconds", Telegram server
errors). Those are retried forever with growing pauses and never shown as a problem: the file is safe on this Mac and
goes up once the connection is back. Everything else is shown in Finder and the menu bar after a few tries.
Telethon is not imported here (the tests use a fake Telegram): its errors are recognised by class name and `.message`.
"""
import errno

_TRANSIENT_NAMES = {"FloodWaitError", "FloodPremiumWaitError", "SlowModeWaitError", "ServerError", "RpcCallFailError",
                    "TimedOutError", "InterdcCallErrorError", "InterdcCallRichErrorError", "AuthLost",
                    "IncompleteReadError", "InvalidBufferError", "FileChanged"}
_NET_ERRNOS = {errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ECONNRESET,
               errno.ECONNREFUSED, errno.ECONNABORTED, errno.ETIMEDOUT, errno.EPIPE, errno.ENOTCONN}
MISSING = "its copy on this mac is missing. copy it in again."


def is_transient(e: BaseException) -> bool:
    if type(e).__name__ in _TRANSIENT_NAMES:
        return True
    if isinstance(e, (ConnectionError, TimeoutError)):
        return True
    if isinstance(e, OSError) and e.errno in _NET_ERRNOS:
        return True
    return type(e).__name__ == "gaierror"                    # DNS lookup failed: offline


def explain(e: BaseException) -> str:
    """One short lowercase sentence (Vaelo's UI style) for the menu bar, Finder and the notification."""
    if isinstance(e, FileNotFoundError):
        return MISSING
    if isinstance(e, PermissionError):
        return "vaelo isn't allowed to read its copy on this mac."
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return "this mac's disk is full. free some space and try again."
    if isinstance(e, OSError):
        return "vaelo couldn't read its copy on this mac."
    code = getattr(e, "message", None)
    if isinstance(code, str) and code.isupper():              # a Telegram error such as FILE_PARTS_INVALID
        return f"telegram refused it ({code.lower()})."
    return f"something went wrong ({type(e).__name__}). it's still safe on this mac."
