"""WebView2 面板应用编排：本地桥接服务 + 系统托盘 + 原生 WebView2 宿主进程。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

from .. import autostart, battery, constants as C, preferences, rgb_takeover
from ..core import DeviceManager
from .taskbar_monitor import TaskbarMonitor, enable_dpi_awareness
from .tray import TrayIcon, pump_all
from .web_bridge import WebBridgeServer

BIN_DIR = Path(__file__).resolve().parents[2] / "bin"
HOST_EXE = BIN_DIR / "MXDexWebViewHost.exe"
LOADER_DLL = BIN_DIR / "WebView2Loader.dll"
RUNTIME_DIR = Path(__file__).resolve().parents[2] / "runtime"
PID_FILE = RUNTIME_DIR / "panel.pid"
PORT_FILE = RUNTIME_DIR / "panel.port"
WINDOW_STATE_FILE = RUNTIME_DIR / "window_state.json"
CREATE_NO_WINDOW = 0x08000000
BATTERY_WATCH_INITIAL_DELAY = 5.0   # 启动后首次低电量巡检延迟（等面板完成首次读数）
BATTERY_WATCH_INTERVAL = 60.0       # 后台低电量巡检间隔（面板隐藏时仍持续检测并通知）
FAN_CONTROL_INTERVAL = 1.0          # 后台风扇温控/硬件 PWM 刷新间隔（秒）


def _find_running_pids() -> list[int]:
    """查找正在运行的 MXDex 面板/后台进程（用于旧实例没有 pid 文件时的兜底退出）。"""
    if os.name != "nt":
        return []
    self_pid = os.getpid()
    script = (
        "Get-CimInstance Win32_Process -Filter \"name='pythonw.exe' OR name='python.exe' OR name='MXDexWebViewHost.exe'\" "
        "| Where-Object { $_.CommandLine -match 'MXDexDeviceController' } "
        "| ForEach-Object { $_.ProcessId }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=8, encoding="utf-8", errors="replace",
        ).stdout
        return [int(line.strip()) for line in out.splitlines()
                if line.strip().isdigit() and int(line.strip()) != self_pid]
    except Exception:  # noqa: BLE001
        return []


def stop_background_process() -> str:
    """通过本地控制端口或 PID 结束后台常驻进程（托盘不可用时的兜底退出方式）。"""
    if PORT_FILE.exists():
        try:
            port = int(PORT_FILE.read_text(encoding="utf-8").strip())
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/action",
                data=json.dumps({"action": "exit"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                resp.read()
            return "已通知后台程序退出"
        except Exception:  # noqa: BLE001 - 端口失效时回退 PID 结束
            pass
    pids: list[int] = []
    if PID_FILE.exists():
        try:
            pids.append(int(PID_FILE.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            pass
    for pid in _find_running_pids():
        if pid not in pids:
            pids.append(pid)
    if not pids:
        return "未发现运行中的后台程序"
    killed = []
    for pid in pids:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=5)
            else:
                os.kill(pid, 15)
            killed.append(pid)
        except Exception:  # noqa: BLE001
            pass
    for path in (PID_FILE, PORT_FILE):
        try:
            path.unlink()
        except OSError:
            pass
    return f"已结束后台进程 (PID {', '.join(map(str, killed))})" if killed else "结束后台进程失败"


def build_relaunch_command(pid: int, background: bool,
                           config_path: str | Path | None = None) -> list[str]:
    """构造延迟重启命令（relaunch 子命令会等待旧进程退出后再启动新实例）。"""
    script = Path(__file__).resolve().parents[2] / "MXDexDeviceController.py"
    exe = sys.executable or "python.exe"
    pyw = Path(exe).with_name("pythonw.exe")
    if pyw.exists():
        exe = str(pyw)
    cmd = [exe, str(script), "relaunch", "--pid", str(int(pid))]
    if background:
        cmd.append("--background")
    if config_path:
        from ..core import DEFAULT_CONFIG
        try:
            custom = Path(config_path).resolve() != DEFAULT_CONFIG.resolve()
        except OSError:
            custom = True
        if custom:
            cmd += ["--config", str(config_path)]
    return cmd


def spawn_restart(pid: int, background: bool,
                  config_path: str | Path | None = None) -> subprocess.Popen:
    """启动独立的重启延迟进程（无控制台窗口、与当前进程脱离）。"""
    cmd = build_relaunch_command(pid, background, config_path)
    kwargs: dict = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.Popen(cmd, **kwargs)


class WebPanelApp:
    def __init__(self, mgr: DeviceManager, background: bool = False):
        self.mgr = mgr
        self.background = background
        enable_dpi_awareness()
        self.server = WebBridgeServer(mgr, self)
        self.server.start()
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
        PORT_FILE.write_text(str(self.server.port), encoding="utf-8")
        self.tray = TrayIcon(
            title=f"{C.APP_NAME} - 后台运行",
            on_open=self.show_panel,
            on_hide=self.hide_to_background,
            on_toggle_autostart=self.toggle_autostart,
            on_exit=self.request_exit,
            on_restart=self.request_restart,
            autostart_check=autostart.is_enabled,
        )
        self.tray.start()
        self.host = None
        self._exit = False
        self._restarting = False
        self._error_logged = False
        self._battery_stop = threading.Event()
        self._battery_thread = threading.Thread(
            target=self._battery_watch_loop, name="battery-low-watch", daemon=True)
        self._battery_thread.start()
        self._rgb_takeover_lock = threading.Lock()
        self._rgb_takeover_state = None
        self._rgb_takeover_notified = ""
        self._rgb_takeover_stop = threading.Event()
        self._rgb_takeover_thread = threading.Thread(
            target=self._rgb_takeover_watch_loop, name="rgb-takeover-watch", daemon=True)
        self._rgb_takeover_thread.start()
        self._fan_stop = threading.Event()
        self._fan_thread = threading.Thread(
            target=self._fan_control_loop, name="fan-control", daemon=True)
        self._fan_thread.start()
        self.taskbar = TaskbarMonitor(
            on_open=self.show_panel,
            on_disable=self.disable_taskbar,
            on_exit=self.request_exit,
            telemetry_provider=self._taskbar_telemetry,
        )
        self._taskbar_sync_event = threading.Event()
        self._apply_taskbar_sync()
        if not background:
            self.show_panel()
            self.tray.tip("WebView2 控制面板已就绪", "startup")
        else:
            self.tray.tip("已在后台运行，双击托盘图标打开控制面板", "background")

    def _send(self, cmd: str) -> None:
        if self.host and self.host.poll() is None and self.host.stdin:
            try:
                self.host.stdin.write(cmd + "\n")
                self.host.stdin.flush()
            except (OSError, ValueError):
                pass

    # ------------------------------------------------------------------ 任务栏监控
    def _taskbar_telemetry(self) -> dict:
        try:
            return dict(self.mgr.telemetry)
        except Exception:  # noqa: BLE001
            return {}

    def start_taskbar(self) -> bool:
        taskbar = getattr(self, "taskbar", None)
        if taskbar is None:
            return False
        if taskbar.is_running():
            return True
        try:
            return bool(taskbar.start())
        except Exception:  # noqa: BLE001
            self._log_error()
            return False

    def stop_taskbar(self) -> None:
        taskbar = getattr(self, "taskbar", None)
        if taskbar is not None:
            try:
                taskbar.stop()
            except Exception:  # noqa: BLE001
                pass

    def sync_taskbar(self) -> None:
        """按偏好设置请求同步任务栏监控（可从 HTTP 线程调用，由主循环实际启停）。"""
        event = getattr(self, "_taskbar_sync_event", None)
        if event is not None:
            event.set()
        else:
            self._apply_taskbar_sync()

    def _apply_taskbar_sync(self) -> None:
        """在主线程按偏好设置启动/停止任务栏监控并刷新显示项。"""
        cfg = preferences.taskbar_monitor()
        if cfg.get("enabled"):
            self.start_taskbar()
        else:
            self.stop_taskbar()
        taskbar = getattr(self, "taskbar", None)
        if taskbar is not None:
            taskbar.refresh_options()

    def sync_taskbar_options(self) -> None:
        taskbar = getattr(self, "taskbar", None)
        if taskbar is not None:
            taskbar.refresh_options()

    def disable_taskbar(self) -> None:
        preferences.set_taskbar_monitor(False)
        self.stop_taskbar()

    def _read_host(self, host: subprocess.Popen) -> None:
        if not host.stdout:
            return
        for line in host.stdout:
            text = line.strip()
            if text.startswith("ERROR"):
                self._log_error(text)
                self.tray.tip("WebView2 面板异常：" + text, "error")
            elif text == "HIDDEN":
                self.tray.tip("已转入后台运行，双击托盘图标打开控制面板", "background")

    def show_panel(self):
        if self._exit:
            return
        if self.host and self.host.poll() is None:
            self._send("SHOW")
            return
        if not HOST_EXE.exists() or not LOADER_DLL.exists():
            self.tray.tip("未找到原生宿主，已在浏览器中打开面板", "error")
            webbrowser.open(self.server.url)
            return
        user_data = Path(__file__).resolve().parents[2] / "runtime" / "webview2_data"
        user_data.mkdir(parents=True, exist_ok=True)
        try:
            self.host = subprocess.Popen(
                [str(HOST_EXE), self.server.url, str(user_data), str(LOADER_DLL),
                 str(WINDOW_STATE_FILE)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
            )
            threading.Thread(target=self._read_host, args=(self.host,), daemon=True).start()
        except Exception:  # noqa: BLE001
            self._log_error()
            webbrowser.open(self.server.url)
            self.tray.tip("WebView2 启动失败，已在浏览器中打开面板", "error")

    def _battery_watch_loop(self) -> None:
        """后台巡检无线设备电量：低于阈值时记录事件并弹出低电量通知。

        低电量/严重低电量阈值与严重提醒重复间隔由设置页「通知设置」保存到
        preferences（默认低于 10% 提醒一次、低于 3% 每 5 分钟重复提醒），
        提醒事件由 battery 监测器生成并在 consume_alerts 中取出。
        """
        first = True
        while not self._battery_stop.is_set():
            delay = BATTERY_WATCH_INITIAL_DELAY if first else BATTERY_WATCH_INTERVAL
            first = False
            if self._battery_stop.wait(delay):
                break
            try:
                battery.snapshot(force=True)
                alerts = battery.consume_alerts()
            except Exception:  # noqa: BLE001
                continue
            for alert in alerts:
                try:
                    self._handle_low_battery_alert(alert)
                except Exception:  # noqa: BLE001
                    continue

    def _handle_low_battery_alert(self, alert: dict) -> None:
        """处理单条低电量提醒：写入事件日志，并在开启「无线设备低电量提醒」时弹出系统通知。"""
        level = str(alert.get("level") or "warning")
        message = str(alert.get("message") or "").strip()
        if not message:
            return
        device_id = str(alert.get("device_id") or "*")
        log_level = "ERROR" if level == "critical" else "WARN"
        title = (f"{C.APP_NAME} · 电量严重不足" if level == "critical"
                 else f"{C.APP_NAME} · 低电量提醒")
        try:
            self.mgr._log(log_level, device_id, message, category="warning")
        except Exception:  # noqa: BLE001
            pass
        self.tray.tip(message, "battery_low", title=title)

    # ------------------------------------------------------------------ 风扇控制循环
    def _fan_control_loop(self) -> None:
        """后台持续按策略与实时温度刷新风扇 PWM，不依赖面板刷新频率。"""
        stop = getattr(self, "_fan_stop", None)
        if stop is None:
            return
        if stop.wait(0.2):
            return
        while not stop.is_set():
            try:
                self.mgr.refresh_fans()
            except Exception:  # noqa: BLE001
                pass
            if stop.wait(FAN_CONTROL_INTERVAL):
                break

    # ------------------------------------------------------------------ RGB 接管监测
    def _rgb_takeover_watch_loop(self) -> None:
        """后台定时回读 RGB 硬件灯效，发现被其他程序接管时弹窗请求用户拿回控制权。"""
        stop = getattr(self, "_rgb_takeover_stop", None)
        if stop is None:
            return
        first = True
        while not stop.is_set():
            delay = rgb_takeover.TAKEOVER_INITIAL_DELAY if first else rgb_takeover.TAKEOVER_CHECK_INTERVAL
            first = False
            if stop.wait(delay):
                break
            try:
                snap = rgb_takeover.detect(self.mgr)
            except Exception:  # noqa: BLE001
                continue
            try:
                self._apply_rgb_takeover_snapshot(snap, notify=True)
            except Exception:  # noqa: BLE001
                continue

    def _apply_rgb_takeover_snapshot(self, snap: dict, notify: bool = True,
                                     latch: bool = True) -> None:
        lock = getattr(self, "_rgb_takeover_lock", None)
        current = getattr(self, "_rgb_takeover_state", None)
        if (not snap.get("active") and latch and current and current.get("active")):
            # 接管状态锁定：即使后续一次扫描瞬时恢复正常，也要保留在面板中，
            # 直到用户点击「拿回灯光控制权」处理（refresh_rgb_takeover 时清除）。
            snap = current
        if lock is not None:
            with lock:
                self._rgb_takeover_state = snap
        else:
            self._rgb_takeover_state = snap
        signature = str(snap.get("signature") or "")
        if not snap.get("active"):
            self._rgb_takeover_notified = ""
            return
        if not notify or (signature and signature == getattr(self, "_rgb_takeover_notified", "")):
            return
        self._rgb_takeover_notified = signature
        message = str(snap.get("message") or "检测到 RGB 硬件被其他程序接管")
        try:
            self.mgr._log("ERROR", "*", message, category="error")
        except Exception:  # noqa: BLE001
            pass

    def rgb_takeover_snapshot(self) -> dict:
        lock = getattr(self, "_rgb_takeover_lock", None)
        if getattr(self, "_rgb_takeover_state", None) is not None:
            if lock is not None:
                with lock:
                    return dict(self._rgb_takeover_state)
            return dict(self._rgb_takeover_state)
        try:
            snap = rgb_takeover.detect(self.mgr)
        except Exception as exc:  # noqa: BLE001
            return {"active": False, "devices": [], "processes": [],
                    "signature": "", "message": "", "error": str(exc),
                    "checked_at": time.time()}
        self._apply_rgb_takeover_snapshot(snap, notify=False)
        return dict(snap)

    def refresh_rgb_takeover(self, clear: bool = True) -> dict:
        snap = rgb_takeover.detect(self.mgr)
        self._apply_rgb_takeover_snapshot(snap, notify=False, latch=not clear)
        return dict(snap)

    def hide_to_background(self):
        self._send("HIDE")
        self.tray.tip("已在后台运行，双击托盘图标打开控制面板", "background")

    def toggle_autostart(self):
        if autostart.is_enabled():
            autostart.disable()
            self.tray.tip("已关闭开机自启动", "autostart")
        else:
            autostart.enable()
            self.tray.tip("已开启开机自启动（后台常驻）", "autostart")

    def request_exit(self):
        self._exit = True

    def request_restart(self):
        """重启程序：先拉起等待旧进程退出的延迟启动器，再退出当前实例。"""
        if self._restarting or self._exit:
            return
        self._restarting = True
        try:
            spawn_restart(os.getpid(), self.background, self.mgr.config_path)
        except Exception:  # noqa: BLE001
            self._restarting = False
            self._log_error(traceback.format_exc())
            self.tray.tip("重启程序失败，请手动退出后重新启动", "error")
            return
        self._exit = True

    def _log_error(self, text: str = "") -> None:
        if self._error_logged and not text:
            return
        self._error_logged = True
        log = Path(__file__).resolve().parents[2] / "runtime" / "panel_error.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(text or traceback.format_exc(), encoding="utf-8")

    def run(self) -> int:
        self.mgr.refresh()
        self.mgr.auto_resume_rgb()
        self.mgr.auto_resume_lcd()
        last_fan_poll = 0.0
        try:
            while not self._exit:
                if not pump_all():
                    break
                now = time.monotonic()
                if now - last_fan_poll >= 1.0:
                    last_fan_poll = now
                    try:
                        self.mgr.poll_fan_rpms()
                    except Exception:  # noqa: BLE001
                        pass
                sync_event = getattr(self, "_taskbar_sync_event", None)
                if sync_event is not None and sync_event.is_set():
                    sync_event.clear()
                    try:
                        self._apply_taskbar_sync()
                    except Exception:  # noqa: BLE001
                        pass
                taskbar = getattr(self, "taskbar", None)
                if taskbar is not None:
                    try:
                        taskbar.tick()
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(0.02)
        finally:
            self.cleanup()
        return 0

    def cleanup(self):
        try:
            stop = getattr(self, "_battery_stop", None)
            if stop is not None:
                stop.set()
            thread = getattr(self, "_battery_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(timeout=1.5)
            stop_rgb = getattr(self, "_rgb_takeover_stop", None)
            if stop_rgb is not None:
                stop_rgb.set()
            thread_rgb = getattr(self, "_rgb_takeover_thread", None)
            if thread_rgb is not None and thread_rgb.is_alive():
                thread_rgb.join(timeout=1.5)
            stop_fan = getattr(self, "_fan_stop", None)
            if stop_fan is not None:
                stop_fan.set()
            thread_fan = getattr(self, "_fan_thread", None)
            if thread_fan is not None and thread_fan.is_alive():
                thread_fan.join(timeout=1.5)
            try:
                from .. import audio_capture
                audio_capture.get_reactor().stop()
            except Exception:  # noqa: BLE001
                pass
            self.stop_taskbar()
            self._send("EXIT")
            if self.host:
                try:
                    self.host.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.host.kill()
                self.host = None
            self.tray.stop()
            self.mgr.shutdown()
            self.mgr.save_state()
            self.server.stop()
        except Exception:  # noqa: BLE001
            self._log_error()
        finally:
            for path in (PID_FILE, PORT_FILE):
                try:
                    path.unlink()
                except OSError:
                    pass


def run_web_panel(mgr: DeviceManager, background: bool = False, guard=None) -> int:
    try:
        return WebPanelApp(mgr, background=background).run()
    finally:
        if guard is not None:
            guard.close()
