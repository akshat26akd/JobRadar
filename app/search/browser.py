"""Per-user browser profile for the job portals, using the computer's default browser.

Connecting opens that browser as a normal window that the user controls, so every sign-in method the portals
offer (including Google) works and this app never sees a password. While the window is open the app only asks
the browser which cookies exist, and closes it once the login is there. Searches then reuse the same profile in
an off-screen window, read-only.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
import websockets

from ..core import db
from ..core.config import user_dir
from ..core.prefs import with_defaults

log = logging.getLogger("jobradar.browser")

# auth_cookies: names that exist only after logging in. (Wellfound's own session cookie is the same for guests.)
PLATFORMS: dict[str, dict[str, Any]] = {
    "linkedin": {"label": "LinkedIn", "login_url": "https://www.linkedin.com/login",
                 "domain": "linkedin.com", "auth_cookies": ["li_at"]},
    "naukri": {"label": "Naukri", "login_url": "https://www.naukri.com/nlogin/login",
               "domain": "naukri.com", "auth_cookies": ["nauk_at", "nauk_rt"]},
    "indeed": {"label": "Indeed India", "login_url": "https://secure.indeed.com/auth",
               "domain": "indeed.com", "auth_cookies": ["SOCK", "SHOE", "PPID"]},
    "instahyre": {"label": "Instahyre", "login_url": "https://www.instahyre.com/login/",
                  "domain": "instahyre.com", "auth_cookies": ["sessionid"]},
    "wellfound": {"label": "Wellfound", "login_url": "https://wellfound.com/login",
                  "domain": "wellfound.com", "auth_cookies": ["rl_user_id"]},
    "companies": {"label": "Company sites"},  # public career sites, searched without a login or browser
}
LOGIN_PLATFORMS = {key: p for key, p in PLATFORMS.items() if "login_url" in p}

STEALTH_ARGS = ["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check"]


class BrowserBusy(Exception):
    pass


class BrowserUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Browser:
    key: str
    label: str
    path: str


# Windows "ProgId" prefix of each Chromium-based browser that Playwright can drive.
SUPPORTED = (("ChromeHTML", "chrome", "Google Chrome", "chrome.exe"),
             ("MSEdgeHTM", "edge", "Microsoft Edge", "msedge.exe"),
             ("BraveHTML", "brave", "Brave", "brave.exe"))


def _registry_value(root, path: str, name: str = "") -> str:
    import winreg
    try:
        with winreg.OpenKey(root, path) as key:
            return str(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return ""


def _windows_browser() -> Browser | None:
    import winreg
    prog_id = _registry_value(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice", "ProgId")
    for prefix, key, label, _ in SUPPORTED:
        if prog_id.startswith(prefix):
            command = _registry_value(winreg.HKEY_CLASSES_ROOT, prog_id + r"\shell\open\command")
            match = re.match(r'"([^"]+)"|(\S+)', command)
            path = (match.group(1) or match.group(2)) if match else ""
            if os.path.isfile(path):
                return Browser(key, label, path)
    # The default is something Playwright can't drive (e.g. Firefox): use an installed one that works.
    for _, key, label, exe in SUPPORTED:
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            path = _registry_value(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe).strip('"')
            if os.path.isfile(path):
                return Browser(key, label, path)
    return None


def default_browser() -> Browser:
    found = None
    if sys.platform == "win32":
        found = _windows_browser()
    else:
        for exe, key, label in (("google-chrome", "chrome", "Google Chrome"), ("microsoft-edge", "edge", "Microsoft Edge")):
            path = shutil.which(exe)
            if path:
                found = Browser(key, label, path)
                break
    if not found:
        raise BrowserUnavailable("No supported browser found. Install Google Chrome or Microsoft Edge.")
    return found


def _centered() -> list[str]:
    """Flags for a window in the middle of the screen. Without them the browser reuses its last position, which is
    off-screen after a search."""
    width, height, left, top = 1100, 780, 60, 40
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        area = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0):  # screen without the taskbar
            free_w, free_h = area.right - area.left, area.bottom - area.top
            width, height = min(width, free_w * 9 // 10), min(height, free_h * 9 // 10)
            left, top = area.left + (free_w - width) // 2, area.top + (free_h - height) // 2
    return [f"--window-size={width},{height}", f"--window-position={left},{top}"]


def _bring_to_front(pid: int) -> None:
    """Windows may open a new window behind the current one, so raise it once it appears."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    for name in ("SetForegroundWindow", "BringWindowToTop"):
        getattr(user32, name).argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(window, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(window) and user32.GetWindowTextLengthW(window):
            found.append(window)
        return True

    me = ctypes.WinDLL("kernel32").GetCurrentThreadId()
    for _ in range(40):
        found.clear()
        user32.EnumWindows(visit, 0)
        front = user32.GetForegroundWindow()
        if found and front in found:
            return
        if found:
            if user32.IsIconic(found[0]):
                user32.ShowWindow(found[0], 9)  # restore if minimised
            # Only the program in front may hand over the focus, so briefly share its input queue.
            other = user32.GetWindowThreadProcessId(front, None) if front else 0
            attached = bool(other) and other != me and user32.AttachThreadInput(me, other, True)
            user32.BringWindowToTop(found[0])
            user32.SetForegroundWindow(found[0])
            if attached:
                user32.AttachThreadInput(me, other, False)
        time.sleep(0.25)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _open_window_cookies(port: int) -> list[dict]:
    """Cookies of the login window that is still open. Talks to the browser only, never to its pages."""
    async with httpx.AsyncClient(timeout=5, trust_env=False) as http:
        url = (await http.get(f"http://127.0.0.1:{port}/json/version")).json()["webSocketDebuggerUrl"]
    async with websockets.connect(url, max_size=None, proxy=None, open_timeout=5) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Storage.getCookies"}))
        while True:
            reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if reply.get("id") == 1:
                return reply["result"]["cookies"]


def _logins(cookies: list[dict]) -> dict[str, bool]:
    result = {}
    for name, meta in LOGIN_PLATFORMS.items():
        names = {c["name"] for c in cookies if c.get("domain", "").lstrip(".").endswith(meta["domain"])}
        result[name] = any(n in names for n in meta["auth_cookies"])
    return result


class BrowserManager:
    def __init__(self, user_id: int):
        self.user_id = user_id
        self.lock = asyncio.Lock()
        self._pw = None
        self._ctx = None
        self._proc: subprocess.Popen | None = None
        self._watcher: asyncio.Task | None = None
        self._connecting: list[str] = []
        self._reported = False
        self.notice: tuple[str, str] | None = None  # (kind, message) shown on the next page load

    @property
    def connecting(self) -> list[str]:
        """Portals being connected whose result isn't known yet."""
        return self._connecting if self._watcher and not self._watcher.done() and not self._reported else []

    async def _finish_closing(self) -> None:
        """After a login is found, the window takes a few more seconds to close."""
        if self._reported and self._watcher and not self._watcher.done():
            await asyncio.wait({self._watcher}, timeout=30)

    def _profile_dir(self, browser: Browser) -> str:
        # Browsers can't share a profile, so a changed default browser gets its own.
        path = user_dir(self.user_id) / f"browser-{browser.key}"
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    @staticmethod
    def _in_use(profile: str) -> bool:
        """True while a browser has this profile open."""
        if os.path.lexists(os.path.join(profile, "SingletonLock")):
            return True
        try:
            with open(os.path.join(profile, "lockfile"), "rb"):
                return False
        except FileNotFoundError:
            return False
        except OSError:
            return True

    # ---------- connecting (normal window) ----------

    async def open_login(self, platform: str) -> None:
        browser = default_browser()
        profile = self._profile_dir(browser)
        port = _free_port()
        command = [browser.path, f"--user-data-dir={profile}", f"--remote-debugging-port={port}", "--no-first-run", "--no-default-browser-check",
                   "--disable-background-mode", PLATFORMS[platform]["login_url"]]
        await self._finish_closing()
        if self.connecting:
            subprocess.Popen(command)  # opens as a new tab in the window that is already open
            await asyncio.to_thread(_bring_to_front, self._proc.pid)
            if platform not in self._connecting:
                self._connecting.append(platform)
            return
        if self.lock.locked():
            raise BrowserBusy("The agent is searching right now. Connect when the run has finished.")
        await self.lock.acquire()
        try:
            self._proc = subprocess.Popen([*command[:-1], *_centered(), command[-1]])
        except OSError as exc:
            self.lock.release()
            raise BrowserUnavailable(f"Could not open {browser.label}: {exc}") from exc
        self._connecting = [platform]
        self._reported = False
        self._watcher = asyncio.create_task(self._watch_login(browser, profile, port))

    async def _watch_login(self, browser: Browser, profile: str, port: int) -> None:
        try:
            await asyncio.to_thread(_bring_to_front, self._proc.pid)
            await asyncio.sleep(1)
            while self._proc.poll() is None or self._in_use(profile):
                status = await self._window_logins(port)
                if status and all(status[p] for p in self._connecting):
                    save_login_status(self.user_id, status, browser.key)
                    self._report(status)
                    await asyncio.sleep(2)  # let the portal finish its redirects
                    await asyncio.to_thread(self._close_window, self._proc)
                await asyncio.sleep(0.7)
            # Check what was really kept once the window is closed.
            async with self._open(browser) as ctx:
                status = await self._detect(ctx)
            save_login_status(self.user_id, status, browser.key)
            if not self._reported or not all(status[p] for p in self._connecting):
                self._report(status)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("login check failed", exc_info=True)
            self.notice = ("error", f"Couldn't check the login: {str(exc)[:200]}")
        finally:
            self.lock.release()

    async def _window_logins(self, port: int) -> dict[str, bool] | None:
        try:
            return _logins(await _open_window_cookies(port))
        except Exception:  # noqa: BLE001
            # Still starting, already closed, or blocked by policy: the user closing the window also works.
            log.debug("login window not readable", exc_info=True)
            return None

    def _report(self, status: dict[str, bool]) -> None:
        self._reported = True
        done = [p for p in self._connecting if status[p]]
        missing = [p for p in self._connecting if not status[p]]
        if done:
            prefs = with_defaults(db.get_profile_row(self.user_id)["prefs"])
            prefs["portals"] = [p for p in PLATFORMS if p in prefs["portals"] or p in done]
            db.save_prefs(self.user_id, prefs)
        parts = []
        if done:
            parts.append(f"Connected: {', '.join(PLATFORMS[p]['label'] for p in done)}.")
        if missing:
            parts.append(f"No login found for {', '.join(PLATFORMS[p]['label'] for p in missing)}. Click Connect, "
                         "finish logging in, and wait for the window to close by itself.")
        self.notice = ("error" if missing else "success", " ".join(parts))
        db.log_event(self.user_id, " ".join(parts), "warn" if missing else "info")

    async def finish_login(self) -> None:
        """Close the login window for the user and wait for the check to finish."""
        if not self.connecting:
            return
        if self._proc and self._proc.poll() is None:
            await asyncio.to_thread(self._close_window, self._proc)
        await asyncio.wait({self._watcher}, timeout=45)

    @staticmethod
    def _close_window(proc: subprocess.Popen) -> None:
        if sys.platform != "win32":
            proc.terminate()
            return
        # Without /F this asks the browser to close normally, so it saves its cookies first.
        subprocess.run(["taskkill", "/PID", str(proc.pid)], capture_output=True, check=False)
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)

    async def _detect(self, ctx) -> dict[str, bool]:
        return _logins(await ctx.cookies())

    async def disconnect(self, platform: str) -> None:
        browser = default_browser()
        domain = re.compile(r"(^|\.)" + re.escape(PLATFORMS[platform]["domain"]) + "$")
        async with self.session() as ctx:
            await ctx.clear_cookies(domain=domain)
            save_login_status(self.user_id, await self._detect(ctx), browser.key)

    # ---------- agent usage (off-screen window) ----------

    @asynccontextmanager
    async def _open(self, browser: Browser, visible: bool = False):
        from playwright.async_api import async_playwright
        if self._pw is None:
            self._pw = await async_playwright().start()
        args = [*STEALTH_ARGS, *(_centered() if visible else ["--window-size=1280,900", "--window-position=-2400,-2400"])]
        try:
            ctx = await self._pw.chromium.launch_persistent_context(
                self._profile_dir(browser), executable_path=browser.path, headless=False, args=args,
                no_viewport=True, ignore_default_args=["--enable-automation"], locale="en-IN")
        except Exception as exc:  # noqa: BLE001
            raise BrowserUnavailable(f"Could not start {browser.label}: {str(exc)[:200]}") from exc
        self._ctx = ctx
        try:
            ctx.set_default_timeout(30000)
            yield ctx
        finally:
            self._ctx = None
            try:
                await ctx.close()
            except Exception:  # noqa: BLE001
                log.debug("browser close failed", exc_info=True)

    @asynccontextmanager
    async def session(self, visible: bool = False):
        await self._finish_closing()
        if self.connecting:
            raise BrowserBusy("Close the portal login window first, then run again.")
        if self.lock.locked():
            raise BrowserBusy("The browser is busy. Try again in a minute.")
        async with self.lock:
            browser = default_browser()
            for _ in range(10):  # a browser that was just closed needs a moment to let go of the profile
                if not self._in_use(self._profile_dir(browser)):
                    break
                await asyncio.sleep(0.5)
            else:
                raise BrowserBusy(f"A {browser.label} window opened by this app is still open. Close it and try again.")
            async with self._open(browser, visible) as ctx:
                yield ctx

    async def detect_logins(self, ctx) -> dict[str, bool]:
        status = await self._detect(ctx)
        save_login_status(self.user_id, status, default_browser().key)
        return status

    async def shutdown(self) -> None:
        if self._watcher and not self._watcher.done():
            if self._proc and self._proc.poll() is None:
                await asyncio.to_thread(self._close_window, self._proc)
            self._watcher.cancel()
            await asyncio.wait({self._watcher}, timeout=10)
        if self._ctx:
            try:
                await self._ctx.close()
            except Exception:  # noqa: BLE001
                pass
        if self._pw:
            try:
                await self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
        self._pw = self._ctx = None


def save_login_status(user_id: int, status: dict[str, bool], browser_key: str) -> None:
    now = db.now()
    for platform, ok in status.items():
        db.execute("INSERT INTO portal_status (user_id, platform, logged_in, checked_at, browser) VALUES (?, ?, ?, ?, ?) "
                   "ON CONFLICT(user_id, platform) DO UPDATE SET logged_in=excluded.logged_in, "
                   "checked_at=excluded.checked_at, browser=excluded.browser",
                   (user_id, platform, int(ok), now, browser_key))


def portal_status(user_id: int) -> dict[str, dict]:
    """Saved status per portal. A login only counts for the browser it was made in."""
    try:
        key = default_browser().key
    except BrowserUnavailable:
        key = None
    rows = db.query("SELECT * FROM portal_status WHERE user_id=?", (user_id,))
    return {r["platform"]: {**r, "connected": bool(r["logged_in"]) and r["browser"] == key} for r in rows}


_managers: dict[int, BrowserManager] = {}


def manager(user_id: int) -> BrowserManager:
    if user_id not in _managers:
        _managers[user_id] = BrowserManager(user_id)
    return _managers[user_id]


async def shutdown_all() -> None:
    for m in list(_managers.values()):
        await m.shutdown()
