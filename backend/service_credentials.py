"""Read bounded, private Linux service credentials provided by systemd."""
import os
import stat
import sys
from pathlib import Path


def read_systemd_credential(name, maximum):
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if sys.platform != "linux" or not directory or not Path(directory).is_absolute():
        raise ValueError("The Linux service credential directory is unavailable.")
    path = Path(directory) / name
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        permissions = os.fstat(source.fileno())
        if not stat.S_ISREG(permissions.st_mode) or permissions.st_mode & 0o077:
            raise ValueError("The Linux service credential must be private.")
        value = source.read(maximum + 1)
    if not value or len(value) > maximum:
        raise ValueError("Invalid Linux service credential size.")
    return value
