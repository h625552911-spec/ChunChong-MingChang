"""Win32 notification area adapter. All USER and shell objects have one owner."""
import ctypes as C
from ctypes import wintypes as W
import struct
import time
from types import SimpleNamespace

from .tray import OPEN


CLASS_NAME = "MingChang.Player.Tray"
WM_TRAY = 0x8001
WM_STATE = 0x8002
ICON_ID = 1
TIMER_MS = 2500
WM_TIMER, WM_CLOSE, WM_DESTROY = 0x113, 0x10, 2
WM_CONTEXTMENU, WM_RBUTTONUP, WM_LBUTTONDBLCLK = 0x7B, 0x205, 0x203
NIN_SELECT, NIN_KEYSELECT = 0x400, 0x401
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_SHOWTIP = 1, 2, 4, 0x80
PTR, RESULT = C.c_size_t, C.c_ssize_t
PROC = getattr(C, "WINFUNCTYPE", C.CFUNCTYPE)(RESULT, W.HWND, W.UINT, PTR, RESULT)


class WNDCLASS(C.Structure):
    _fields_ = [("style", W.UINT), ("lpfnWndProc", PROC), ("cbClsExtra", C.c_int),
                ("cbWndExtra", C.c_int), ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH),
                ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR)]


class MSG(C.Structure):
    _fields_ = [("hwnd", W.HWND), ("message", W.UINT), ("wParam", PTR), ("lParam", RESULT),
                ("time", W.DWORD), ("pt", W.POINT), ("lPrivate", W.DWORD)]


class NOTIFYICONDATA(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT),
                ("uFlags", W.UINT), ("uCallbackMessage", W.UINT), ("hIcon", W.HICON),
                ("szTip", W.WCHAR * 128), ("dwState", W.DWORD), ("dwStateMask", W.DWORD),
                ("szInfo", W.WCHAR * 256), ("uVersion", W.UINT), ("szInfoTitle", W.WCHAR * 64),
                ("dwInfoFlags", W.DWORD), ("guidItem", W.DWORD * 4), ("hBalloonIcon", W.HICON)]


def _api():
    """Declare every signature, including handles and signed pointer-sized results."""
    api = SimpleNamespace()
    user = C.WinDLL("user32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    shell = C.WinDLL("shell32", use_last_error=True)
    ole = C.WinDLL("ole32", use_last_error=True)

    def bind(dll, name, result, *args):
        function = getattr(dll, name)
        function.argtypes = args
        function.restype = result
        setattr(api, name, function)

    bind(kernel, "GetModuleHandleW", W.HMODULE, W.LPCWSTR)
    bind(kernel, "GlobalAlloc", W.HANDLE, W.UINT, PTR)
    bind(kernel, "GlobalLock", W.LPVOID, W.HANDLE)
    bind(kernel, "GlobalUnlock", W.BOOL, W.HANDLE)
    bind(kernel, "GlobalFree", W.HANDLE, W.HANDLE)
    bind(ole, "CoInitializeEx", C.c_long, W.LPVOID, W.DWORD)
    bind(ole, "CoUninitialize", None)
    bind(shell, "Shell_NotifyIconW", W.BOOL, W.DWORD, C.POINTER(NOTIFYICONDATA))
    bind(user, "RegisterClassW", W.ATOM, C.POINTER(WNDCLASS))
    bind(user, "UnregisterClassW", W.BOOL, W.LPCWSTR, W.HINSTANCE)
    bind(user, "RegisterWindowMessageW", W.UINT, W.LPCWSTR)
    bind(user, "CreateWindowExW", W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
         C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID)
    bind(user, "DestroyWindow", W.BOOL, W.HWND)
    bind(user, "DefWindowProcW", RESULT, W.HWND, W.UINT, PTR, RESULT)
    bind(user, "GetMessageW", C.c_int, C.POINTER(MSG), W.HWND, W.UINT, W.UINT)
    bind(user, "TranslateMessage", W.BOOL, C.POINTER(MSG))
    bind(user, "DispatchMessageW", RESULT, C.POINTER(MSG))
    bind(user, "PostMessageW", W.BOOL, W.HWND, W.UINT, PTR, RESULT)
    bind(user, "PostQuitMessage", None, C.c_int)
    bind(user, "SetTimer", PTR, W.HWND, PTR, W.UINT, W.LPVOID)
    bind(user, "KillTimer", W.BOOL, W.HWND, PTR)
    bind(user, "GetShellWindow", W.HWND)
    bind(user, "GetSystemMetrics", C.c_int, C.c_int)
    bind(user, "CreateIconFromResourceEx", W.HICON, W.LPVOID, W.DWORD, W.BOOL, W.DWORD,
         C.c_int, C.c_int, W.UINT)
    bind(user, "DestroyIcon", W.BOOL, W.HICON)
    bind(user, "CreatePopupMenu", W.HMENU)
    bind(user, "AppendMenuW", W.BOOL, W.HMENU, W.UINT, PTR, W.LPCWSTR)
    bind(user, "SetForegroundWindow", W.BOOL, W.HWND)
    bind(user, "GetCursorPos", W.BOOL, C.POINTER(W.POINT))
    bind(user, "TrackPopupMenuEx", W.UINT, W.HMENU, W.UINT, C.c_int, C.c_int, W.HWND, W.LPVOID)
    bind(user, "DestroyMenu", W.BOOL, W.HMENU)
    bind(user, "EndMenu", W.BOOL)
    bind(user, "MessageBoxW", C.c_int, W.HWND, W.LPCWSTR, W.LPCWSTR, W.UINT)
    bind(user, "GetWindow", W.HWND, W.HWND, W.UINT)
    bind(user, "OpenClipboard", W.BOOL, W.HWND)
    bind(user, "EmptyClipboard", W.BOOL)
    bind(user, "SetClipboardData", W.HANDLE, W.UINT, W.HANDLE)
    bind(user, "CloseClipboard", W.BOOL)
    return api


def _curve(*points):
    for n in range(17):
        t = n / 16
        p = points
        while len(p) > 1:
            p = [((1-t)*x+t*u, (1-t)*y+t*v) for (x, y), (u, v) in zip(p, p[1:])]
        yield p[0]


def _span(points, y):
    xs = [x + (y-a)*(u-x)/(b-a) for (x, a), (u, b) in zip(points, points[1:])
          if (a > y) != (b > y)]
    return (min(xs), max(xs)) if xs else (0, -1)


def _icon_resource(size):
    """Rasterize the mirrored cubic and quadratic wings from web/index.html.

    RT_ICON is a bottom-up 32-bit DIB plus its DWORD-aligned monochrome mask.
    A dark green tile keeps the light wings legible on either taskbar theme.
    """
    upper = [*_curve((18, 22), (2, 22), (1, 6), (1, 3)),
             *_curve((1, 3), (12, 3.3), (20, 10), (18, 22))]
    lower = [*_curve((17, 25), (4, 24), (4, 36)), *_curve((4, 36), (16, 35), (17, 25))]
    scale = 4
    step = 48 / (size * scale)
    pixels = bytearray()
    stride = ((size + 31) // 32) * 4
    mask = bytearray(stride * size)
    for row in range(size):
        sums = [[0, 0, 0, 0] for _ in range(size)]
        for dy in range(scale):
            y = 44 - (row * scale + dy + .5) * step
            a, b = _span(upper, y)
            c, d = _span(lower, y)
            for col in range(size * scale):
                dx = abs(col + .5 - size * scale / 2) * step
                if max(0, dx-13)**2 + max(0, abs(y-20)-13)**2 > 10**2:
                    continue
                x = 22 - dx
                if a <= x <= b:
                    r, g, blue = 172, 242, 174
                elif c <= x <= d:
                    r, g, blue = 90, 222, 145
                elif dx**2 + (y-8)**2 <= 2.7**2 or dx**2 + max(15-y, 0, y-31)**2 <= 2.1**2:
                    r, g, blue = 219, 255, 206
                else:
                    r, g, blue = 14, 59, 39
                total = sums[col // scale]
                total[0] += blue
                total[1] += g
                total[2] += r
                total[3] += 1
        for i, (blue, g, r, count) in enumerate(sums):
            if count:
                pixels.extend((blue//count, g//count, r//count, round(255*count/scale**2)))
            else:
                pixels.extend(b"\0" * 4)
                mask[stride*row + i//8] |= 128 >> (i % 8)
    header = struct.pack("<IiiHHIIiiII", 40, size, 2*size, 1, 32, 0, len(pixels), 0, 0, 0, 0)
    return header + pixels + mask


class Window:
    def __init__(self, tray, api=None):
        self.tray = tray
        self.api = api if api is not None else _api()
        self.hwnd = self.icon = self.taskbar = 0
        self._added = self._menu = self._confirming = False
        self._last_open = self._last_menu = float("-inf")

    def wake(self):
        # The only method used outside the message thread.
        hwnd = self.hwnd
        if hwnd:
            self.api.PostMessageW(hwnd, WM_STATE, 0, 0)

    def _data(self):
        data = NOTIFYICONDATA()
        data.cbSize, data.hWnd, data.uID = C.sizeof(data), self.hwnd, ICON_ID
        return data

    def _notify(self, *, recreate=False):
        a = self.api
        data = self._data()
        data.uFlags = NIF_TIP | NIF_SHOWTIP
        data.szTip = self.tray.tooltip
        ptr = C.byref(data)
        if recreate:
            self._added = False
        if self._added and not a.Shell_NotifyIconW(NIM_MODIFY, ptr):
            self._added = False
        if not self._added and a.GetShellWindow():
            data.uFlags |= NIF_MESSAGE | NIF_ICON
            data.uCallbackMessage, data.hIcon = WM_TRAY, self.icon
            # A TaskbarCreated broadcast can arrive while our old ID is still present.
            if a.Shell_NotifyIconW(NIM_ADD, ptr) or a.Shell_NotifyIconW(NIM_MODIFY, ptr):
                self._added = True
                data.uVersion = 4
                a.Shell_NotifyIconW(NIM_SETVERSION, ptr)
        self.tray._publish(self.hwnd, self._added)

    def run(self):
        # Shell handlers (including the default browser) can require an STA.
        initialized = self.api.CoInitializeEx(None, 0x6) in (0, 1)
        try:
            self._loop()
        finally:
            if initialized:
                self.api.CoUninitialize()

    def _loop(self):
        a = self.api
        instance = a.GetModuleHandleW(None)
        self.taskbar = a.RegisterWindowMessageW("TaskbarCreated")
        if not instance or not self.taskbar or self.tray.closing:
            return
        wc = WNDCLASS()
        wc.lpfnWndProc = PROC(self._callback)
        wc.lpszClassName, wc.hInstance = CLASS_NAME, instance
        if not a.RegisterClassW(C.byref(wc)):
            return
        timer = 0
        try:
            # A hidden top-level tool window receives Explorer restart broadcasts.
            self.hwnd = a.CreateWindowExW(0x80, CLASS_NAME, "春虫鸣唱", 0x80000000,
                                          0, 0, 0, 0, None, None, instance, None)
            if not self.hwnd or self.tray.closing:
                return
            size = min(64, max(16, a.GetSystemMetrics(49)))  # SM_CXSMICON
            raw = _icon_resource(size)
            buf = C.create_string_buffer(raw)
            self.icon = a.CreateIconFromResourceEx(buf, len(raw), True, 0x30000, size, size, 0)
            if not self.icon:
                return
            timer = a.SetTimer(self.hwnd, 1, TIMER_MS, None)
            if not timer or self.tray.closing:
                return
            self._notify()
            if self._added:
                self.tray._sample()  # prime CPU counters without delaying start()
            msg = MSG()
            while not self.tray.closing and a.GetMessageW(C.byref(msg), None, 0, 0) > 0:
                a.TranslateMessage(C.byref(msg))
                a.DispatchMessageW(C.byref(msg))
        finally:
            if timer:
                a.KillTimer(self.hwnd, timer)
            if self.icon:
                a.Shell_NotifyIconW(NIM_DELETE, C.byref(self._data()))
                a.DestroyIcon(self.icon)
                self.icon = 0
            if self.hwnd:
                hwnd, self.hwnd = self.hwnd, 0
                a.DestroyWindow(hwnd)
            # wc keeps the Python WNDPROC alive until after unregistration.
            a.UnregisterClassW(CLASS_NAME, instance)

    def _dismiss(self):
        if self._menu:
            self.api.EndMenu()
        if self._confirming:
            # Address only this window's owned, enabled confirmation dialog.
            dialog = self.api.GetWindow(self.hwnd, 6)  # GW_ENABLEDPOPUP
            if dialog and dialog != self.hwnd and self.api.GetWindow(dialog, 4) == self.hwnd:
                self.api.PostMessageW(dialog, 0x111, 7, 0)  # WM_COMMAND / IDNO

    def _callback(self, hwnd, message, wp, lp):
        try:
            if self.hwnd and hwnd == self.hwnd:
                if message in (WM_STATE, WM_TIMER, self.taskbar):
                    if self.tray.is_stopping and (message == WM_STATE or self.tray.closing):
                        self._dismiss()
                    if self.tray.closing:
                        return 0
                    if message == WM_TIMER and self._added:
                        self.tray._sample()
                    self._notify(recreate=message == self.taskbar)
                    return 0
                if message == WM_TRAY:
                    self._event(wp, lp)
                    return 0
                if message == WM_CLOSE:
                    return 0  # Exiting the service always requires its normal shutdown path.
                if message == WM_DESTROY:
                    self.api.PostQuitMessage(0)
                    return 0
            return self.api.DefWindowProcW(hwnd, message, wp, lp)
        except Exception:
            # Never let ctypes print an unhandled exception from a native callback.
            return 0

    def _event(self, wp, lp):
        # Shell v4 packs the icon ID into HIWORD(lParam). Older shells put it in wParam.
        packed = (lp >> 16) & 0xffff
        if ((packed or wp) != ICON_ID or self._menu or self._confirming or self.tray.closing):
            return
        event = lp & 0xffff
        now = time.monotonic()
        if event in (WM_LBUTTONDBLCLK, NIN_SELECT, NIN_KEYSELECT):
            if now - self._last_open > .55:
                self._last_open = now
                self.tray._command(OPEN)
        elif event in (WM_CONTEXTMENU, WM_RBUTTONUP) and now - self._last_menu > .25:
            x, y = C.c_short(wp & 0xffff).value, C.c_short((wp >> 16) & 0xffff).value
            if not packed or (x, y) == (-1, -1):
                point = W.POINT()
                if not self.api.GetCursorPos(C.byref(point)):
                    return
                x, y = point.x, point.y
            self._popup(x, y)

    def _popup(self, x, y):
        a = self.api
        menu = a.CreatePopupMenu()
        if not menu:
            return
        self._menu = True
        try:
            for item in self.tray.menu:
                if item is None:
                    ok = a.AppendMenuW(menu, 0x800, 0, None)  # MF_SEPARATOR
                else:
                    command, text = item
                    flags = 3 if not command or self.tray.is_stopping else 0
                    ok = a.AppendMenuW(menu, flags, command, text)
                if not ok:
                    return
            a.SetForegroundWindow(self.hwnd)
            command = a.TrackPopupMenuEx(menu, 0x182, x, y, self.hwnd, None)
            a.PostMessageW(self.hwnd, 0, 0, 0)
        finally:
            a.DestroyMenu(menu)
            self._menu = False
            self._last_menu = time.monotonic()
        if command:
            self.tray._command(command)

    def confirm(self):
        self._confirming = True
        try:
            answer = self.api.MessageBoxW(self.hwnd,
                "要停止春虫鸣唱服务并退出吗？\n\n播放将停止，正在处理的任务会在完成后退出。",
                "春虫鸣唱 · 确认退出", 0x124)  # MB_YESNO, MB_ICONQUESTION, default No
            return answer == 6
        finally:
            self._confirming = False

    def copy_address(self, url):
        a = self.api
        data = (url + "\0").encode("utf-16-le")
        memory = a.GlobalAlloc(2, len(data))  # GMEM_MOVEABLE
        if not memory:
            return False
        try:
            pointer = a.GlobalLock(memory)
            if not pointer:
                return False
            try:
                C.memmove(pointer, data, len(data))
            finally:
                a.GlobalUnlock(memory)
            if not a.OpenClipboard(self.hwnd):
                return False
            try:
                if a.EmptyClipboard() and a.SetClipboardData(13, memory):  # CF_UNICODETEXT
                    memory = None  # ownership transferred
                    return True
                return False
            finally:
                a.CloseClipboard()
        finally:
            if memory:
                a.GlobalFree(memory)
