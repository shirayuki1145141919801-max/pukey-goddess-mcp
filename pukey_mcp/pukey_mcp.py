"""Text controls for the Windows Steam build of PUKEY GODDESS SHOT TRICK."""

import argparse
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import time
from contextlib import contextmanager
from ctypes import wintypes as wt

from gameplay import ACTIONS, CUP_PHASES, GameView, choose_direction
from ue_memory import LayoutError, SHIPPING_SHA256, Unreal


GAME = "PUKEY_GODDESS_SHOT_TRICK"
SHIPPING = GAME + "-Win64-Shipping.exe"
GAME_EXE = Path(GAME, "Binaries", "Win64", SHIPPING)
WINDOW_TITLES = {"酒鬼女神的酒诡", "酒鬼女神的酒詭", "pukey goddess shot trick", "pukey_goddess_shot_trick"}
FIELDS = {
    "level", "round", "turn", "souls", "player_drunk", "player_limit",
    "femme_drunk", "femme_limit", "hand_count",
}
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
LATEST_PROTOCOL = "2025-11-25"
STEAM_APP_ID = 4150720
PLUGIN_VERSION = "1.0.4"

KEYS = {"up": 0x57, "down": 0x53, "left": 0x41, "right": 0x44,
        "confirm": 0x20, "back": 0x1B, "interact": 0x45, "next_tab": 0x45,
        "previous_tab": 0x51, "menu": 0x4F}


class ProbeError(Exception):
    def __init__(self, status, detail, **data):
        super().__init__(detail)
        self.result = {"status": status, "detail": detail, **data}


class ModuleInfo(ct.Structure):
    _fields_ = [("base", wt.LPVOID), ("size", wt.DWORD), ("entry", wt.LPVOID)]


class Win32:
    def __init__(self):
        if os.name != "nt" or ct.sizeof(ct.c_void_p) != 8:
            raise ProbeError("unsupported_platform", "Requires 64-bit Python on Windows.")
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        user = ct.WinDLL("user32", use_last_error=True)
        self.window_callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self.enum_windows = self.bind(user.EnumWindows, wt.BOOL, self.window_callback, wt.LPARAM)
        self.window_text = self.bind(user.GetWindowTextW, ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
        self.window_pid = self.bind(user.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
        self.post_message = self.bind(user.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.map_vk = self.bind(user.MapVirtualKeyW, wt.UINT, wt.UINT, wt.UINT)
        self.create_mutex = self.bind(kernel.CreateMutexW, wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
        self.wait_for_object = self.bind(kernel.WaitForSingleObject, wt.DWORD, wt.HANDLE, wt.DWORD)
        self.release_mutex = self.bind(kernel.ReleaseMutex, wt.BOOL, wt.HANDLE)
        self.foreground = self.bind(user.GetForegroundWindow, wt.HWND)
        self.set_foreground = self.bind(user.SetForegroundWindow, wt.BOOL, wt.HWND)
        self.is_iconic = self.bind(user.IsIconic, wt.BOOL, wt.HWND)
        self.show_window = self.bind(user.ShowWindow, wt.BOOL, wt.HWND, ct.c_int)
        self.get_client_rect = self.bind(user.GetClientRect, wt.BOOL, wt.HWND, ct.POINTER(wt.RECT))
        self.client_to_screen = self.bind(user.ClientToScreen, wt.BOOL, wt.HWND, ct.POINTER(wt.POINT))
        self.window_from_point = self.bind(user.WindowFromPoint, wt.HWND, wt.POINT)
        self.get_cursor_pos = self.bind(user.GetCursorPos, wt.BOOL, ct.POINTER(wt.POINT))
        self.set_cursor_pos = self.bind(user.SetCursorPos, wt.BOOL, ct.c_int, ct.c_int)
        self.mouse_event = self.bind(user.mouse_event, None, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ct.c_size_t)
        self.open_process = self.bind(kernel.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self.close_handle = self.bind(kernel.CloseHandle, wt.BOOL, wt.HANDLE)
        self.image_name = self.bind(
            kernel.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD)
        )
        self.enum_modules = self.bind(
            kernel.K32EnumProcessModules, wt.BOOL, wt.HANDLE, ct.POINTER(wt.HMODULE),
            wt.DWORD, ct.POINTER(wt.DWORD)
        )
        self.module_info = self.bind(
            kernel.K32GetModuleInformation, wt.BOOL, wt.HANDLE, wt.HMODULE,
            ct.POINTER(ModuleInfo), wt.DWORD
        )
        self.read_memory = self.bind(
            kernel.ReadProcessMemory, wt.BOOL, wt.HANDLE, wt.LPCVOID, wt.LPVOID,
            ct.c_size_t, ct.POINTER(ct.c_size_t)
        )

    @staticmethod
    def bind(function, result, *arguments):
        function.restype = result
        function.argtypes = arguments
        return function

    def locate_window(self):
        matches = {}

        @self.window_callback
        def visit(window, _):
            title = ct.create_unicode_buffer(256)
            self.window_text(window, title, len(title))
            if title.value.strip().casefold() in WINDOW_TITLES:
                pid = wt.DWORD()
                self.window_pid(window, ct.byref(pid))
                if pid.value:
                    matches[pid.value] = (title.value.strip(), window)
            return True

        if not self.enum_windows(visit, 0):
            raise ct.WinError(ct.get_last_error())
        if not matches:
            raise ProbeError("window_not_found", "Start the game in this Windows desktop session.")
        if len(matches) != 1:
            raise ProbeError("multiple_games", "More than one matching game process is visible.")
        pid, (title, window) = next(iter(matches.items()))
        return pid, title, window

    def locate(self):
        pid, title, _ = self.locate_window()
        return pid, title

    def verify_window(self, window, pid):
        current_pid = wt.DWORD()
        self.window_pid(window, ct.byref(current_pid))
        if current_pid.value != pid:
            raise ProbeError("window_changed", "游戏窗口已关闭或重新启动。请重新读取状态。")

    @contextmanager
    def action_lock(self, pid):
        handle = self.create_mutex(None, False, f"Local\\PukeyGoddessMcp-{pid}")
        if not handle:
            raise ct.WinError(ct.get_last_error())
        try:
            result = self.wait_for_object(handle, 8_000)
            if result == 258:
                raise ProbeError("input_busy", "另一条游戏操作仍在执行。")
            if result not in (0, 0x80):
                raise ct.WinError(ct.get_last_error())
            try:
                yield
            finally:
                self.release_mutex(handle)
        finally:
            self.close_handle(handle)

    def key(self, window, pid, name, seconds=0.12):
        self.verify_window(window, pid)
        vk = KEYS[name]
        data = (self.map_vk(vk, 0) << 16) | 1
        if not self.post_message(window, 0x100, vk, data):
            raise ct.WinError(ct.get_last_error())
        try:
            time.sleep(seconds)
        finally:
            if not self.post_message(window, 0x101, vk, data | 0xC0000000):
                raise ct.WinError(ct.get_last_error())

    @contextmanager
    def foreground_window(self, window, pid, detail):
        self.verify_window(window, pid)
        if self.is_iconic(window):
            self.show_window(window, 9)
        previous = self.foreground()
        if previous != window:
            self.set_foreground(window)
            time.sleep(0.15)
        if self.foreground() != window:
            raise ProbeError("foreground_required", detail)
        try:
            yield
        finally:
            if previous and previous != window and self.foreground() == window:
                self.set_foreground(previous)

    def look(self, window, pid, dx, dy):
        with self.foreground_window(window, pid, "转动视角需要让游戏窗口取得焦点。"):
            self.mouse_event(0x0001, dx, dy, 0, 0)
            time.sleep(0.15)

    def click_comic_skip(self, window, pid, skip_available):
        self.click_overlay_button(window, pid, skip_available, center=(1620, 880), label="跳过", status_prefix="skip")

    def click_coin_flip(self, window, pid, flip_available):
        self.click_overlay_button(window, pid, flip_available, center=(960, 490), label="抛硬币", status_prefix="coin_flip")

    def click_overlay_button(self, window, pid, available, *, center, label, status_prefix):
        with self.foreground_window(window, pid, f"{label}需要让游戏窗口取得焦点。"):
            rect = wt.RECT()
            original = wt.POINT()
            if not self.get_client_rect(window, ct.byref(rect)) or not self.get_cursor_pos(ct.byref(original)):
                raise ct.WinError(ct.get_last_error())
            width, height = rect.right - rect.left, rect.bottom - rect.top
            if width < 640 or height < 360 or abs(width / height - 16 / 9) > 0.04:
                raise ProbeError(f"{status_prefix}_layout_unknown", f"当前窗口尺寸与已校准布局不同，请用画面上的{label}按钮。")
            # The reference coordinates are relative to the 1920 × 1080 game client area.
            point = wt.POINT(round(width * center[0] / 1920), round(height * center[1] / 1080))
            if not self.client_to_screen(window, ct.byref(point)):
                raise ct.WinError(ct.get_last_error())
            if self.window_from_point(point) != window or self.foreground() != window:
                raise ProbeError(f"{status_prefix}_button_obscured", f"{label}按钮被其他窗口遮挡，请重新读取状态。")
            if not self.set_cursor_pos(point.x, point.y):
                raise ct.WinError(ct.get_last_error())
            try:
                time.sleep(0.08)
                if not available() or self.foreground() != window:
                    raise ProbeError("stale_state", f"{label}画面已变化，请重新读取局面。")
                cursor = wt.POINT()
                if not self.get_cursor_pos(ct.byref(cursor)):
                    raise ct.WinError(ct.get_last_error())
                if (cursor.x, cursor.y) != (point.x, point.y) or self.window_from_point(point) != window:
                    raise ProbeError(f"{status_prefix}_button_obscured", f"{label}按钮的位置已变化，请重新读取局面。")
                self.mouse_event(0x0002, 0, 0, 0, 0)
                try:
                    time.sleep(0.08)
                finally:
                    self.mouse_event(0x0004, 0, 0, 0, 0)
                time.sleep(0.12)
            finally:
                cursor = wt.POINT()
                if self.foreground() == window and self.get_cursor_pos(ct.byref(cursor)):
                    if (cursor.x, cursor.y) == (point.x, point.y):
                        self.set_cursor_pos(original.x, original.y)

    @contextmanager
    def open(self, pid, rights):
        handle = self.open_process(rights, False, pid)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        try:
            yield handle
        finally:
            self.close_handle(handle)

    def verify_image(self, handle, expected):
        path_buffer = ct.create_unicode_buffer(32768)
        length = wt.DWORD(len(path_buffer))
        if not self.image_name(handle, 0, path_buffer, ct.byref(length)):
            raise ct.WinError(ct.get_last_error())
        actual = os.path.normcase(os.path.realpath(path_buffer.value))
        if actual != os.path.normcase(str(expected)):
            raise ProbeError("image_mismatch", "The window does not belong to the configured game executable.")

    def main_module(self, handle):
        first = wt.HMODULE()
        needed = wt.DWORD()
        if not self.enum_modules(handle, ct.byref(first), ct.sizeof(first), ct.byref(needed)):
            raise ct.WinError(ct.get_last_error())
        info = ModuleInfo()
        if not first or not self.module_info(handle, first, ct.byref(info), ct.sizeof(info)):
            raise ct.WinError(ct.get_last_error())
        return info.base, info.size

    def read(self, handle, address, size):
        if not 0x10000 <= address < (1 << 47) - size or not 1 <= size <= 2 * 1024 * 1024:
            raise ProbeError("invalid_pointer", "The game state pointer is out of range.")
        buffer = ct.create_string_buffer(size)
        actual = ct.c_size_t()
        if not self.read_memory(handle, address, buffer, size, ct.byref(actual)):
            raise ct.WinError(ct.get_last_error())
        if actual.value != size:
            raise ProbeError("partial_read", "The game changed or the memory could not be read in full.")
        return buffer.raw


def load_profile(path):
    if path is None:
        raise ProbeError("profile_required", "No validated field locations are configured for this build.")
    with path.open("r", encoding="utf-8-sig") as profile_file:
        source = json.load(profile_file)
    if not isinstance(source, dict):
        raise ValueError("profile must be an object")
    digest = source.get("shipping_sha256", "")
    fields = source.get("fields")
    if not isinstance(digest, str) or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise ValueError("shipping_sha256 must be a lowercase SHA-256 digest")
    if not isinstance(fields, dict) or not fields or not fields.keys() <= FIELDS:
        raise ValueError("fields must contain recognized game state names")
    for field, spec in fields.items():
        if not isinstance(spec, dict) or not isinstance(spec.get("offsets"), list):
            raise ValueError(f"{field} requires an offsets array")
        bounds = [spec.get("min"), spec.get("max")]
        offsets = spec["offsets"]
        if type(spec.get("rva")) is not int or not 0 <= spec["rva"] < 2**32:
            raise ValueError(f"{field} rva must be an unsigned relative address")
        if len(offsets) > 6 or any(type(offset) is not int or not 0 <= offset <= 0x10000 for offset in offsets):
            raise ValueError(f"{field} has invalid pointer offsets")
        if any(type(bound) is not int or not 0 <= bound <= 2**31 - 1 for bound in bounds) or bounds[0] > bounds[1]:
            raise ValueError(f"{field} has invalid value limits")
    return digest, fields


def decode_fields(read, base, module_size, fields):
    values = {}
    for field, spec in fields.items():
        offsets = spec["offsets"]
        width = 8 if offsets else 4
        if spec["rva"] + width > module_size:
            raise ProbeError("profile_outside_module", f"{field} starts outside the main module.")
        address = base + spec["rva"]
        for offset in offsets:
            pointer, = struct.unpack("<Q", read(address, 8))
            if pointer < 0x10000:
                raise ProbeError("state_unavailable", f"{field} is unavailable in the current scene.")
            address = pointer + offset
        value, = struct.unpack("<i", read(address, 4))
        if not spec["min"] <= value <= spec["max"]:
            raise ProbeError("state_unavailable", f"{field} is outside its calibrated bounds.")
        values[field] = value
    return values


class Game:
    def __init__(self, root, profile):
        self.exe = (root / GAME_EXE).resolve()
        self.profile = profile
        self.digest = None

    def file_digest(self):
        metadata = self.exe.stat()
        revision = (metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)
        if self.digest is None or self.digest[0] != revision:
            with self.exe.open("rb") as exe_file:
                digest = hashlib.file_digest(exe_file, "sha256").hexdigest()
            self.digest = revision, digest
        return self.digest[1]

    def probe(self, state=False, action=None):
        pid = None
        try:
            api = Win32()
            pid, title, window = api.locate_window()
            with api.open(pid, PROCESS_QUERY_LIMITED_INFORMATION) as handle:
                api.verify_image(handle, self.exe)
            with api.open(pid, PROCESS_QUERY_INFORMATION | PROCESS_VM_READ) as handle:
                api.verify_image(handle, self.exe)
                base, module_size = api.main_module(handle)

                def read(address, size):
                    return api.read(handle, address, size)

                if read(base, 2) != b"MZ":
                    raise ProbeError("image_mismatch", "Main module does not have the expected executable header.")
                if not state:
                    return {"status": "ok", "pid": pid, "title": title, "memory_read_verified": True,
                            "text_play_supported": self.file_digest() == SHIPPING_SHA256}
                if self.profile is None:
                    if self.file_digest() != SHIPPING_SHA256:
                        raise ProbeError("build_mismatch", "当前安装版本需要重新校准，游戏内存和输入功能已停止。")

                    def snapshot():
                        for attempt in range(2):
                            try:
                                return GameView(Unreal(read, base), pid).snapshot()
                            except (LayoutError, OSError):
                                if attempt:
                                    raise
                                time.sleep(0.08)

                    if action is not None:
                        with api.action_lock(pid):
                            return play(api, window, pid, snapshot, action)
                    return snapshot()
                if action is not None:
                    raise ProbeError("profile_read_only", "旧版数字偏移配置仅支持读取字段。")
                expected_digest, fields = load_profile(self.profile)
                if expected_digest != self.file_digest():
                    raise ProbeError("build_mismatch", "The profile does not match the installed executable.")
                values = decode_fields(read, base, module_size, fields)
                if values != decode_fields(read, base, module_size, fields):
                    raise ProbeError("state_changed", "The game changed during the read. Try again after the animation.")
                return {"status": "ok", "source": "process_memory", "pid": pid, "fields": values}
        except ProbeError as exc:
            return {**exc.result, "pid": pid}
        except LayoutError as exc:
            return {"status": "state_unavailable", "detail": str(exc), "pid": pid}
        except ValueError as exc:
            return {"status": "invalid_profile", "detail": str(exc), "pid": pid}
        except OSError as exc:
            code = getattr(exc, "winerror", None)
            return {
                "status": "access_denied" if code == 5 else "read_error",
                "winerror": code, "detail": str(exc), "pid": pid,
            }

    def start(self):
        result = self.probe(state=True)
        if result["status"] != "window_not_found":
            return result
        if not self.exe.is_file():
            return {"status": "game_not_installed", "detail": "未找到 Steam 游戏安装目录。"}
        if self.file_digest() != SHIPPING_SHA256:
            return {"status": "build_mismatch", "detail": "当前安装版本需要重新校准。"}
        try:
            os.startfile(f"steam://rungameid/{STEAM_APP_ID}")
        except OSError as exc:
            return {"status": "steam_launch_failed", "detail": str(exc)}
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            time.sleep(0.75)
            result = self.probe(state=True)
            if result["status"] == "ok":
                return result
            if result["status"] not in ("window_not_found", "state_unavailable", "read_error"):
                return result
        return {"status": "starting", "detail": "已请求 Steam 打开游戏。稍后调用 game_state 查看。"}


def game_root():
    package_parent = Path(__file__).resolve().parent.parent
    if (package_parent / GAME_EXE).is_file() or os.name != "nt":
        return package_parent
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        return package_parent
    libraries = [steam]
    try:
        manifest = (steam / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        manifest = ""
    libraries.extend(Path(path.replace("\\\\", "\\")) for path in re.findall(r'"path"\s*"([^"\r\n]+)"', manifest))
    for library in libraries:
        candidate = library / "steamapps" / "common" / GAME
        if (candidate / GAME_EXE).is_file():
            return candidate
    return package_parent


def focused_cup(state):
    return next((cup for cup in state.get("cups", ()) if cup["focused"]), None)


def same_cup_selection(before, after):
    def board(state):
        return [{key: value for key, value in cup.items() if key != "focused"} for cup in state.get("cups", ())]

    return (before["phase"] == after["phase"] and before["fields"] == after["fields"]
            and board(before) == board(after))


def refocus_cup(api, window, pid, snapshot, state, target):
    cups = state["cups"]
    if state["phase"] == "select_cup":
        cups = [cup for cup in cups if cup["enabled"]]
    if len(cups) < 2:
        return state
    latest = state
    directions = ("right", "left") if cups[0]["id"] == target["id"] else ("left", "right")
    for direction in directions:
        api.key(window, pid, direction)
        time.sleep(0.15)
        latest = snapshot()
        if not same_cup_selection(state, latest):
            return latest
        if focused_cup(latest) != target:
            api.key(window, pid, "right" if direction == "left" else "left")
            time.sleep(0.15)
            return snapshot()
    return latest


def play(api, window, pid, snapshot, arguments):
    action = arguments["action"]
    before = snapshot()
    if before["state_id"] != arguments["state_id"]:
        return {"status": "stale_state", "detail": "局面已变化，请根据返回的新状态决定。", "state": before}
    if action not in before["actions"]:
        return {"status": "action_unavailable", "detail": "当前局面不接受该操作。", "state": before}

    latest = before
    overlay_phase = None
    if action == "choose":
        target = arguments["target"]
        direction = arguments.get("direction")
        screen = (before["phase"], before.get("menu", {}).get("screen"))
        candidates = before.get("cups", ()) if screen[0] == "select_cup" else before["menu"]["options"]
        expected = next((option for option in candidates if option["id"] == target and option["enabled"]), None)
        if expected is None:
            return {"status": "target_unavailable", "detail": "该选项当前不可用。", "state": before}
        if before["phase"] in ("comic", "coin_flip"):
            overlay_phase = before["phase"]
        else:
            seen = set()
            for _ in range(8):
                key = choose_direction(latest, target, direction)
                if key is None or latest["state_id"] in seen:
                    break
                if key == "confirm":
                    options = latest.get("cups", ()) if screen[0] == "select_cup" else latest["menu"]["options"]
                    if {**expected, "focused": True} not in options:
                        key = None
                    break
                seen.add(latest["state_id"])
                api.key(window, pid, key)
                time.sleep(0.15)
                latest = snapshot()
                if (latest["phase"], latest.get("menu", {}).get("screen")) != screen:
                    key = None
                    break
            if key != "confirm":
                return {"status": "target_not_focused", "detail": "未能导航到指定选项。", "state": latest}

    cup_confirm = action in ("choose", "confirm") and before["phase"] in CUP_PHASES
    if cup_confirm:
        target_cup = focused_cup(latest)
        if not target_cup or (before["phase"] == "select_cup" and not target_cup["enabled"]):
            return {"status": "target_not_focused", "detail": "请先用方向键选中可用的酒杯。", "state": latest}
        if latest is before:
            latest = refocus_cup(api, window, pid, snapshot, before, target_cup)
        if not same_cup_selection(before, latest) or focused_cup(latest) != target_cup:
            return {"status": "target_not_focused", "detail": "未能重新确认指定酒杯的焦点。", "state": latest}

    if overlay_phase:
        def overlay_available():
            current = snapshot()
            return current["phase"] == overlay_phase and expected in current.get("menu", {}).get("options", ())

        if overlay_phase == "comic":
            api.click_comic_skip(window, pid, overlay_available)
        else:
            api.click_coin_flip(window, pid, overlay_available)
    elif action == "choose":
        api.key(window, pid, "confirm")
    elif action == "look":
        api.look(window, pid, arguments.get("dx", 0), arguments.get("dy", 0))
    elif action == "move":
        api.key(window, pid, arguments["direction"], arguments.get("duration_ms", 250) / 1000)
    else:
        api.key(window, pid, action)

    time.sleep(0.25)
    try:
        after = snapshot()
        if cup_confirm:
            deadline = time.monotonic() + (8 if before["phase"] == "skill_target" else 2)
            while same_cup_selection(latest, after) and time.monotonic() < deadline:
                time.sleep(0.25)
                after = snapshot()
            if same_cup_selection(latest, after):
                return {"status": "confirm_not_observed", "detail": "未观察到选杯确认生效。请先重新读取局面。",
                        "action": action, "state_changed": after["state_id"] != before["state_id"], "state": after}
        elif overlay_phase:
            deadline = time.monotonic() + (1 if overlay_phase == "comic" else 4)
            while after["phase"] == overlay_phase and time.monotonic() < deadline:
                time.sleep(0.15)
                after = snapshot()
            if after["phase"] == overlay_phase:
                status = "skip_not_observed" if overlay_phase == "comic" else "coin_flip_not_observed"
                detail = "未出现跳过过场的确认，请重新读取局面。" if overlay_phase == "comic" else "未观察到抛硬币生效，请重新读取局面。"
                return {"status": status, "detail": detail,
                        "action": action, "state_changed": after["state_id"] != before["state_id"], "state": after}
    except (OSError, LayoutError, ProbeError):
        try:
            api.verify_window(window, pid)
        except ProbeError as closed:
            return {"status": "ok", "action": action, "state_changed": True, "state": closed.result}
        raise
    motion_changed = action in ("move", "look") and before.get("search") != after.get("search")
    return {"status": "ok", "action": action,
            "state_changed": motion_changed or after["state_id"] != before["state_id"],
            "state": after}


def validate_action(arguments):
    if set(arguments) - ACTION_SCHEMA["properties"].keys():
        raise ValueError("Unknown action argument.")
    action = arguments.get("action")
    state = arguments.get("state_id")
    if action not in ACTIONS or not isinstance(state, str) or len(state) != 20:
        raise ValueError("Provide a valid action and the state_id from game_state.")
    direction = arguments.get("direction")
    if "direction" in arguments and direction not in ("up", "down", "left", "right"):
        raise ValueError("direction must be up, down, left or right.")
    if action == "choose":
        target = arguments.get("target")
        if type(target) is not int or not 1 <= target <= 40:
            raise ValueError("choose requires the target ID from menu.options or cups.")
    if action == "move" and not direction:
        raise ValueError("move requires a direction.")
    duration = arguments.get("duration_ms", 250)
    if type(duration) is not int or not 60 <= duration <= 1500:
        raise ValueError("duration_ms must be an integer between 60 and 1500.")
    dx, dy = arguments.get("dx", 0), arguments.get("dy", 0)
    if any(type(value) is not int or abs(value) > 240 for value in (dx, dy)) or (action == "look" and not (dx or dy)):
        raise ValueError("look requires dx or dy between -240 and 240.")


TOOL_DESCRIPTIONS = {
    "game_health": "检查本机 Steam 游戏窗口、内存读取权限和当前版本是否支持文字游玩。",
    "game_state": "读取实机局面、对话、菜单焦点和选项、酒杯、双方醉酒度、手牌、搜索位置及当前可执行动作。返回 state_id。",
    "game_act": "按当前局面执行一次游戏操作，并返回执行后的实机状态。choose 按选项 ID 导航并确认。每次操作前先在聊天中说出对当前台词或局面的反应、所选行动及简短理由，然后再调用本工具。",
    "game_start": "若游戏未运行，从本机 Steam 启动游戏并返回文字局面。",
}
EMPTY_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
ACTION_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["action", "state_id"],
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "state_id": {"type": "string", "description": "刚取得的游戏状态 ID。"},
        "target": {"type": "integer", "minimum": 1, "maximum": 40, "description": "choose 的选项或酒杯 ID。"},
        "direction": {"type": "string", "enum": ["up", "down", "left", "right"],
                      "description": "move 的移动方向，或 choose 的导航方向。"},
        "duration_ms": {"type": "integer", "minimum": 60, "maximum": 1500, "default": 250,
                        "description": "move 按住键多久。"},
        "dx": {"type": "integer", "minimum": -240, "maximum": 240, "description": "look 平移量，正数向右。"},
        "dy": {"type": "integer", "minimum": -240, "maximum": 240, "description": "look 垂直量，正数向下。"},
    },
}


def dispatch(game, method, params):
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if isinstance(requested, str) and requested in PROTOCOLS else LATEST_PROTOCOL
        return {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": {
            "name": "pukey-goddess", "version": PLUGIN_VERSION
        }, "instructions": (
            "玩《酒鬼女神的酒诡》的本机 Steam 实机。先调用 game_state，按 phase、actions、menu、cups "
            "决定下一步。用最新 state_id 调用 game_act。choose 用返回的选项 ID，confirm 继续对话。"
            "skill_target 时用方向键和确认选择酒诡目标；transition 时等动画结束再读。"
            "coin_flip 时用 choose 选择抛硬币。已揭晓杯子的 alcohol 是应用杯子倍率后的度数。"
            "搜索时凭文字提示和方位移动。整个过程可通过结构化文字完成。"
            "以游戏主播的方式向用户解说。遇到新台词时，先说出对台词的反应。"
            "每次游戏操作前，先在聊天中说出要做什么和简短理由，然后再操作。"
            "每次操作后重新读取局面，等待动画结束再决定下一步。不要把多次游戏决策合并成一次工具调用。"
        )}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [
            {"name": name, "description": description, "annotations": {
                "readOnlyHint": name in ("game_health", "game_state"), "openWorldHint": False},
             "inputSchema": ACTION_SCHEMA if name == "game_act" else EMPTY_SCHEMA}
            for name, description in TOOL_DESCRIPTIONS.items()
        ]}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOL_DESCRIPTIONS or not isinstance(arguments, dict):
            raise ValueError("Specify a listed tool and pass arguments as an object.")
        if name == "game_act":
            validate_action(arguments)
            result = game.probe(state=True, action=arguments)
        else:
            if arguments:
                raise ValueError("This tool takes no arguments.")
            result = game.start() if name == "game_start" else game.probe(state=name == "game_state")
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "structuredContent": result, "isError": result["status"] not in ("ok", "starting")}
    raise LookupError("Method not found")


def serve(game):
    for line in sys.stdin.buffer:
        request_id = None
        try:
            request = json.loads(line.decode("utf-8"))
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
                raise TypeError("Invalid JSON-RPC request")
            if "id" not in request:
                continue
            request_id = request["id"]
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise ValueError("params must be an object")
            reply = {"result": dispatch(game, request["method"], params)}
        except (UnicodeDecodeError, json.JSONDecodeError):
            reply = {"error": {"code": -32700, "message": "Parse error"}}
        except (TypeError, ValueError, LookupError) as exc:
            codes = {TypeError: -32600, ValueError: -32602, LookupError: -32601}
            reply = {"error": {"code": codes[type(exc)], "message": str(exc)}}
        message = {"jsonrpc": "2.0", "id": request_id, **reply}
        sys.stdout.buffer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-dir", type=Path, help="Override automatic Steam game directory discovery.")
    parser.add_argument("--profile", type=Path, help="JSON offsets calibrated against this exact build.")
    parser.add_argument("--check", action="store_true", help="Run game_health locally and exit.")
    parser.add_argument("--state", action="store_true", help="Read and print the live state locally.")
    parser.add_argument("--act", type=json.loads, help="Execute one JSON game_act request and print the result.")
    args = parser.parse_args()
    game = Game(args.game_dir or game_root(), args.profile)
    if args.check or args.state or args.act is not None:
        if args.act is not None:
            if not isinstance(args.act, dict):
                parser.error("--act requires a JSON object")
            try:
                validate_action(args.act)
            except ValueError as exc:
                parser.error(str(exc))
        result = game.probe(state=args.state or args.act is not None, action=args.act)
        print(json.dumps(result, ensure_ascii=True))
        return int(result["status"] != "ok")
    serve(game)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
