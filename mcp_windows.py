"""Native volume and reparse inspection for MCP filesystem policy 1.0.0."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
import sys
from pathlib import PureWindowsPath


def _usb(kernel, letter):
    # IOCTL_STORAGE_QUERY_PROPERTY, StorageDeviceProperty, BusType (offset 28).
    kernel.CreateFileW.restype = w.HANDLE
    handle = kernel.CreateFileW("\\\\.\\" + letter + ":", 0, 3, None, 3, 0, None)
    if handle == w.HANDLE(-1).value:
        return False
    try:
        data = c.create_string_buffer(1024)
        count = w.DWORD()
        ok = kernel.DeviceIoControl(w.HANDLE(handle), 0x2D1400, bytes(12), 12,
                                    data, len(data), c.byref(count), None)
        return bool(ok and count.value >= 32 and int.from_bytes(data[28:32], "little") == 7)
    finally:
        kernel.CloseHandle(w.HANDLE(handle))


def profile_path(path):
    """Expand only the current profile's verified 8.3 prefix, never a child alias."""
    profile = os.getenv("USERPROFILE")
    if not profile or "~" not in str(path):
        return path
    home = type(path)(profile)
    if not home.is_absolute() or len(home.drive) != 2 or not home.parts[1:]:
        return path
    buf = c.create_unicode_buffer(32768)
    length = c.windll.kernel32.GetShortPathNameW(str(home), buf, len(buf))
    if 0 < length < len(buf):
        short = type(path)(buf.value)
        if path.is_relative_to(short):
            return home / path.relative_to(short)
    return path


def volumes():
    kernel = c.windll.kernel32
    drives = {}
    mask = kernel.GetLogicalDrives()
    for n in range(26):
        if not mask & (1 << n):
            continue
        letter = chr(65 + n)
        name = letter + ":"
        target = c.create_unicode_buffer(4096)
        if not kernel.QueryDosDeviceW(name, target, len(target)):
            continue
        if not target.value.lower().startswith("\\device\\harddiskvolume"):
            continue  # Reject SUBST and network redirectors before opening a volume.
        kind = kernel.GetDriveTypeW(name + "\\")
        if kind in (2, 3):
            external = letter != "C" and name != os.getenv("SystemDrive", "C:").upper()
            drives[letter] = "usb" if external and (kind == 2 or _usb(kernel, letter)) else "local"
    roots = {k: os.getenv(k) for k in ("USERPROFILE", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA")}
    for key, value in roots.items():
        if value and value[0].upper() in drives:
            roots[key] = str(profile_path(PureWindowsPath(value)))
    return drives, roots


def attributes(path):
    """FindFirstFile reports the tag itself even for non-name cloud reparses."""
    kernel = c.windll.kernel32
    kernel.FindFirstFileW.restype = w.HANDLE
    result = []
    parent = PureWindowsPath(path.anchor)
    for name in path.parts[1:]:
        parent /= name
        data = w.WIN32_FIND_DATAW()
        handle = kernel.FindFirstFileW("\\\\?\\" + str(parent), c.byref(data))
        if handle == w.HANDLE(-1).value:
            if kernel.GetLastError() in (2, 3):
                break
            raise OSError("attributes")
        kernel.FindClose(w.HANDLE(handle))
        attrs = data.dwFileAttributes
        tag = data.dwReserved0 if attrs & 0x400 else 0
        if name.casefold() != data.cFileName.casefold():
            raise OSError("short alias")
        result.append((attrs, tag, data.nFileSizeHigh << 32 | data.nFileSizeLow))
        if attrs & 0x400 and not cloud(tag):
            break  # Do not even probe descendants of a redirect.
    return result


def cloud(tag):
    return tag & 0xffff0fff == 0x9000001a


if __name__ == "__main__":
    # Private WSL bridge. Requests are JSON data, never commands or options.
    for line in sys.stdin:
        try:
            arg = json.loads(line)
            response = volumes() if arg is None else attributes(PureWindowsPath(arg))
        except (OSError, ValueError):
            response = None
        print(json.dumps(response), flush=True)
