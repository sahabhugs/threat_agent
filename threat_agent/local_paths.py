"""Reject non-local Windows paths before following filesystem redirects."""
import os
import stat
from pathlib import Path


def local_path(value):
    path = Path(os.path.abspath(Path(value).expanduser()))
    if os.name == 'nt':
        import ctypes

        if (len(path.drive) != 2 or path.drive[1] != ':'
                or ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3):
            raise ValueError('path must be on a fixed local drive')
        for entry in (*reversed(path.parents), path):
            try:
                attributes = entry.lstat().st_file_attributes
            except FileNotFoundError:
                break
            if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError('path must not traverse a Windows reparse point')
    return path.resolve()
