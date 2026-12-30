"""Saved audio routing. The controller serializes calls and owns persistence."""

_KEYS = ("output_id", "left", "right", "input_id", "input_channel")
_LABELS = {
    "output_name": "输出设备名称",
    "left_name": "左输出通道名称",
    "right_name": "右输出通道名称",
    "input_name": "输入设备名称",
    "input_channel_name": "输入通道名称",
}
_CHECKS = {**_LABELS, "output_api": "输出接口", "input_api": "输入接口",
           "output_count": "输出通道数量", "input_count": "输入通道数量"}
_RETRY = "请打开音频设置，手动刷新设备并重新应用通道。"


def _route(value):
    def identifier(key):
        return (isinstance(key, str) and 0 < len(key) <= 512
                and key.isprintable() and bool(key.strip()))

    def channel(n):
        return type(n) is int and 1 <= n <= 65535

    if not isinstance(value, dict):
        raise ValueError("没有可用的已保存音频配置")
    route = {key: value.get(key) for key in _KEYS}
    out, left, right, source, index = (route[key] for key in _KEYS)
    if not identifier(out) or not channel(left) or not channel(right) or left == right:
        raise ValueError("输出设备或左右通道无效")
    if not ((source is None and index is None) or (identifier(source) and channel(index))):
        raise ValueError("输入设备和通道须同时选择或同时关闭")
    return route


def _name(value):
    return value if isinstance(value, str) and value.strip() else None


def describe(settings):
    """Return a detached display value, with no device, driver or file access."""
    try:
        route = _route(settings.get("configure"))
    except ValueError:
        return None
    metadata = settings.get("route_names")
    if not isinstance(metadata, dict) or metadata.get("route") != route:
        metadata = {}
    labels = {key: _name(metadata.get(key)) for key in _LABELS}
    if route["input_id"] is None:
        labels.update(input_name=None, input_channel_name=None)
    return {**route, **labels}


def _metadata(route, snapshot):
    result = {"route": dict(route), **dict.fromkeys(_CHECKS)}
    if snapshot is None:
        return result
    items = snapshot.get("devices") if isinstance(snapshot, dict) else None
    if not isinstance(items, (list, tuple)) or not items:
        if isinstance(snapshot, dict) and _name(snapshot.get("warning")):
            raise ValueError("没有可用音频设备，" + snapshot["warning"].rstrip("。"))
        raise ValueError("未枚举到可用音频设备")

    def select(key, label, field):
        matched = [d for d in items if isinstance(d, dict) and d.get("id") == key]
        if not matched:
            raise ValueError(f"未找到指定的{label}设备")
        if len(matched) != 1:
            raise ValueError(f"{label}设备标识重复，无法确定唯一设备")
        device = matched[0]
        expected = next((api for api in ("ASIO", "WASAPI") if
                         key.startswith(api.lower() + "-")), None)
        api = device.get("api", expected)
        if (expected and api != expected) or api not in (None, "ASIO", "WASAPI"):
            raise ValueError(f"{label}设备接口与标识不符")
        # ASIO advertises a supported rate. Engine checks its active clock
        # separately when opening a stream on an explicit play request.
        if api == "WASAPI" and device.get("rate", 48000) != 48000:
            raise ValueError(f"{label}设备需要 48000 Hz")
        channels = device.get(field)
        if not isinstance(channels, (tuple, list)) or not channels:
            raise ValueError(f"指定设备没有{label}通道")
        return _name(device.get("name")), api, channels

    def selected(channels, index, label):
        if index > len(channels):
            raise ValueError(f"{label}通道 {index} 不可用")
        return _name(channels[index - 1])

    output, api, outputs = select(route["output_id"], "输出", "outputs")
    result.update(output_name=output, output_api=api, output_count=len(outputs),
                  left_name=selected(outputs, route["left"], "左输出"),
                  right_name=selected(outputs, route["right"], "右输出"))
    if route["input_id"] is not None:
        source, source_api, inputs = select(route["input_id"], "输入", "inputs")
        if source_api != api:
            raise ValueError("输入和输出的音频接口不同")
        if api == "ASIO" and route["input_id"] != route["output_id"]:
            raise ValueError("ASIO 输入和输出必须使用同一设备")
        result.update(input_name=source, input_api=source_api, input_count=len(inputs),
                      input_channel_name=selected(inputs, route["input_channel"], "输入"))
    return result


def _apply(engine, settings, route, metadata):
    try:
        engine.configure(**route)
    except (ValueError, RuntimeError):
        raise
    except Exception as exc:
        raise RuntimeError("无法应用指定的设备配置") from exc
    # Replace rather than mutate nested values. A shallow copy of settings is
    # sufficient for the controller to stage a write without altering the old one.
    settings.update(configure=route, route_names=metadata)


def configure(engine, settings, args, devices=None):
    """Apply a manual selection against the last snapshot. Never scan here."""
    route = _route(args)
    # After restore the controller invalidates its old snapshot. For a
    # subsequent explicit channel edit the engine still has the new one.
    if devices is None and callable(getattr(type(engine), "cached_devices", None)):
        devices = engine.cached_devices()
    metadata = _metadata(route, devices)
    _apply(engine, settings, route, metadata)


def restore(engine, settings):
    """Called only for play with no loaded output. No stream or fallback here."""
    try:
        route = _route(settings.get("configure"))
        prior = settings.get("route_names")
        if prior is not None and (not isinstance(prior, dict) or prior.get("route") != route):
            raise ValueError("已保存的设备名称与通道配置不一致")
        try:
            snapshot = engine.devices()
        except Exception as exc:
            raise RuntimeError("无法枚举音频设备") from exc
        if snapshot is None:
            raise ValueError("没有可用的音频设备列表")
        current = _metadata(route, snapshot)
        if prior:
            for key, label in _CHECKS.items():
                if prior.get(key) is not None and prior[key] != current[key]:
                    raise ValueError(f"{label}已变化")
        _apply(engine, settings, route, current)
    except (ValueError, RuntimeError) as exc:
        raise RuntimeError(f"无法恢复上次音频通道，{exc}。{_RETRY}") from exc
