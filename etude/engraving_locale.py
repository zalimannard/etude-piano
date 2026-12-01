"""Keep Verovio's numeric I/O independent of the GNOME session locale."""

import ctypes
import locale
import os
from contextlib import contextmanager

# POSIX locale handles. setlocale() would also affect GTK, MIDI and audio threads.
_libc = ctypes.CDLL(None, use_errno=True)
_handle = ctypes.c_void_p
_libc.uselocale.argtypes = [_handle]
_libc.uselocale.restype = _handle
_libc.duplocale.argtypes = [_handle]
_libc.duplocale.restype = _handle
_libc.newlocale.argtypes = [ctypes.c_int, ctypes.c_char_p, _handle]
_libc.newlocale.restype = _handle
_libc.freelocale.argtypes = [_handle]
_libc.freelocale.restype = None


def checked(handle):
    if not handle:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return handle


@contextmanager
def engraving_numbers():
    previous = checked(_libc.uselocale(None))
    copy = checked(_libc.duplocale(previous))
    local = _libc.newlocale(1 << locale.LC_NUMERIC, b"C", copy)
    if not local:
        error = ctypes.get_errno()
        _libc.freelocale(copy)
        raise OSError(error, os.strerror(error))
    try:
        checked(_libc.uselocale(local))
        try:
            yield
        finally:
            checked(_libc.uselocale(previous))
    finally:
        _libc.freelocale(local)
