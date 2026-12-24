"""Local advisory lock. Keep the same inode across JSON replacements and crashes."""
from contextlib import contextmanager
import errno
import os
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def notebook_lock(directory, timeout=2.0):
    # Lock a byte beyond EOF on Windows. Closing the handle also releases the
    # lock on process exit. Never unlink the lock file or fall back to unlocked IO.
    path = directory / ".notebook.lock"
    if path.is_symlink():
        raise ValueError("invalid notebook lock")
    with path.open("a+b") as stream:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError("notebook lock busy") from exc
                time.sleep(0.01)
        yield
