"""One process at a time may talk to Telegram with the user's session."""
import os
import sys

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class AlreadyRunning(Exception):
    pass


def _try_lock(fd: int) -> bool:
    """True when this process now holds the lock. The lock goes away by itself when the process dies."""
    if sys.platform == "win32":
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)           # one byte at offset 0 is enough to be the lock
            return True
        except OSError:
            return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


class ProcessLock:
    def __init__(self, path):
        self.path, self.fd = str(path), None

    def acquire(self) -> "ProcessLock":
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        if not _try_lock(fd):
            os.close(fd)
            raise AlreadyRunning("another vaelo process is using this telegram session") from None
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, str(os.getpid()).encode())
        self.fd = fd
        return self

    def release(self) -> None:
        if self.fd is not None:
            try:
                _unlock(self.fd)
                os.close(self.fd)
            finally:
                self.fd = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *a):
        self.release()
