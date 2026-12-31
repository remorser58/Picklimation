"""Private gateway state shared by setup, the ledger and the local bridges."""
import os
from pathlib import Path
import secrets

import host_os


def directory(path, *, create=False):
    """Reject links in the path before creating or trusting a state directory."""
    path = Path(path).absolute()
    existing = path
    if create:
        while not os.path.lexists(existing) and existing != existing.parent:
            existing = existing.parent
    if ".." in path.parts or not host_os.plain(existing):
        raise host_os.NotPrivate(f"Choose an absolute directory without links for {path}.")
    if not create and not path.is_dir():
        raise FileNotFoundError(path)
    host_os.private_directory(path)


def publish(path, data, *, create=False, verify=None):
    """Flush private bytes, close the handle, then publish in one step beside the destination."""
    directory(path.parent)
    temp = path.with_name(f".{path.stem}-{secrets.token_hex(16)}.tmp")
    fd = host_os.create_private(temp)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if verify is not None:
            verify()
        if create:
            os.link(temp, path)
        else:
            if os.path.lexists(path):
                host_os.check_private(path)
            host_os.replace_file(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    host_os.sync_folder(path.parent)
