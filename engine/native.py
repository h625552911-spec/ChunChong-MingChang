"""Read-only Windows driver metadata omitted by sounddevice's public API.

These calls use the x64 Windows ABI and the same DLL that sounddevice loaded.
Do not initialize an ASIO object just to enumerate devices.
"""

import ctypes as ct
import hashlib
import uuid

from .player import Device, RATE


def _method(obj, slot, result, *args):
    table = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
    return ct.WINFUNCTYPE(result, ct.c_void_p, *args)(table[slot])


def _endpoint_id(dll, index):
    # PaWasapi_GetIMMDevice returns a borrowed IMMDevice*. Its GetId()
    # allocates a string which belongs to the caller.
    obj = ct.c_void_p()
    if dll.PaWasapi_GetIMMDevice(index, ct.byref(obj)) or not obj.value:
        raise RuntimeError("无法读取 WASAPI 端点")
    value = ct.c_wchar_p()
    get_id = _method(obj, 5, ct.c_long, ct.POINTER(ct.c_wchar_p))
    if get_id(obj, ct.byref(value)) < 0 or not value:
        raise RuntimeError("无法读取 WASAPI 端点 ID")
    try:
        return value.value
    finally:
        ct.windll.ole32.CoTaskMemFree(value)


def _asio_clsid(name):
    import winreg

    matches = set()
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\ASIO") as root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            key = winreg.EnumKey(root, i)
            try:
                with winreg.OpenKey(root, key) as driver:
                    try:
                        desc = winreg.QueryValueEx(driver, "Description")[0]
                    except FileNotFoundError:
                        desc = key
                    if name.casefold() in (key.casefold(), desc.casefold()):
                        matches.add(str(uuid.UUID(winreg.QueryValueEx(driver, "CLSID")[0])))
            except (OSError, ValueError):
                continue
    if len(matches) != 1:
        raise RuntimeError("无法唯一匹配 ASIO 驱动注册项")
    return matches.pop()


def _read_clock(device):
    """Only on explicit play, before PortAudio could request a rate change."""
    # IASIO derives from IUnknown. The CLSID is also its interface ID.
    # PortAudio has initialized COM on this same thread. No buffer creation,
    # setters, control panel or start() on this temporary interface.
    if ct.sizeof(ct.c_void_p) != 8:
        raise RuntimeError("ASIO 时钟检查需要 64 位 Python")
    guid = (ct.c_byte * 16).from_buffer_copy(uuid.UUID(device.clsid).bytes_le)
    obj = ct.c_void_p()
    create = ct.windll.ole32.CoCreateInstance
    if create(guid, None, 1, guid, ct.byref(obj)) < 0 or not obj.value:
        raise RuntimeError("ASIO 驱动不可用，无法核实当前采样率")
    try:
        desktop = ct.WinDLL("user32").GetDesktopWindow
        desktop.restype = ct.c_void_p
        init = _method(obj, 3, ct.c_long, ct.c_void_p)
        if not init(obj, desktop()):
            raise RuntimeError("ASIO 驱动初始化失败，可能正在被其他程序占用")
        # Never pass stale channel selectors to PortAudio after a layout change.
        nin, nout = ct.c_long(), ct.c_long()
        channels = _method(obj, 9, ct.c_long, ct.POINTER(ct.c_long), ct.POINTER(ct.c_long))
        if (channels(obj, ct.byref(nin), ct.byref(nout)) != 0 or
                (nin.value, nout.value) != (len(device.inputs), len(device.outputs))):
            raise RuntimeError("ASIO 通道数量已变化或不可读取，请手动刷新")
        rate = ct.c_double()
        get_rate = _method(obj, 13, ct.c_long, ct.POINTER(ct.c_double))
        if get_rate(obj, ct.byref(rate)) != 0:
            raise RuntimeError("读取 ASIO 时钟失败，已取消播放")
        return rate.value
    finally:
        _method(obj, 2, ct.c_ulong)(obj)  # IUnknown::Release


def require_clock(device):
    if not device.clsid or _asio_clsid(device.name) != device.clsid:
        raise RuntimeError("ASIO 设备已变化，请刷新后重新选择")
    rate = _read_clock(device)
    if rate != RATE:
        raise RuntimeError(f"当前 ASIO 时钟为 {rate:g} Hz，需要 48000 Hz，已取消播放")


def _channels(dll, api, index, direction, count):
    labels = []
    getter = getattr(dll, f"PaAsio_Get{direction}ChannelName", None) if api == "ASIO" else None
    for i in range(count):
        label = ""
        if getter:
            ptr = ct.c_char_p()
            if getter(index, i, ct.byref(ptr)) == 0 and ptr.value:
                try:
                    label = ptr.value.decode("utf-8").strip()
                except UnicodeDecodeError:
                    label = ptr.value.decode("mbcs", errors="replace").strip()
        labels.append(label or f"通道{i + 1}")
    return tuple(labels)


def devices_from(sd):
    dll = ct.CDLL(sd._libname)
    items, warnings = [], []
    for host in sd.query_hostapis():
        api = {"ASIO": "ASIO", "Windows WASAPI": "WASAPI"}.get(host["name"])
        if not api:
            continue
        for index in host["devices"]:
            try:
                info = sd.query_devices(index)
                name = info["name"].strip()
                clsid = None
                if api == "ASIO":
                    clsid = identity = _asio_clsid(name)
                else:
                    # PortAudio 19.7 does not synthesize loopback endpoints.
                    # Also skip them if a newer DLL exposes this extension.
                    loopback = getattr(dll, "PaWasapi_IsLoopback", None)
                    if loopback and loopback(index) != 0:
                        continue
                    identity = _endpoint_id(dll, index)
                key = hashlib.sha256(identity.casefold().encode()).hexdigest()[:24]
                inputs = _channels(dll, api, index, "Input", info["max_input_channels"])
                outputs = _channels(dll, api, index, "Output", info["max_output_channels"])
                items.append(Device(f"{api.lower()}-{key}", name, api, inputs, outputs,
                                    int(info["default_samplerate"]), index, clsid))
            except Exception as exc:
                warnings.append(f"跳过 {api} 设备 {index}，{exc}")
    items.sort(key=lambda d: (d.api != "ASIO", d.name.casefold(), d.id))
    return items, warnings
