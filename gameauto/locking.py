"""OS-held desktop lock; crashing does not leave a stale PID lock behind."""
import getpass
import hashlib
import os
import tempfile
from pathlib import Path


class InstanceLock:
    def __init__(self, path=None):
        user = hashlib.sha256(getpass.getuser().encode()).hexdigest()[:12]
        self.path = Path(path or Path(tempfile.gettempdir()) / f"gameauto-{user}.lock")
        self.stream = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open("a+b")
        if self.stream.tell() == 0:
            self.stream.write(b"0")
            self.stream.flush()
        self.stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.stream.close()
            self.stream = None
            raise RuntimeError("已有 GameAuto 任务占用桌面，请先停止它") from exc

    def release(self):
        if self.stream:
            self.stream.close()
            self.stream = None
