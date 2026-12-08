"""Windows volume discovery and stable source-path resolution."""
import ctypes
from ctypes import wintypes as win
import os
from pathlib import Path

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
DRIVE_TYPES = {2: "removable", 3: "fixed"}
BUS_TYPES = {1: "SCSI", 3: "ATA", 4: "IEEE 1394", 7: "USB", 8: "RAID", 11: "SATA",
             12: "SD", 13: "MMC", 14: "Virtual", 15: "File-backed virtual", 17: "NVMe"}


def api(name, result, *arguments):
    function = getattr(kernel, name)
    function.argtypes = arguments
    function.restype = result
    return function


drive_mask = api("GetLogicalDrives", win.DWORD)
drive_type = api("GetDriveTypeW", win.UINT, win.LPCWSTR)
mount_path = api("GetVolumePathNameW", win.BOOL, win.LPCWSTR, win.LPWSTR, win.DWORD)
volume_name = api("GetVolumeNameForVolumeMountPointW", win.BOOL, win.LPCWSTR,
                  win.LPWSTR, win.DWORD)
disk_space = api("GetDiskFreeSpaceExW", win.BOOL, win.LPCWSTR,
                 *([ctypes.POINTER(ctypes.c_ulonglong)] * 3))
disk_info = api("GetVolumeInformationW", win.BOOL, win.LPCWSTR, win.LPWSTR, win.DWORD,
                win.LPDWORD, win.LPDWORD, win.LPDWORD, win.LPWSTR, win.DWORD)
open_device = api("CreateFileW", win.HANDLE, win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID,
                  win.DWORD, win.DWORD, win.HANDLE)
device_io = api("DeviceIoControl", win.BOOL, win.HANDLE, win.DWORD, win.LPVOID, win.DWORD,
                win.LPVOID, win.DWORD, win.LPDWORD, win.LPVOID)
close_handle = api("CloseHandle", win.BOOL, win.HANDLE)
set_thread_error_mode = api("SetThreadErrorMode", win.BOOL, win.DWORD, win.LPDWORD)
INVALID_HANDLE = ctypes.c_void_p(-1).value


def guid_at(root):
    result = ctypes.create_unicode_buffer(128)
    return result.value if volume_name(str(root), result, len(result)) else None


def source_identity(directory):
    mount = ctypes.create_unicode_buffer(32768)
    if mount_path(str(directory), mount, len(mount)):
        guid = guid_at(mount.value)
        if guid:
            relative = os.path.relpath(directory, mount.value)
            return f"{guid.casefold()}|{relative.casefold()}", guid
    return f"path|{os.path.normcase(str(directory))}", None


def drive_roots():
    mask = drive_mask()
    for number in range(26):
        if mask & (1 << number):
            root = f"{chr(65 + number)}:\\"
            kind = drive_type(root)
            if kind in DRIVE_TYPES:
                yield root, kind


def mounted_roots():
    """Get current GUID-to-drive mappings without opening file directories."""
    return {guid.casefold(): root for root, _ in drive_roots() if (guid := guid_at(root))}


def bus_type(root):
    handle = open_device("\\\\.\\" + root[:2], 0, 7, None, 3, 0, None)
    if handle in (INVALID_HANDLE, None):
        return None
    try:
        # StorageDeviceProperty with a standard query.
        query = (ctypes.c_uint32 * 3)(0, 0, 0)
        output = ctypes.create_string_buffer(1024)
        returned = win.DWORD()
        if device_io(handle, 0x002D1400, query, ctypes.sizeof(query),
                     output, len(output), ctypes.byref(returned), None) and returned.value >= 32:
            return BUS_TYPES.get(int.from_bytes(output.raw[28:32], "little"))
    finally:
        close_handle(handle)
    return None


def available_volumes():
    previous_mode = win.DWORD()
    changed = set_thread_error_mode(1, ctypes.byref(previous_mode))
    try:
        for root, kind in drive_roots():
            free, capacity = ctypes.c_ulonglong(), ctypes.c_ulonglong()
            if not disk_space(root, ctypes.byref(free), ctypes.byref(capacity), None):
                continue
            label, fs, serial = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(261), win.DWORD()
            disk_info(root, label, len(label), ctypes.byref(serial), None, None, fs, len(fs))
            guid = guid_at(root)
            bus = bus_type(root)
            yield dict(id=guid.casefold() if guid else f"path|{root.casefold()}", root=root,
                       label=label.value, capacity_bytes=capacity.value, free_bytes=free.value,
                       guid=guid, filesystem=fs.value or None, kind=DRIVE_TYPES[kind], bus=bus,
                       external=bus == "USB" or kind == 2)
    finally:
        if changed:
            set_thread_error_mode(previous_mode.value, None)


def source_root(identity, recorded_directory, mounts=None):
    original = Path(recorded_directory)
    volume, sep, relative = identity.partition("|")
    if not sep:
        return None
    if volume == "path":
        if original.is_dir() and source_identity(original)[0] == identity:
            return original
        return None
    if original.is_dir() and source_identity(original)[0] == identity:
        return original
    roots = mounted_roots() if mounts is None else mounts
    if volume in roots:
        parts = Path(relative).parts
        recorded_tail = Path(*original.parts[-len(parts):]) if parts else Path(".")
        candidate = Path(roots[volume]) / (
            recorded_tail if str(recorded_tail).casefold() == relative.casefold() else relative
        )
        if candidate.is_dir() and source_identity(candidate)[0] == identity:
            return candidate.resolve()
    return None


def original_file(root, relative):
    if root is None:
        return None
    candidate = root / relative
    try:
        resolved = candidate.resolve(strict=True)
        if (not candidate.is_symlink() and resolved.is_file()
                and resolved.is_relative_to(root.resolve(strict=True))
                and source_identity(resolved.parent)[1] == source_identity(root)[1]):
            return resolved
    except OSError:
        pass
    return None
