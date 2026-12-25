"""Read and write one Windows Credential Manager entry. Used on the PC only. Never prints a value."""
import ctypes as ct
from ctypes import wintypes as wt


class _C(ct.Structure):
    _fields_ = [("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR), ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
                ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ct.c_void_p), ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD),
                ("Attributes", ct.c_void_p), ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR)]


def _api():
    return ct.WinDLL("Advapi32.dll", use_last_error=True)


def read(name: str) -> str:
    api, p = _api(), ct.POINTER(_C)()
    if not api.CredReadW(name, 1, 0, ct.byref(p)):
        if ct.get_last_error() == 1168:
            return ""
        raise SystemExit("Credential Manager refused the read.")
    try:
        return ct.string_at(p.contents.CredentialBlob, p.contents.CredentialBlobSize).decode("utf-16-le")
    finally:
        api.CredFree(p)


def write(name: str, value: str) -> None:
    raw = value.encode("utf-16-le")
    buf = ct.create_string_buffer(raw)
    c = _C(Type=1, TargetName=name, UserName="publisher", CredentialBlobSize=len(raw), CredentialBlob=ct.addressof(buf), Persist=2)
    if not _api().CredWriteW(ct.byref(c), 0):
        raise SystemExit("Credential Manager refused the write.")
