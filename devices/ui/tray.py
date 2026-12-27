"""Win32 系统托盘封装（纯 ctypes，无第三方依赖）。

图标消息通过 PeekMessage 在非阻塞 pump() 中处理，可由 tkinter 的 after()
在同一主线程驱动，避免跨线程操作 UI。
"""
from __future__ import annotations

import ctypes
import struct
import sys
from ctypes import wintypes as W
from pathlib import Path
from typing import Callable, Optional

IS_WIN = sys.platform == "win32"

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_QUIT = 0x0012

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10
NIIF_INFO = 0x01
MF_STRING, MF_CHECKED, MF_UNCHECKED, MF_SEPARATOR = 0x00, 0x08, 0x00, 0x800
PM_REMOVE = 0x0001
LR_LOADFROMFILE = 0x0008
IDI_APPLICATION = 32512
LRESULT = ctypes.c_ssize_t
IMAGE_ICON = 1

# 托盘右键菜单命令 ID
MENU_OPEN, MENU_HIDE, MENU_AUTOSTART, MENU_EXIT, MENU_RESTART = 1001, 1002, 1003, 1004, 1005
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

if IS_WIN:
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD),
                    ("Data3", W.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", W.DWORD),
            ("hWnd", W.HWND),
            ("uID", W.UINT),
            ("uFlags", W.UINT),
            ("uCallbackMessage", W.UINT),
            ("hIcon", W.HICON),
            ("szTip", W.WCHAR * 128),
            ("dwState", W.DWORD),
            ("dwStateMask", W.DWORD),
            ("szInfo", W.WCHAR * 256),
            ("uTimeout", W.UINT),
            ("szInfoTitle", W.WCHAR * 64),
            ("dwInfoFlags", W.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", W.HICON),
        ]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", W.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", W.HINSTANCE),
            ("hIcon", W.HICON),
            ("hCursor", W.HCURSOR),
            ("hbrBackground", W.HBRUSH),
            ("lpszMenuName", W.LPCWSTR),
            ("lpszClassName", W.LPCWSTR),
        ]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", W.HWND), ("message", W.UINT), ("wParam", W.WPARAM),
            ("lParam", W.LPARAM), ("time", W.DWORD), ("pt", W.POINT),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # 64 位安全：显式声明 argtypes / restype，避免 HWND/HICON 被截断
    _kernel32.GetModuleHandleW.argtypes = [W.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = W.HMODULE
    _user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    _user32.RegisterClassW.restype = W.ATOM
    _user32.UnregisterClassW.argtypes = [W.LPCWSTR, W.HINSTANCE]
    _user32.UnregisterClassW.restype = W.BOOL
    _user32.CreateWindowExW.argtypes = [
        W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID,
    ]
    _user32.CreateWindowExW.restype = W.HWND
    _user32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    _user32.DefWindowProcW.restype = LRESULT
    _user32.DestroyWindow.argtypes = [W.HWND]
    _user32.DestroyWindow.restype = W.BOOL
    _user32.LoadImageW.argtypes = [W.HINSTANCE, W.LPCWSTR, W.UINT, ctypes.c_int, ctypes.c_int, W.UINT]
    _user32.LoadImageW.restype = W.HANDLE
    _user32.LoadIconW.argtypes = [W.HINSTANCE, ctypes.c_void_p]
    _user32.LoadIconW.restype = W.HICON
    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = W.HMENU
    _user32.AppendMenuW.argtypes = [W.HMENU, W.UINT, ctypes.c_uint, W.LPCWSTR]
    _user32.AppendMenuW.restype = W.BOOL
    _user32.DestroyMenu.argtypes = [W.HMENU]
    _user32.DestroyMenu.restype = W.BOOL
    _user32.SetForegroundWindow.argtypes = [W.HWND]
    _user32.SetForegroundWindow.restype = W.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
    _user32.GetCursorPos.restype = W.BOOL
    _user32.TrackPopupMenu.argtypes = [
        W.HMENU, W.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HWND, W.LPVOID,
    ]
    _user32.TrackPopupMenu.restype = W.UINT
    _user32.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = W.BOOL
    _user32.BringWindowToTop.argtypes = [W.HWND]
    _user32.BringWindowToTop.restype = W.BOOL
    _user32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    _user32.PostMessageW.restype = W.BOOL
    _user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), W.HWND, W.UINT, W.UINT, W.UINT]
    _user32.PeekMessageW.restype = W.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    _user32.TranslateMessage.restype = W.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    _user32.DispatchMessageW.restype = LRESULT
    _shell32.Shell_NotifyIconW.argtypes = [W.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    _shell32.Shell_NotifyIconW.restype = W.BOOL
    _shell32.ExtractIconExW.argtypes = [
        W.LPCWSTR, ctypes.c_int, ctypes.POINTER(W.HICON), ctypes.POINTER(W.HICON), W.UINT,
    ]
    _shell32.ExtractIconExW.restype = W.UINT


class TrayIcon:
    def __init__(
        self,
        title: str = "MXDexDeviceController",
        on_open: Optional[Callable[[], None]] = None,
        on_hide: Optional[Callable[[], None]] = None,
        on_toggle_autostart: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
        autostart_check: Optional[Callable[[], bool]] = None,
        icon_path: Optional[Path] = None,
        on_restart: Optional[Callable[[], None]] = None,
    ):
        self.title = title
        self.on_open = on_open or (lambda: None)
        self.on_hide = on_hide or (lambda: None)
        self.on_toggle_autostart = on_toggle_autostart or (lambda: None)
        self.on_exit = on_exit or (lambda: None)
        self.on_restart = on_restart or (lambda: None)
        self.autostart_check = autostart_check or (lambda: False)
        self.hwnd = None
        self.hicon = None
        self._added = False
        self._class_name = "MXDexTrayWindowClass"
        self._icon_path = icon_path
        self._wndproc = WNDPROC(self._wnd_proc) if IS_WIN else None
        self._quit = False

    @staticmethod
    def _log_error(where: str, exc: BaseException) -> None:
        """ctypes 回调异常不会冒泡到主循环，写入日志避免静默失败（pythonw 下无控制台）。"""
        try:
            import time
            log = Path(__file__).resolve().parents[2] / "runtime" / "tray_error.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{where}] {exc!r}\n")
        except Exception:  # noqa: BLE001
            pass

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.on_open()
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu()
                return 0
            if msg == WM_DESTROY:
                self._quit = True
                return 0
        except Exception as exc:  # noqa: BLE001
            self._log_error("wndproc", exc)
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self):
        menu = _user32.CreatePopupMenu()
        try:
            _user32.AppendMenuW(menu, MF_STRING, MENU_OPEN, "打开控制面板")
            _user32.AppendMenuW(menu, MF_STRING, MENU_HIDE, "转入后台运行")
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            flag = MF_CHECKED if self.autostart_check() else MF_UNCHECKED
            _user32.AppendMenuW(menu, MF_STRING | flag, MENU_AUTOSTART, "开机自启动")
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING, MENU_RESTART, "重启程序")
            _user32.AppendMenuW(menu, MF_STRING, MENU_EXIT, "退出程序")
            # 托盘弹出菜单必须先成为前台窗口，否则点击菜单外部无法关闭
            _user32.SetForegroundWindow(self.hwnd)
            _user32.BringWindowToTop(self.hwnd)
            pt = W.POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            # TPM_RETURNCMD：直接返回选中项 ID（不依赖 WM_COMMAND）
            cmd = _user32.TrackPopupMenu(
                menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, self.hwnd, None
            )
            _user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        finally:
            _user32.DestroyMenu(menu)
        try:
            if cmd == MENU_OPEN:
                self.on_open()
            elif cmd == MENU_HIDE:
                self.on_hide()
            elif cmd == MENU_AUTOSTART:
                self.on_toggle_autostart()
            elif cmd == MENU_RESTART:
                self.on_restart()
            elif cmd == MENU_EXIT:
                self.on_exit()
        except Exception as exc:  # noqa: BLE001
            self._log_error("menu-action", exc)

    def _load_icon(self):
        small = W.HICON()
        big = W.HICON()
        # 优先使用原生宿主 EXE 内嵌的应用图标（与网页面板 brand 一致的蓝色 M）
        host_exe = Path(__file__).resolve().parents[2] / "bin" / "MXDexWebViewHost.exe"
        if host_exe.exists():
            if _shell32.ExtractIconExW(str(host_exe), 0, ctypes.byref(big), ctypes.byref(small), 1):
                if small.value:
                    return small.value
                if big.value:
                    return big.value
        if self._icon_path and Path(self._icon_path).exists():
            h = _user32.LoadImageW(None, str(self._icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
            if h:
                return h
        if _shell32.ExtractIconExW(r"C:\Windows\System32\shell32.dll", 42,
                                   ctypes.byref(big), ctypes.byref(small), 1):
            if small.value:
                return small.value
        return _user32.LoadIconW(None, IDI_APPLICATION)

    def start(self) -> bool:
        if not IS_WIN:
            return False
        hinst = _kernel32.GetModuleHandleW(None)
        wnd_class = WNDCLASSW()
        wnd_class.style = 0
        wnd_class.lpfnWndProc = self._wndproc
        wnd_class.hInstance = hinst
        wnd_class.lpszClassName = self._class_name
        _user32.RegisterClassW(ctypes.byref(wnd_class))

        self.hwnd = _user32.CreateWindowExW(
            0, self._class_name, self.title, 0, 0, 0, 0, 0, None, None, hinst, None
        )
        if not self.hwnd:
            return False

        self.hicon = self._load_icon()

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = self.title
        self._added = bool(_shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        return self._added

    def tip(self, text: str, kind: str = "", title: str = "") -> None:
        if not self._added:
            return
        from .. import preferences
        if kind:
            if not preferences.notification_option_enabled(kind):
                return
        elif not preferences.notifications_enabled():
            return
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_INFO
        nid.szInfo = text[:255]
        nid.szInfoTitle = (title or self.title)[:63]
        nid.dwInfoFlags = NIIF_INFO
        _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def pump(self) -> bool:
        """处理挂起的 Win32 消息；返回 False 表示收到退出消息。"""
        return pump_all()

    def stop(self) -> None:
        if not IS_WIN:
            return
        if self._added:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            self._added = False
        if self.hwnd:
            _user32.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self._class_name:
            _user32.UnregisterClassW(self._class_name, _kernel32.GetModuleHandleW(None))


def pump_all() -> bool:
    """泵送当前线程所有窗口消息（托盘窗口）；返回 False 表示退出。"""
    if not IS_WIN:
        return True
    msg = MSG()
    while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
        if msg.message == WM_QUIT:
            return False
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))
    return True
