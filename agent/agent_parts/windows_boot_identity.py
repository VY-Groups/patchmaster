"""Opt-in native Windows boot identity for independently attested reconciliation.

SystemBootEnvironmentInformation (0x5a) returns a boot GUID on supported
Windows versions. Never fall back to wall clock, uptime, or process identity.
"""
import os
import uuid


def _decode_boot_id(raw, returned):
    if returned != 32 or len(raw) < returned:
        return None
    identity = uuid.UUID(bytes_le=raw[:16])
    if identity.int == 0:
        return None
    return "windows:" + str(identity)


def windows_boot_id():
    if os.name != "nt":
        return None
    try:
        import ctypes

        # LOAD_LIBRARY_SEARCH_SYSTEM32 prevents caller-directory DLL lookup.
        ntdll = ctypes.WinDLL("ntdll.dll", winmode=0x00000800)
        query = ntdll.NtQuerySystemInformation
        query.argtypes = (ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                          ctypes.POINTER(ctypes.c_uint32))
        query.restype = ctypes.c_int32
        raw = ctypes.create_string_buffer(32)
        returned = ctypes.c_uint32(0)
        status = query(0x5A, raw, ctypes.sizeof(raw), ctypes.byref(returned))
        if status != 0:
            return None
        return _decode_boot_id(raw.raw, returned.value)
    except (OSError, AttributeError, TypeError, ValueError):
        return None
