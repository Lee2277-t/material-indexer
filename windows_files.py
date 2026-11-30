import os
from contextlib import contextmanager


if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 1
    FILE_SHARE_DELETE = 4
    OPEN_EXISTING = 3
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000


@contextmanager
def hold_against_writes(path):
    if os.name != 'nt':
        yield
        return
    # Refuse existing writers and block new writers while allowing our same-volume rename.
    handle = create_file(str(path), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, None,
                         OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle == INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        close_handle(handle)
