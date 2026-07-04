"""
Small Windows installer/admin panel for private hints.

The app validates a personal install code, binds it to the current device,
and shows admin-visible activation history from the bot user database.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import getpass
import hashlib
from io import BytesIO
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import queue
import shutil
import socket
import sqlite3
import sys
import threading
import time
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import urllib.error
import urllib.request
import webbrowser
import zipfile

import database as db
import psutil

try:
    from PIL import Image
except Exception:  # pragma: no cover - required by packaged Windows apps
    Image = None

try:
    import pystray
except Exception:  # pragma: no cover - optional tray dependency
    pystray = None


APP_TITLE = "Milton: приватные подсказки"
BASE_DIR = Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
PRIVATE_HINTS_SOURCE_DIR = BASE_DIR / "private_hints_files"
APP_ICON_PATH = RESOURCE_DIR / "assets" / "milton_private.ico"

# Set INSTALLER_API_URL before building the public client EXE.
DEFAULT_INSTALLER_API_URL = "https://example.com"
INSTALLER_API_URL = os.getenv("INSTALLER_API_URL", DEFAULT_INSTALLER_API_URL).strip()
HTTP_TIMEOUT_SECONDS = int(os.getenv("MILTON_HTTP_TIMEOUT_SECONDS", "15"))
HTTP_RETRY_ATTEMPTS = int(os.getenv("MILTON_HTTP_RETRY_ATTEMPTS", "3"))
HTTP_RETRY_DELAY_SECONDS = float(os.getenv("MILTON_HTTP_RETRY_DELAY_SECONDS", "1.2"))
TELEGRAM_CHANNEL_URL = "https://t.me/milton_helper"

COLOR_BG = "#090d12"
COLOR_SIDEBAR = "#0d1219"
COLOR_PANEL = "#121923"
COLOR_PANEL_SOFT = "#192332"
COLOR_PANEL_HOVER = "#223044"
COLOR_BORDER = "#2b394b"
COLOR_SHADOW = "#05070a"
COLOR_ACCENT = "#e6b85c"
COLOR_ACCENT_DARK = "#c99436"
COLOR_SECONDARY = "#58b8b1"
COLOR_TEXT = "#f3f6fa"
COLOR_MUTED = "#93a2b7"
COLOR_DANGER = "#ef6a70"
COLOR_OK = "#5ac98b"
GAME_ROOT_NAME = "Amazing Games"
GAME_HINT_RELATIVE_PATH = Path("Amazing Online") / "PC" / "amazing" / "f1_help_overlay.png"
APP_MODE = os.getenv("MILTON_INSTALLER_MODE", "both").strip().lower()
APP_CONFIG_DIR = Path(os.getenv("APPDATA", str(Path.home()))) / "MiltonPrivateHints"
APP_CONFIG_FILE = APP_CONFIG_DIR / "client_config.json"
PROTECTED_HINT_FILE = APP_CONFIG_DIR / "private_hint.dat"
APP_LOG_FILE = APP_CONFIG_DIR / "client.log"
_configured_game_process_names = os.getenv(
    "MILTON_GAME_PROCESS_NAMES",
    os.getenv("MILTON_GAME_PROCESS_NAME", ""),
)
GAME_PROCESS_NAMES = tuple(
    dict.fromkeys(
        name.strip()
        for name in (
            _configured_game_process_names.replace(";", ",").split(",")
            + ["amazing.exe", "gta_sa.exe"]
        )
        if name.strip()
    )
)
LAUNCHER_PROCESS_NAME = "AmazingLauncher.exe"
SOFT_FILE_LOCK = os.getenv("MILTON_SOFT_FILE_LOCK", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
UPDATE_CHECK_INTERVAL_MS = 5 * 60 * 1000
UPDATE_RETRY_DELAY_MS = 60 * 1000
ACCESS_CHECK_INTERVAL_MS = 8 * 1000
GAME_PROCESS_CHECK_INTERVAL_MS = 1000
ACCESS_RESULT_POLL_MS = 250
TRAY_COMMAND_POLL_MS = 250


def configure_client_logger() -> logging.Logger:
    logger = logging.getLogger("milton.private_hints")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    try:
        APP_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            APP_LOG_FILE,
            maxBytes=1024 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
        )
        logger.addHandler(handler)
    except OSError:
        logger.addHandler(logging.NullHandler())
    return logger


CLIENT_LOGGER = configure_client_logger()


class DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def apply_windows_app_identity(window: tk.Tk, app_id: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        except Exception:
            pass

    if APP_ICON_PATH.exists():
        try:
            window.iconbitmap(default=str(APP_ICON_PATH))
        except tk.TclError:
            pass


def apply_windows_window_style(window: tk.Tk) -> None:
    if os.name != "nt":
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()

        GWL_EXSTYLE = -20
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_TOOLWINDOW = 0x00000080
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_FRAMECHANGED = 0x0020
        current_style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        current_style = (current_style | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, current_style)
        ctypes.windll.user32.SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED,
        )

        preference = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd,
            33,  # DWMWA_WINDOW_CORNER_PREFERENCE
            ctypes.byref(preference),
            ctypes.sizeof(preference),
        )
    except Exception:
        # APPWINDOW/DWM styling depends on the Windows build and shell state.
        return


def device_fingerprint() -> str:
    raw = "|".join(
        [
            str(uuid.getnode()),
            socket.gethostname(),
            getpass.getuser(),
            platform.platform(),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_client_config() -> dict:
    if not APP_CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(APP_CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_client_config(config: dict) -> None:
    APP_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    APP_CONFIG_FILE.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")


def windows_startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --background'
    launcher = BASE_DIR / "private_installer_user_app.py"
    return f'"{sys.executable}" "{launcher}" --background'


def set_windows_startup(enabled: bool = True) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        )
        value_name = "MiltonPrivateHints"
        if enabled:
            winreg.SetValueEx(
                key,
                value_name,
                0,
                winreg.REG_SZ,
                windows_startup_command(),
            )
        else:
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
        return True
    except Exception as exc:
        CLIENT_LOGGER.warning("Не удалось обновить автозапуск Windows: %s", exc)
        return False


def is_windows_startup_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        )
        try:
            value, _value_type = winreg.QueryValueEx(key, "MiltonPrivateHints")
            return str(value).strip() == windows_startup_command()
        finally:
            winreg.CloseKey(key)
    except (FileNotFoundError, OSError):
        return False


def acquire_single_instance_mutex(name: str = "MiltonPrivateHints.UserApp"):
    if os.name != "nt":
        return object()
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return handle


def release_single_instance_mutex(handle) -> None:
    if os.name == "nt" and handle:
        try:
            ctypes.windll.kernel32.ReleaseMutex(handle)
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass


def is_fullscreen_app_active(current_hwnd: int | None = None) -> bool:
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd or (current_hwnd and hwnd == current_hwnd):
            return False

        rect = ctypes.wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        return rect.left <= 0 and rect.top <= 0 and width >= screen_w and height >= screen_h
    except Exception:
        return False


def short_fingerprint(value: str) -> str:
    return value[:12].upper()


def resolve_game_hint_path(game_root: Path) -> Path:
    return game_root / GAME_HINT_RELATIVE_PATH


def validate_game_root(game_root: Path) -> tuple[bool, str, Path]:
    hint_path = resolve_game_hint_path(game_root)
    if game_root.name != GAME_ROOT_NAME:
        return False, f"Выберите именно папку «{GAME_ROOT_NAME}».", hint_path
    if not hint_path.parent.exists():
        return (
            False,
            "Папка выбрана неправильно или игра установлена не полностью.\n"
            "Выберите основную папку Amazing Games.",
            hint_path,
        )
    return True, "ok", hint_path


def install_private_hint_files(target_dir: Path, variant: str) -> int:
    if not PRIVATE_HINTS_SOURCE_DIR.exists():
        raise FileNotFoundError(f"Папка с приватными подсказками не найдена: {PRIVATE_HINTS_SOURCE_DIR}")

    selected_file = None
    for source in PRIVATE_HINTS_SOURCE_DIR.rglob("*"):
        if not source.is_file() or source.suffix.lower() != ".png":
            continue
        name = source.name.lower()
        if variant == "black" and ("черн" in name or "чёрн" in name or "black" in name):
            selected_file = source
            break
        if variant == "transparent" and source.name == "f1_help_overlay.png":
            selected_file = source
            break
    if selected_file is None:
        raise FileNotFoundError("Выбранный вариант подсказки не найден.")

    store_protected_hint(selected_file.read_bytes())
    return 1


def validate_png_bytes(data: bytes) -> None:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("downloaded_file_is_not_png")

    if Image is None:
        raise RuntimeError("png_verification_is_unavailable")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != "PNG" or image.width < 1 or image.height < 1:
                raise ValueError("downloaded_file_is_not_png")
            image.verify()
    except Exception as exc:
        raise ValueError("downloaded_file_is_invalid_png") from exc


def install_png_atomically(data: bytes, destination: Path) -> None:
    validate_png_bytes(data)

    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = destination.with_name(destination.name + ".tmp")
    try:
        temp_path.write_bytes(data)
        os.replace(temp_path, destination)
    finally:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass


def extract_hint_png(zip_bytes: bytes) -> bytes:
    with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            if not member.filename.lower().endswith(".png"):
                continue
            with archive.open(member) as source:
                data = source.read()
            validate_png_bytes(data)
            return data
    raise ValueError("update_archive_has_no_png")


def protect_hint_bytes(data: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("windows_dpapi_is_required")
    input_buffer = ctypes.create_string_buffer(data, len(data))
    input_blob = DataBlob(
        len(data),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = DataBlob()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(input_blob),
        ctypes.c_wchar_p("Milton Private Hint"),
        None,
        None,
        None,
        0x1,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(output_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)


def unprotect_hint_bytes(data: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("windows_dpapi_is_required")
    input_buffer = ctypes.create_string_buffer(data, len(data))
    input_blob = DataBlob(
        len(data),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(input_blob),
        None,
        None,
        None,
        None,
        0x1,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(output_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)


def store_protected_hint(data: bytes) -> None:
    validate_png_bytes(data)
    encrypted = protect_hint_bytes(data)
    APP_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    temp_path = PROTECTED_HINT_FILE.with_name(PROTECTED_HINT_FILE.name + ".tmp")
    try:
        temp_path.write_bytes(encrypted)
        os.replace(temp_path, PROTECTED_HINT_FILE)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def load_protected_hint() -> bytes:
    data = unprotect_hint_bytes(PROTECTED_HINT_FILE.read_bytes())
    validate_png_bytes(data)
    return data


def remove_decrypted_hint(game_root: Path) -> list[str]:
    target = resolve_game_hint_path(game_root)
    legacy_suspended = target.with_name(target.name + ".milton-blocked")
    errors = []
    for path in (target, legacy_suspended):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return errors


def deploy_protected_hint(game_root: Path) -> None:
    install_png_atomically(load_protected_hint(), resolve_game_hint_path(game_root))


def acquire_soft_file_lock(path: Path):
    if not SOFT_FILE_LOCK or os.name != "nt":
        return None

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = ctypes.wintypes.HANDLE
    handle = kernel32.CreateFileW(
        str(path.resolve()),
        0x80000000,  # GENERIC_READ
        0x00000001,  # FILE_SHARE_READ only
        None,
        3,  # OPEN_EXISTING
        0x00000080,  # FILE_ATTRIBUTE_NORMAL
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle is None or handle == invalid_handle:
        error_code = ctypes.get_last_error()
        raise OSError(error_code, ctypes.FormatError(error_code), str(path))
    return handle


def release_soft_file_lock(handle) -> None:
    if handle is None or os.name != "nt":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL
    if not kernel32.CloseHandle(handle):
        error_code = ctypes.get_last_error()
        raise OSError(error_code, ctypes.FormatError(error_code))


def migrate_legacy_hint_to_protected_storage(game_root: Path) -> None:
    target = resolve_game_hint_path(game_root)
    legacy_suspended = target.with_name(target.name + ".milton-blocked")
    if not PROTECTED_HINT_FILE.exists():
        for source in (target, legacy_suspended):
            if not source.exists():
                continue
            try:
                store_protected_hint(source.read_bytes())
                break
            except (OSError, RuntimeError, ValueError):
                continue
    remove_decrypted_hint(game_root)


def detect_game_process_details() -> tuple[str | None, int | None, bool]:
    expected_names = {name.casefold() for name in GAME_PROCESS_NAMES}
    launcher_name = LAUNCHER_PROCESS_NAME.casefold()
    detected_game = None
    detected_pid = None
    launcher_running = False
    for process in psutil.process_iter(["name"]):
        try:
            process_name = str(process.info.get("name") or "").strip()
            folded_name = process_name.casefold()
            if folded_name in expected_names and detected_game is None:
                detected_game = process_name
                detected_pid = int(process.pid)
            elif folded_name == launcher_name:
                launcher_running = True
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
    return detected_game, detected_pid, launcher_running


def detect_game_process_state() -> tuple[str | None, bool]:
    detected_game, _detected_pid, launcher_running = detect_game_process_details()
    return detected_game, launcher_running


def is_game_process_running() -> bool:
    detected_game, _launcher_running = detect_game_process_state()
    return detected_game is not None


def api_error_reason(payload: dict, fallback: str = "server_error") -> str:
    reason = str(payload.get("reason", fallback))
    if reason == "key_blocked":
        return f"key_blocked::{str(payload.get('block_reason', '')).strip()}"
    if reason == "key_expired":
        return f"key_expired::{str(payload.get('expires_at', '')).strip()}"
    return reason


def access_denied_message(reason: str) -> str:
    if reason == "key_revoked":
        return (
            "Старый ключ доступа отключён из-за перехода на новое защищённое приложение. "
            "Получите новый ключ в Telegram-боте."
        )
    if reason.startswith("key_blocked"):
        block_reason = reason.partition("::")[2].strip()
        if block_reason:
            return f"Ваш ключ доступа заблокирован. Причина: {block_reason}"
        return "Ваш ключ доступа заблокирован. Обратитесь к администратору."
    if reason.startswith("key_expired"):
        return "Срок действия вашего ключа доступа истёк. Обратитесь к администратору."
    if reason == "server_unavailable":
        return "Не удалось подключиться к серверу. Проверьте интернет или попробуйте позже. Если вы находитесь в РФ и соединение не работает без VPN, сообщите администратору. Приватная подсказка временно отключена."
    if reason == "already_used_on_other_device":
        return "Ключ доступа привязан к другому устройству. Обратитесь к администратору."
    if reason == "device_not_activated":
        return "Это устройство не активировано для данного ключа. Обратитесь к администратору."
    if reason == "telegram_username_required":
        return "Введите Telegram username, к которому привязан этот ключ, и повторите активацию."
    if reason == "telegram_username_mismatch":
        return "Telegram username не совпадает с пользователем, для которого выдан ключ. Проверьте @username или обратитесь к администратору."
    if reason == "code_not_found":
        return "Сохранённый ключ доступа больше не найден. Обратитесь к администратору."
    return "Доступ к приватной подсказке не подтверждён. Обратитесь к администратору."


def format_telegram_user(username: str | None, user_id) -> str:
    clean_username = str(username or "").strip().lstrip("@")
    if clean_username:
        return f"@{clean_username}"
    clean_user_id = str(user_id or "").strip()
    if clean_user_id:
        return f"tg://user?id={clean_user_id}"
    return "Не указан"


def admin_status_label(status: str) -> str:
    return {
        "active": "Активен",
        "used": "Использован",
        "blocked": "Заблокирован",
        "expired": "Истёк",
        "revoked": "Отозван",
    }.get(str(status or "").strip().lower(), "Неизвестен")


def network_error_message(exc: BaseException) -> str:
    detail = str(exc)
    if isinstance(exc, urllib.error.URLError) and getattr(exc, "reason", None):
        detail = str(exc.reason)
    lower_detail = detail.lower()
    if "timed out" in lower_detail or "timeout" in lower_detail:
        reason = "истекло время ожидания ответа сервера"
    elif "connection refused" in lower_detail:
        reason = "сервер отклонил подключение"
    elif "no route" in lower_detail or "network is unreachable" in lower_detail:
        reason = "сеть недоступна"
    elif "name or service not known" in lower_detail or "getaddrinfo" in lower_detail:
        reason = "не удалось определить адрес сервера"
    elif "forcibly closed" in lower_detail or "reset" in lower_detail:
        reason = "соединение было сброшено"
    else:
        reason = detail or "неизвестная ошибка сети"
    return (
        "Не удалось подключиться к серверу. Проверьте интернет или попробуйте позже. "
        "Если вы находитесь в РФ и соединение не работает без VPN, сообщите администратору. "
        f"Причина: {reason}"
    )


def open_request_with_retries(request: urllib.request.Request, timeout: int | float | None = None):
    last_error: BaseException | None = None
    request_timeout = timeout or HTTP_TIMEOUT_SECONDS
    attempts = max(1, HTTP_RETRY_ATTEMPTS)
    for attempt in range(1, attempts + 1):
        try:
            return urllib.request.urlopen(request, timeout=request_timeout)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            last_error = exc
            CLIENT_LOGGER.warning(
                "Попытка подключения %s/%s не удалась: %s",
                attempt,
                attempts,
                exc,
            )
            if attempt < attempts:
                time.sleep(HTTP_RETRY_DELAY_SECONDS)
    if last_error is not None:
        raise last_error
    raise OSError("connection_failed")


def fetch_api_health() -> dict:
    request = urllib.request.Request(
        INSTALLER_API_URL.rstrip("/") + "/health",
        method="GET",
    )
    with open_request_with_retries(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("reason", "server_error")))
    return payload


def request_private_hint_archive(
    endpoint: str,
    code: str,
    install_path: str,
    fingerprint: str,
    variant: str,
    telegram_username: str = "",
) -> tuple[bool, str, bytes]:
    payload = {
        "code": code,
        "device_fingerprint": fingerprint,
        "computer_name": socket.gethostname(),
        "os_user": getpass.getuser(),
        "platform": platform.platform(),
        "install_path": install_path,
        "variant": variant,
        "telegram_username": telegram_username.strip().lstrip("@"),
    }
    request = urllib.request.Request(
        INSTALLER_API_URL.rstrip("/") + endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with open_request_with_retries(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            return True, "ok", response.read()
    except urllib.error.HTTPError as exc:
        try:
            error_payload = json.loads(exc.read().decode("utf-8"))
            return False, api_error_reason(error_payload), b""
        except Exception:
            return False, f"server_error_{exc.code}", b""
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        return False, f"connection_error: {network_error_message(exc)}", b""


def activate_code_remotely(
    code: str,
    install_path: str,
    fingerprint: str,
    variant: str,
    telegram_username: str = "",
) -> tuple[bool, str, int]:
    ok, reason, zip_bytes = request_private_hint_archive(
        "/activate",
        code,
        install_path,
        fingerprint,
        variant,
        telegram_username,
    )
    if not ok:
        return False, reason, 0

    try:
        store_protected_hint(extract_hint_png(zip_bytes))
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
        return False, "invalid_update_file", 0
    return True, "ok", 1


def download_hint_update_remotely(
    code: str,
    install_path: str,
    fingerprint: str,
    variant: str,
    telegram_username: str = "",
) -> tuple[bool, str, int]:
    ok, reason, zip_bytes = request_private_hint_archive(
        "/download-update",
        code,
        install_path,
        fingerprint,
        variant,
        telegram_username,
    )
    if not ok:
        return False, reason, 0

    try:
        store_protected_hint(extract_hint_png(zip_bytes))
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
        return False, "invalid_update_file", 0
    return True, "ok", 1


def fetch_admin_items(endpoint: str, token: str) -> list[dict]:
    request = urllib.request.Request(
        INSTALLER_API_URL.rstrip("/") + endpoint,
        headers={"X-Admin-Token": token.strip()},
        method="GET",
    )
    with open_request_with_retries(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("reason", "server_error")))
    return list(payload.get("items", []))


def upload_admin_hint_file(file_path: Path, variant: str, token: str) -> dict:
    request = urllib.request.Request(
        INSTALLER_API_URL.rstrip("/") + "/admin/upload-hint",
        data=file_path.read_bytes(),
        headers={
            "X-Admin-Token": token.strip(),
            "X-Hint-Variant": variant,
            "Content-Type": "image/png",
        },
        method="POST",
    )
    with open_request_with_retries(request, timeout=45) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("reason", "server_error")))
    return payload


def fetch_hint_versions() -> dict:
    request = urllib.request.Request(
        INSTALLER_API_URL.rstrip("/") + "/hint-versions",
        method="GET",
    )
    with open_request_with_retries(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("reason", "server_error")))
    return dict(payload.get("versions", {}))


def fetch_key_status(code: str, fingerprint: str, telegram_username: str = "") -> dict:
    request = urllib.request.Request(
        INSTALLER_API_URL.rstrip("/") + "/key-status",
        data=json.dumps(
            {
                "code": code.strip(),
                "device_fingerprint": fingerprint.strip(),
                "telegram_username": telegram_username.strip().lstrip("@"),
            }
        ).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with open_request_with_retries(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(api_error_reason(payload))
    return payload


def update_admin_key_status(
    endpoint: str,
    code: str,
    token: str,
    reason: str = "",
) -> dict:
    request = urllib.request.Request(
        INSTALLER_API_URL.rstrip("/") + endpoint,
        data=json.dumps({"code": code.strip(), "reason": reason.strip()}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Admin-Token": token.strip(),
        },
        method="POST",
    )
    with open_request_with_retries(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(api_error_reason(payload))
    return payload


class InstallerApp(tk.Tk):
    def __init__(self, mode: str = APP_MODE, background: bool = False) -> None:
        super().__init__()
        self.mode = mode if mode in {"user", "admin", "both"} else "both"
        self.background = background
        self.client_config = load_client_config()
        if self.mode == "user" and self.client_config.get("install_path"):
            migrate_legacy_hint_to_protected_storage(
                Path(self.client_config["install_path"])
            )
        self._update_check_running = False
        self._update_after_id = None
        self._update_result_queue = queue.Queue()
        self._update_result_poll_after_id = None
        self._access_check_running = False
        self._access_allowed = False
        self._access_result_queue = queue.Queue()
        self._access_monitor_after_id = None
        self._access_result_poll_after_id = None
        self._last_access_request_at = 0.0
        self._hint_lock_handle = None
        self._file_lock_warning_shown = False
        self._closing_for_exit = False
        self._tray_icon = None
        self._tray_thread = None
        self._tray_commands = queue.Queue()
        self._tray_poll_after_id = None
        self._window_drag_origin = None
        self._frameless_restore_pending = False
        self._last_access_denial = ""
        self._last_protection_action = "Ожидание первой проверки"
        activated = bool(
            self.client_config.get("code")
            and self.client_config.get("install_path")
        )
        self._autostart_enabled = is_windows_startup_enabled()
        if self.mode == "user" and activated:
            self.client_config["start_with_windows"] = True
            save_client_config(self.client_config)
            self._autostart_enabled = set_windows_startup(True)
        self._diagnostics = {
            "api": "ожидание проверки",
            "activation": "загружена" if self.client_config.get("code") else "не загружена",
            "access": "не проверен",
            "game_process": "не обнаружен",
            "launcher_only": False,
            "file_lock": (
                "ожидает создания PNG"
                if SOFT_FILE_LOCK
                else "отключена настройкой"
            ),
            "autostart": (
                "включён автоматически"
                if self._autostart_enabled
                else "будет включён после активации"
            ),
            "png_placed_at": "ещё не создавался",
            "last_update": "ещё не проверялось",
        }
        self.app_title = "Milton: управление доступом" if self.mode == "admin" else APP_TITLE
        self.title(self.app_title)
        if os.name == "nt":
            self.overrideredirect(True)
        apply_windows_app_identity(
            self,
            "Milton.PrivateAdmin" if self.mode == "admin" else "Milton.PrivateHints",
        )
        if self.mode == "admin":
            self.geometry("1180x820")
            self.minsize(1080, 760)
        else:
            self.geometry("1180x800")
            self.minsize(1120, 740)
        self.configure(bg=COLOR_BG)

        self.fingerprint = device_fingerprint()
        CLIENT_LOGGER.info(
            "Запуск приложения: mode=%s, api=%s, activation_loaded=%s, processes=%s, soft_lock=%s",
            self.mode,
            INSTALLER_API_URL or "disabled",
            bool(self.client_config.get("code")),
            ",".join(GAME_PROCESS_NAMES),
            SOFT_FILE_LOCK,
        )
        self._configure_style()
        self._build_modern_ui()
        self.bind("<Map>", self._restore_frameless_window, add="+")
        self.after(100, self._apply_window_style)
        if self.mode == "user":
            self.protocol("WM_DELETE_WINDOW", self._handle_user_close)
            self._setup_tray_icon()
        if self.mode == "user":
            self.after(300, self._apply_saved_client_config)
            self._access_result_poll_after_id = self.after(
                ACCESS_RESULT_POLL_MS,
                self._poll_access_results,
            )
            self._update_result_poll_after_id = self.after(
                ACCESS_RESULT_POLL_MS,
                self._poll_update_results,
            )
            self._access_monitor_after_id = self.after(500, self._start_access_monitor)
            self._update_after_id = self.after(1500, self._start_update_checker)
            if self.background and self.client_config.get("code"):
                self.after(600, self.hide_to_background)

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("TNotebook", background=COLOR_BG, borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=COLOR_PANEL_SOFT,
            foreground=COLOR_TEXT,
            padding=(18, 8),
            borderwidth=0,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", COLOR_ACCENT)],
            foreground=[("selected", "#111827")],
        )
        style.configure("TFrame", background=COLOR_BG)
        style.configure("Panel.TFrame", background=COLOR_PANEL)
        style.configure("Soft.TFrame", background=COLOR_PANEL_SOFT)
        style.configure(
            "Glass.TFrame",
            background=COLOR_PANEL,
            bordercolor=COLOR_BORDER,
            borderwidth=1,
            relief="solid",
        )
        style.configure("TLabel", background=COLOR_BG, foreground=COLOR_TEXT, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=COLOR_BG, foreground=COLOR_MUTED, font=("Segoe UI", 9))
        style.configure("Panel.TLabel", background=COLOR_PANEL, foreground=COLOR_TEXT, font=("Segoe UI", 10))
        style.configure("PanelMuted.TLabel", background=COLOR_PANEL, foreground=COLOR_MUTED, font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=COLOR_BG, foreground=COLOR_TEXT, font=("Segoe UI Semibold", 23))
        style.configure("Subtitle.TLabel", background=COLOR_BG, foreground=COLOR_MUTED, font=("Segoe UI", 10))
        style.configure("Section.TLabel", background=COLOR_PANEL, foreground=COLOR_TEXT, font=("Segoe UI Semibold", 16))
        style.configure("Eyebrow.TLabel", background=COLOR_BG, foreground=COLOR_SECONDARY, font=("Segoe UI Semibold", 9))
        style.configure("Accent.TButton", font=("Segoe UI Semibold", 10), padding=(15, 9), borderwidth=0)
        style.map(
            "Accent.TButton",
            background=[("active", COLOR_ACCENT_DARK), ("!disabled", COLOR_ACCENT)],
            foreground=[("!disabled", "#111827")],
        )
        style.configure("TButton", font=("Segoe UI Semibold", 10), padding=(12, 8), borderwidth=0)
        style.map(
            "TButton",
            background=[("active", COLOR_PANEL_HOVER), ("!disabled", COLOR_PANEL_SOFT)],
            foreground=[("!disabled", COLOR_TEXT)],
        )
        style.configure("TRadiobutton", background=COLOR_PANEL, foreground=COLOR_TEXT, font=("Segoe UI", 10))
        style.map("TRadiobutton", background=[("active", COLOR_PANEL)], foreground=[("active", COLOR_ACCENT)])
        style.configure("TEntry", padding=(10, 8), fieldbackground=COLOR_PANEL_SOFT, foreground=COLOR_TEXT)
        style.configure(
            "TLabelframe",
            background=COLOR_PANEL,
            foreground=COLOR_TEXT,
            bordercolor=COLOR_BORDER,
            borderwidth=1,
            relief="solid",
        )
        style.configure("TLabelframe.Label", background=COLOR_PANEL, foreground=COLOR_TEXT, font=("Segoe UI Semibold", 10))
        style.configure(
            "Treeview",
            background=COLOR_PANEL,
            fieldbackground=COLOR_PANEL,
            foreground=COLOR_TEXT,
            bordercolor=COLOR_BORDER,
            lightcolor=COLOR_BORDER,
            darkcolor=COLOR_BORDER,
            rowheight=31,
            font=("Segoe UI", 9),
        )
        style.map(
            "Treeview",
            background=[("selected", COLOR_PANEL_HOVER)],
            foreground=[("selected", COLOR_TEXT)],
        )
        style.configure(
            "Treeview.Heading",
            background=COLOR_PANEL_SOFT,
            foreground=COLOR_MUTED,
            relief="flat",
            padding=(8, 8),
            font=("Segoe UI Semibold", 9),
        )
        style.map("Treeview.Heading", background=[("active", COLOR_PANEL_HOVER)])
        style.configure(
            "Vertical.TScrollbar",
            background=COLOR_PANEL_SOFT,
            troughcolor=COLOR_PANEL,
            bordercolor=COLOR_PANEL,
            arrowcolor=COLOR_MUTED,
            lightcolor=COLOR_PANEL_SOFT,
            darkcolor=COLOR_PANEL_SOFT,
        )
        style.map("Vertical.TScrollbar", background=[("active", COLOR_PANEL_HOVER)])

    def _glass_card(self, parent: tk.Widget, padding: int = 18) -> tuple[tk.Frame, tk.Frame]:
        shadow = tk.Frame(parent, bg=COLOR_SHADOW, bd=0, highlightthickness=0)
        surface = tk.Frame(
            shadow,
            bg=COLOR_PANEL,
            bd=0,
            highlightthickness=1,
            highlightbackground=COLOR_BORDER,
            highlightcolor=COLOR_BORDER,
        )
        surface.pack(fill=tk.BOTH, expand=True, padx=(0, 2), pady=(0, 2))
        content = tk.Frame(surface, bg=COLOR_PANEL, bd=0)
        content.pack(fill=tk.BOTH, expand=True, padx=padding, pady=padding)
        return shadow, content

    def _enable_button_hover(self, parent: tk.Widget) -> None:
        for child in parent.winfo_children():
            if isinstance(child, tk.Button) and not getattr(child, "_skip_auto_hover", False):
                child.bind("<Enter>", self._on_button_enter, add="+")
                child.bind("<Leave>", self._on_button_leave, add="+")
                child.configure(cursor="hand2")
            self._enable_button_hover(child)

    def _on_button_enter(self, event) -> None:
        button = event.widget
        if str(button.cget("state")) == tk.DISABLED:
            return
        button._hover_previous_bg = button.cget("bg")
        button.configure(bg=button.cget("activebackground") or COLOR_PANEL_HOVER)

    def _on_button_leave(self, event) -> None:
        button = event.widget
        previous = getattr(button, "_hover_previous_bg", None)
        if previous:
            button.configure(bg=previous)
            button._hover_previous_bg = None

    def _build_ui(self) -> None:
        self.shell = tk.Frame(self, bg=COLOR_BG, highlightthickness=1, highlightbackground="#2d3748")
        self.shell.pack(fill=tk.BOTH, expand=True)

        body = tk.Frame(self.shell, bg=COLOR_BG)
        body.pack(fill=tk.BOTH, expand=True)

        sidebar = tk.Frame(body, bg="#111827", width=220)
        sidebar.pack(side=tk.LEFT, fill=tk.Y)
        sidebar.pack_propagate(False)

        tk.Label(
            sidebar,
            text="MILTON",
            bg="#111827",
            fg=COLOR_ACCENT,
            font=("Segoe UI Semibold", 17),
        ).pack(anchor=tk.W, padx=22, pady=(26, 0))
        tk.Label(
            sidebar,
            text="АДМИН-ПАНЕЛЬ" if self.mode == "admin" else "ПРИВАТНЫЕ ПОДСКАЗКИ",
            bg="#111827",
            fg=COLOR_TEXT,
            font=("Segoe UI Semibold", 13),
        ).pack(anchor=tk.W, padx=22, pady=(0, 22))

        self.install_nav = None
        self.admin_nav = None
        if self.mode in {"user", "both"}:
            self.install_nav = self._nav_button(sidebar, "Установка", lambda: self.show_page("install"))
            self.install_nav.pack(fill=tk.X, padx=14, pady=(0, 8))
        if self.mode in {"admin", "both"}:
            self.admin_nav = self._nav_button(sidebar, "Админ-панель", lambda: self.show_page("admin"))
            self.admin_nav.pack(fill=tk.X, padx=14)

        tk.Frame(sidebar, bg="#111827").pack(fill=tk.BOTH, expand=True)
        tk.Label(
            sidebar,
            text="Закрытый доступ\nдля Amazing Online",
            bg="#111827",
            fg=COLOR_MUTED,
            justify=tk.LEFT,
            font=("Segoe UI", 9),
        ).pack(anchor=tk.W, padx=22, pady=(0, 22))

        content = tk.Frame(body, bg=COLOR_BG)
        content.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.user_tab = None
        self.admin_tab = None
        if self.mode in {"user", "both"}:
            self.user_tab = ttk.Frame(content)
            self.user_tab.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._build_user_tab()
        if self.mode in {"admin", "both"}:
            self.admin_tab = ttk.Frame(content)
            self.admin_tab.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._build_admin_tab()

        self.show_page("admin" if self.mode == "admin" else "install")

    def _nav_button(self, parent: tk.Widget, text: str, command) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg="#111827",
            fg=COLOR_MUTED,
            activebackground=COLOR_PANEL_SOFT,
            activeforeground=COLOR_TEXT,
            relief=tk.FLAT,
            bd=0,
            anchor="w",
            padx=18,
            pady=14,
            font=("Segoe UI Semibold", 10),
        )

    def _build_modern_ui(self) -> None:
        self.shell = tk.Frame(
            self,
            bg=COLOR_BG,
            highlightthickness=1,
            highlightbackground=COLOR_BORDER,
        )
        self.shell.pack(fill=tk.BOTH, expand=True)

        self._build_custom_titlebar(self.shell)

        body = tk.Frame(self.shell, bg=COLOR_BG)
        body.pack(fill=tk.BOTH, expand=True)

        sidebar = tk.Frame(body, bg=COLOR_SIDEBAR, width=238)
        sidebar.pack(side=tk.LEFT, fill=tk.Y)
        sidebar.pack_propagate(False)

        brand_row = tk.Frame(sidebar, bg=COLOR_SIDEBAR)
        brand_row.pack(fill=tk.X, padx=20, pady=(24, 24))
        tk.Label(
            brand_row,
            text="M",
            bg=COLOR_ACCENT,
            fg="#101419",
            width=3,
            font=("Segoe UI Semibold", 15),
        ).pack(side=tk.LEFT, ipady=6)
        brand_text = tk.Frame(brand_row, bg=COLOR_SIDEBAR)
        brand_text.pack(side=tk.LEFT, padx=(12, 0))
        tk.Label(
            brand_text,
            text="MILTON",
            bg=COLOR_SIDEBAR,
            fg=COLOR_TEXT,
            font=("Segoe UI Semibold", 15),
        ).pack(anchor=tk.W)
        tk.Label(
            brand_text,
            text="УПРАВЛЕНИЕ" if self.mode == "admin" else "ПРИВАТНЫЕ ПОДСКАЗКИ",
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            font=("Segoe UI Semibold", 8),
        ).pack(anchor=tk.W)

        tk.Label(
            sidebar,
            text="РАЗДЕЛЫ",
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            font=("Segoe UI Semibold", 8),
        ).pack(anchor=tk.W, padx=22, pady=(0, 8))

        self.install_nav = None
        self.admin_nav = None
        if self.mode in {"user", "both"}:
            self.install_nav = self._modern_nav_button(
                sidebar,
                "УСТАНОВКА",
                lambda: self.show_page("install"),
            )
            self.install_nav.pack(fill=tk.X, padx=14, pady=(0, 8))
        if self.mode in {"admin", "both"}:
            self.admin_nav = self._modern_nav_button(
                sidebar,
                "АДМИН-ПАНЕЛЬ",
                lambda: self.show_page("admin"),
            )
            self.admin_nav.pack(fill=tk.X, padx=14)

        tk.Frame(sidebar, bg=COLOR_SIDEBAR).pack(fill=tk.BOTH, expand=True)
        connection_row = tk.Frame(sidebar, bg=COLOR_SIDEBAR)
        connection_row.pack(fill=tk.X, padx=22, pady=(0, 10))
        tk.Label(
            connection_row,
            text="\u25cf",
            bg=COLOR_SIDEBAR,
            fg=COLOR_SECONDARY if INSTALLER_API_URL else COLOR_ACCENT,
            font=("Segoe UI", 10),
        ).pack(side=tk.LEFT)
        tk.Label(
            connection_row,
            text="API ПОДКЛЮЧЁН" if INSTALLER_API_URL else "ЛОКАЛЬНЫЙ РЕЖИМ",
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            font=("Segoe UI Semibold", 8),
        ).pack(side=tk.LEFT, padx=(7, 0))
        tk.Label(
            sidebar,
            text="ПРИВАТНЫЙ ДОСТУП\nAMAZING ONLINE",
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            justify=tk.LEFT,
            font=("Segoe UI Semibold", 8),
        ).pack(anchor=tk.W, padx=22, pady=(0, 22))

        content = tk.Frame(body, bg=COLOR_BG)
        content.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        topbar = tk.Frame(content, bg=COLOR_BG, height=72)
        topbar.pack(fill=tk.X, padx=24, pady=(18, 0))
        topbar.pack_propagate(False)
        heading = "Доступ и установка" if self.mode != "admin" else "Управление приватным доступом"
        subheading = "Безопасная доставка подсказок" if self.mode != "admin" else "Ключи, устройства и обновления"
        heading_block = tk.Frame(topbar, bg=COLOR_BG)
        heading_block.pack(side=tk.LEFT, fill=tk.Y)
        tk.Label(
            heading_block,
            text=heading,
            bg=COLOR_BG,
            fg=COLOR_TEXT,
            font=("Segoe UI Semibold", 20),
        ).pack(anchor=tk.W)
        tk.Label(
            heading_block,
            text=subheading,
            bg=COLOR_BG,
            fg=COLOR_MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor=tk.W, pady=(2, 0))
        tk.Label(
            topbar,
            text="В СЕТИ" if INSTALLER_API_URL else "ЛОКАЛЬНО",
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_SECONDARY if INSTALLER_API_URL else COLOR_ACCENT,
            padx=12,
            pady=7,
            font=("Segoe UI Semibold", 8),
        ).pack(side=tk.RIGHT, pady=(4, 0))

        page_host = tk.Frame(content, bg=COLOR_BG)
        page_host.pack(fill=tk.BOTH, expand=True)
        self.user_tab = None
        self.admin_tab = None
        if self.mode in {"user", "both"}:
            self.user_tab = tk.Frame(page_host, bg=COLOR_BG)
            self.user_tab.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._build_user_tab()
        if self.mode in {"admin", "both"}:
            self.admin_tab = tk.Frame(page_host, bg=COLOR_BG)
            self.admin_tab.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._build_admin_tab()

        self.show_page("admin" if self.mode == "admin" else "install")
        self._enable_button_hover(self.shell)

    def _build_custom_titlebar(self, parent: tk.Widget) -> None:
        titlebar = tk.Frame(parent, bg=COLOR_SIDEBAR, height=40)
        titlebar.pack(fill=tk.X)
        titlebar.pack_propagate(False)

        title_group = tk.Frame(titlebar, bg=COLOR_SIDEBAR)
        title_group.pack(side=tk.LEFT, fill=tk.Y, padx=(14, 0))
        title_mark = tk.Label(
            title_group,
            text="M",
            bg=COLOR_ACCENT,
            fg="#101419",
            width=2,
            font=("Segoe UI Semibold", 9),
        )
        title_mark.pack(side=tk.LEFT, pady=8)
        title_text = tk.Label(
            title_group,
            text=self.app_title,
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            font=("Segoe UI Semibold", 9),
        )
        title_text.pack(side=tk.LEFT, padx=(9, 0))

        close_command = self._handle_user_close if self.mode == "user" else self.exit_application
        close_button = tk.Button(
            titlebar,
            text="X",
            command=close_command,
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            activebackground=COLOR_DANGER,
            activeforeground=COLOR_TEXT,
            relief=tk.FLAT,
            bd=0,
            width=5,
            font=("Segoe UI Semibold", 10),
            cursor="hand2",
        )
        close_button.pack(side=tk.RIGHT, fill=tk.Y)
        minimize_button = tk.Button(
            titlebar,
            text="-",
            command=self.minimize_window,
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            activebackground=COLOR_PANEL_HOVER,
            activeforeground=COLOR_TEXT,
            relief=tk.FLAT,
            bd=0,
            width=5,
            font=("Segoe UI Semibold", 11),
            cursor="hand2",
        )
        minimize_button.pack(side=tk.RIGHT, fill=tk.Y)

        if self.mode == "user":
            telegram_button = tk.Button(
                titlebar,
                text="TG  Наш Telegram",
                command=self.open_telegram_channel,
                bg=COLOR_SIDEBAR,
                fg="#58aee8",
                activebackground="#229ed9",
                activeforeground="#ffffff",
                relief=tk.FLAT,
                bd=0,
                padx=14,
                font=("Segoe UI Semibold", 9),
                cursor="hand2",
            )
            telegram_button.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 6))

        for widget in (titlebar, title_group, title_mark, title_text):
            widget.bind("<ButtonPress-1>", self._start_window_drag)
            widget.bind("<B1-Motion>", self._drag_window)

    def _start_window_drag(self, event) -> None:
        self._window_drag_origin = (
            event.x_root,
            event.y_root,
            self.winfo_x(),
            self.winfo_y(),
        )

    def _drag_window(self, event) -> None:
        if not self._window_drag_origin:
            return
        start_x, start_y, window_x, window_y = self._window_drag_origin
        self.geometry(
            f"+{window_x + event.x_root - start_x}+{window_y + event.y_root - start_y}"
        )

    def open_telegram_channel(self) -> None:
        try:
            if not webbrowser.open(TELEGRAM_CHANNEL_URL, new=2):
                raise RuntimeError("link_handler_unavailable")
        except Exception as exc:
            CLIENT_LOGGER.warning("Не удалось открыть Telegram-канал: %s", exc)
            messagebox.showwarning(
                APP_TITLE,
                "Не удалось открыть наш Telegram. Проверьте браузер или приложение Telegram.",
            )

    def minimize_window(self) -> None:
        if os.name == "nt":
            self._frameless_restore_pending = True
            self.overrideredirect(False)
            self.iconify()
            return
        self.iconify()

    def _restore_frameless_window(self, _event=None) -> None:
        if not self._frameless_restore_pending or self.state() == "iconic":
            return
        self._frameless_restore_pending = False
        if os.name == "nt":
            self.after(10, lambda: self.overrideredirect(True))

    def _modern_nav_button(self, parent: tk.Widget, text: str, command) -> tk.Button:
        button = tk.Button(
            parent,
            text=text,
            command=command,
            bg=COLOR_SIDEBAR,
            fg=COLOR_MUTED,
            activebackground=COLOR_PANEL_HOVER,
            activeforeground=COLOR_TEXT,
            relief=tk.FLAT,
            bd=0,
            anchor="w",
            padx=16,
            pady=13,
            font=("Segoe UI Semibold", 9),
            cursor="hand2",
        )
        button._skip_auto_hover = True
        return button

    def show_page(self, page: str) -> None:
        active_bg = COLOR_PANEL_SOFT
        inactive_bg = COLOR_SIDEBAR
        if page == "admin":
            if self.admin_tab is not None:
                self.admin_tab.tkraise()
            if self.admin_nav is not None:
                self.admin_nav.configure(bg=active_bg, fg=COLOR_TEXT)
            if self.install_nav is not None:
                self.install_nav.configure(bg=inactive_bg, fg=COLOR_MUTED)
        else:
            if self.user_tab is not None:
                self.user_tab.tkraise()
            if self.install_nav is not None:
                self.install_nav.configure(bg=active_bg, fg=COLOR_TEXT)
            if self.admin_nav is not None:
                self.admin_nav.configure(bg=inactive_bg, fg=COLOR_MUTED)

    def _setup_tray_icon(self) -> None:
        if pystray is None or Image is None:
            return
        try:
            if APP_ICON_PATH.exists():
                icon_image = Image.open(APP_ICON_PATH).convert("RGBA")
            else:
                icon_image = Image.new("RGB", (64, 64), "#f4c542")
            self._tray_icon = pystray.Icon(
                "MiltonPrivateHints",
                icon_image,
                APP_TITLE,
                menu=pystray.Menu(
                    pystray.MenuItem("Открыть", self._on_tray_open, default=True),
                    pystray.MenuItem("Выйти", self._on_tray_exit),
                ),
            )
            self._tray_thread = threading.Thread(
                target=self._tray_icon.run,
                daemon=True,
            )
            self._tray_thread.start()
            self._schedule_tray_command_poll()
        except Exception:
            self._tray_icon = None

    def _on_tray_open(self, _icon, _item) -> None:
        self._tray_commands.put("open")

    def _on_tray_exit(self, _icon, _item) -> None:
        self._tray_commands.put("exit")

    def _schedule_tray_command_poll(self) -> None:
        if self._closing_for_exit or self._tray_poll_after_id is not None:
            return
        self._tray_poll_after_id = self.after(
            TRAY_COMMAND_POLL_MS,
            self._process_tray_commands,
        )

    def _process_tray_commands(self) -> None:
        self._tray_poll_after_id = None
        if self._closing_for_exit:
            return

        while True:
            try:
                command = self._tray_commands.get_nowait()
            except queue.Empty:
                break
            if command == "open":
                self.show_from_background()
            elif command == "exit":
                self.exit_application()
                return

        self._schedule_tray_command_poll()

    def show_from_background(self) -> None:
        if self._closing_for_exit:
            return
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()
        self.after(100, self._apply_window_style)

    def hide_to_background(self) -> None:
        if self._closing_for_exit:
            return
        tray_is_running = (
            self._tray_icon is not None
            and self._tray_thread is not None
            and self._tray_thread.is_alive()
        )
        if not tray_is_running:
            if self._tray_icon is not None:
                try:
                    self._tray_icon.stop()
                except Exception:
                    pass
            self._tray_icon = None
            self._setup_tray_icon()
        if (
            self._tray_icon is None
            or self._tray_thread is None
            or not self._tray_thread.is_alive()
        ):
            messagebox.showerror(
                APP_TITLE,
                "Не удалось запустить значок в области уведомлений. Окно приложения останется открытым.",
            )
            return
        self.withdraw()

    def exit_application(self) -> None:
        if self._closing_for_exit:
            return
        self._closing_for_exit = True
        for after_id in (
            self._update_after_id,
            self._update_result_poll_after_id,
            self._access_monitor_after_id,
            self._access_result_poll_after_id,
            self._tray_poll_after_id,
        ):
            if after_id is None:
                continue
            try:
                self.after_cancel(after_id)
            except tk.TclError:
                pass
        self._update_after_id = None
        self._update_result_poll_after_id = None
        self._access_monitor_after_id = None
        self._access_result_poll_after_id = None
        self._tray_poll_after_id = None
        install_path = self.client_config.get("install_path", "")
        if self.mode == "user" and install_path:
            self._remove_exposed_hint(
                Path(install_path),
                "PNG удалён: приложение полностью закрывается",
            )
        else:
            self._release_hint_file_lock()
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        if (
            self._tray_thread is not None
            and self._tray_thread.is_alive()
            and threading.current_thread() is not self._tray_thread
        ):
            self._tray_thread.join(timeout=2)
        self.destroy()

    def set_variant(self, variant: str) -> None:
        self.variant_var.set(variant)
        selected = {
            "bg": COLOR_ACCENT,
            "fg": "#111827",
            "activebackground": COLOR_ACCENT_DARK,
            "activeforeground": "#111827",
        }
        idle = {
            "bg": COLOR_PANEL_SOFT,
            "fg": COLOR_TEXT,
            "activebackground": COLOR_PANEL_HOVER,
            "activeforeground": COLOR_TEXT,
        }
        self.transparent_btn.configure(**(selected if variant == "transparent" else idle))
        self.black_btn.configure(**(selected if variant == "black" else idle))

    def _apply_saved_client_config(self) -> None:
        if not self.client_config or not hasattr(self, "code_var"):
            return
        self.code_var.set(self.client_config.get("code", ""))
        if hasattr(self, "telegram_username_var"):
            self.telegram_username_var.set(self.client_config.get("telegram_username", ""))
        self.path_var.set(self.client_config.get("install_path", ""))
        variant = self.client_config.get("variant", "transparent")
        if variant in {"transparent", "black"}:
            self.set_variant(variant)
        if self.client_config.get("code") and self.client_config.get("install_path"):
            self.client_config["start_with_windows"] = True
            save_client_config(self.client_config)
            self._autostart_enabled = set_windows_startup(True)
            self.user_result.set("Доступ уже сохранён. Можно устанавливать обновления без повторного ввода кода.")
        self._refresh_diagnostic_status(
            activation="загружена" if self.client_config.get("code") else "не загружена",
            autostart=(
                "включён автоматически"
                if self._autostart_enabled
                else "ошибка регистрации"
            ),
        )

    def _save_successful_activation(
        self,
        code: str,
        install_path: str,
        variant: str,
        telegram_username: str = "",
    ) -> None:
        versions = {}
        if INSTALLER_API_URL:
            try:
                versions = fetch_hint_versions()
            except Exception:
                versions = {}
        saved_versions = dict(self.client_config.get("versions", {}))
        if versions.get(variant):
            saved_versions[variant] = int(versions[variant].get("version") or 0)
        self.client_config = {
            "code": code,
            "telegram_username": telegram_username.strip().lstrip("@"),
            "install_path": install_path,
            "variant": variant,
            "versions": saved_versions,
            "start_with_windows": True,
        }
        save_client_config(self.client_config)
        self._autostart_enabled = set_windows_startup(True)
        self._refresh_diagnostic_status(
            autostart=(
                "включён автоматически"
                if self._autostart_enabled
                else "ошибка регистрации"
            )
        )

    def _refresh_diagnostic_status(self, **updates) -> None:
        self._diagnostics.update(updates)

    def _record_protection_action(self, message: str, *, error: bool = False) -> None:
        changed = message != self._last_protection_action
        self._last_protection_action = message
        if changed:
            if error:
                CLIENT_LOGGER.error(message)
            else:
                CLIENT_LOGGER.info(message)
        self._refresh_diagnostic_status()

    def _release_hint_file_lock(self) -> bool:
        handle = self._hint_lock_handle
        if handle is None:
            return True
        try:
            release_soft_file_lock(handle)
            self._hint_lock_handle = None
            self._refresh_diagnostic_status(file_lock="снята")
            CLIENT_LOGGER.info("Защита файла снята")
            return True
        except OSError as exc:
            self._refresh_diagnostic_status(
                file_lock=f"не удалось снять: {exc}"
            )
            CLIENT_LOGGER.error("Не удалось снять защиту файла: %s", exc)
            return False

    def _acquire_hint_file_lock(self, game_root: Path) -> bool:
        if not SOFT_FILE_LOCK:
            self._refresh_diagnostic_status(file_lock="отключена настройкой")
            return True
        if self._hint_lock_handle is not None:
            self._refresh_diagnostic_status(file_lock="включена")
            return True
        try:
            self._hint_lock_handle = acquire_soft_file_lock(
                resolve_game_hint_path(game_root)
            )
            self._file_lock_warning_shown = False
            self._refresh_diagnostic_status(file_lock="включена")
            CLIENT_LOGGER.info("Мягкая блокировка PNG установлена: %s", resolve_game_hint_path(game_root))
            return self._hint_lock_handle is not None
        except OSError as exc:
            self._hint_lock_handle = None
            self._refresh_diagnostic_status(
                file_lock=f"не удалось включить: {exc}"
            )
            CLIENT_LOGGER.warning("Не удалось установить мягкую блокировку PNG: %s", exc)
            if not self._file_lock_warning_shown:
                message = (
                    "Подсказка доступна игре, но дополнительную защиту файла включить не удалось."
                )
                if hasattr(self, "user_result"):
                    self.user_result.set(message)
                self._notify_from_tray(message)
                self._file_lock_warning_shown = True
            return False

    def _remove_exposed_hint(self, game_root: Path, reason: str | None = None) -> None:
        if not self._release_hint_file_lock():
            self._record_protection_action(
                "PNG не удалён: не удалось снять защиту файла",
                error=True,
            )
            return
        errors = remove_decrypted_hint(game_root)
        if errors:
            self._record_protection_action(
                f"Не удалось удалить PNG: {errors[0]}",
                error=True,
            )
            return
        if reason:
            self._record_protection_action(reason)
        else:
            self._refresh_diagnostic_status()

    def _deploy_exposed_hint(self, game_root: Path) -> None:
        if not self._release_hint_file_lock():
            raise OSError("не удалось снять защиту предыдущего PNG")
        deploy_protected_hint(game_root)
        lock_enabled = self._acquire_hint_file_lock(game_root)
        placed_at = time.strftime("%H:%M:%S")
        self._refresh_diagnostic_status(
            png_placed_at=placed_at,
        )
        lock_suffix = " Защита файла включена." if lock_enabled else " Защиту файла включить не удалось."
        self._record_protection_action(
            f"Подсказка установлена сразу после запуска игры в {placed_at}.{lock_suffix}"
        )

    def _schedule_access_check(self, delay_ms: int = ACCESS_CHECK_INTERVAL_MS) -> None:
        if self._closing_for_exit:
            return
        if self._access_monitor_after_id is not None:
            try:
                self.after_cancel(self._access_monitor_after_id)
            except tk.TclError:
                pass
        self._access_monitor_after_id = self.after(delay_ms, self._start_access_monitor)

    def _start_access_monitor(self) -> None:
        self._access_monitor_after_id = None
        if self._closing_for_exit or self.mode != "user":
            return
        code = str(self.client_config.get("code", "")).strip()
        install_path = str(self.client_config.get("install_path", "")).strip()
        if not code or not install_path or not INSTALLER_API_URL:
            if install_path:
                self._remove_exposed_hint(
                    Path(install_path),
                    "PNG удалён: активация, папка игры или адрес API не настроены",
                )
            self._access_allowed = False
            self._refresh_diagnostic_status(
                api="не настроен" if not INSTALLER_API_URL else "ожидание активации",
                activation="не загружена" if not code else "загружена не полностью",
                access="проверка невозможна",
                game_process="не обнаружен",
                launcher_only=False,
            )
            self._schedule_access_check()
            return

        game_root = Path(install_path)
        valid_path, path_reason, _hint_path = validate_game_root(game_root)
        if not valid_path:
            self._access_allowed = False
            self._remove_exposed_hint(
                game_root,
                f"PNG удалён: неверная папка игры ({path_reason.replace(chr(10), ' ')})",
            )
            self._refresh_diagnostic_status(access="папка игры неверна")
            self._schedule_access_check()
            return

        detected_process, _process_id, launcher_running = detect_game_process_details()
        self._refresh_diagnostic_status(
            game_process=detected_process or "не обнаружен",
            launcher_only=launcher_running and detected_process is None,
        )
        if detected_process is None:
            reason = (
                "Обнаружен только лаунчер, подсказка удалена"
                if launcher_running
                else "Подсказка удалена: игра не запущена"
            )
            self._remove_exposed_hint(game_root, reason)
            since_last_request = time.monotonic() - self._last_access_request_at
            if since_last_request < ACCESS_CHECK_INTERVAL_MS / 1000:
                self._schedule_access_check(GAME_PROCESS_CHECK_INTERVAL_MS)
                return

        if self._access_check_running:
            self._schedule_access_check(GAME_PROCESS_CHECK_INTERVAL_MS)
            return

        self._access_check_running = True
        self._last_access_request_at = time.monotonic()
        threading.Thread(
            target=self._fetch_access_monitor_result,
            args=(code, detected_process, launcher_running),
            daemon=True,
            name="MiltonAccessCheck",
        ).start()

    def _fetch_access_monitor_result(
        self,
        code: str,
        detected_process: str | None,
        launcher_running: bool,
    ) -> None:
        try:
            access = fetch_key_status(
                code,
                self.fingerprint,
                str(self.client_config.get("telegram_username", "")),
            )
            api_error = ""
        except Exception as exc:
            api_error = str(exc)
            CLIENT_LOGGER.warning("Проверка доступа API завершилась ошибкой: %s", exc)
            access = {"allowed": False, "reason": "server_unavailable"}
        self._access_result_queue.put(
            (detected_process, launcher_running, access, api_error)
        )

    def _poll_access_results(self) -> None:
        self._access_result_poll_after_id = None
        if self._closing_for_exit:
            return

        latest_result = None
        while True:
            try:
                latest_result = self._access_result_queue.get_nowait()
            except queue.Empty:
                break
        if latest_result is not None:
            self._access_check_running = False
            detected_process, launcher_running, access, api_error = latest_result
            self._refresh_diagnostic_status(
                api="недоступен" if api_error else "доступен",
                game_process=detected_process or "не обнаружен",
                launcher_only=launcher_running and detected_process is None,
            )
            next_delay_ms = self._apply_access_monitor_result(detected_process, access)
            self._schedule_access_check(next_delay_ms)

        self._access_result_poll_after_id = self.after(
            ACCESS_RESULT_POLL_MS,
            self._poll_access_results,
        )

    def _apply_access_monitor_result(
        self,
        detected_process: str | None,
        access: dict,
    ) -> int:
        install_path = str(self.client_config.get("install_path", "")).strip()
        if not install_path:
            self._access_allowed = False
            return ACCESS_CHECK_INTERVAL_MS
        game_root = Path(install_path)
        if not self._apply_user_access_status(access):
            return ACCESS_CHECK_INTERVAL_MS
        current_process, _current_pid, launcher_running = detect_game_process_details()
        self._refresh_diagnostic_status(
            game_process=current_process or "не обнаружен",
            launcher_only=launcher_running and current_process is None,
        )
        if current_process is None:
            reason = (
                "Обнаружен только лаунчер, подсказка удалена"
                if launcher_running
                else "Подсказка удалена: игра не запущена"
            )
            self._remove_exposed_hint(game_root, reason)
            return GAME_PROCESS_CHECK_INTERVAL_MS
        try:
            target = resolve_game_hint_path(game_root)
            if not PROTECTED_HINT_FILE.exists():
                self._record_protection_action(
                    "PNG не создан: защищённый файл отсутствует, запущена повторная загрузка"
                )
                self._schedule_update_check(100)
            elif not target.exists():
                self._deploy_exposed_hint(game_root)
            elif self._hint_lock_handle is None:
                self._acquire_hint_file_lock(game_root)
                self._refresh_diagnostic_status()
        except (OSError, RuntimeError, ValueError) as exc:
            self._remove_exposed_hint(game_root)
            self._access_allowed = False
            self._record_protection_action(
                f"Не удалось создать PNG: {exc}",
                error=True,
            )
            self._show_update_error(
                "Не удалось открыть защищённую приватную подсказку. Подробности доступны в диагностике."
            )
        return ACCESS_CHECK_INTERVAL_MS

    def _start_update_checker(self) -> None:
        self._update_after_id = None
        if self.mode != "user":
            return
        self._check_for_hint_updates()

    def _schedule_update_check(self, delay_ms: int) -> None:
        if self._closing_for_exit:
            return
        if self._update_after_id is not None:
            try:
                self.after_cancel(self._update_after_id)
            except tk.TclError:
                pass
        self._update_after_id = self.after(delay_ms, self._check_for_hint_updates)

    def _check_for_hint_updates(self) -> None:
        self._update_after_id = None
        if self._closing_for_exit:
            return
        if self._update_check_running:
            self._schedule_update_check(UPDATE_CHECK_INTERVAL_MS)
            return
        code = str(self.client_config.get("code", "")).strip()
        install_path = str(self.client_config.get("install_path", "")).strip()
        if not INSTALLER_API_URL or not code or not install_path:
            self._schedule_update_check(UPDATE_CHECK_INTERVAL_MS)
            return

        variant = str(self.client_config.get("variant", "transparent"))
        local_version = int(self.client_config.get("versions", {}).get(variant) or 0)
        protected_hint_exists = PROTECTED_HINT_FILE.exists()
        self._refresh_diagnostic_status(last_update="проверка выполняется")
        self._update_check_running = True
        threading.Thread(
            target=self._fetch_hint_update_result,
            args=(code, install_path, variant, local_version, protected_hint_exists),
            daemon=True,
            name="MiltonHintUpdate",
        ).start()

    def _fetch_hint_update_result(
        self,
        code: str,
        install_path: str,
        variant: str,
        local_version: int,
        protected_hint_exists: bool,
    ) -> None:
        try:
            access = fetch_key_status(
                code,
                self.fingerprint,
                str(self.client_config.get("telegram_username", "")),
            )
        except Exception as exc:
            CLIENT_LOGGER.warning("Проверка доступа перед обновлением не удалась: %s", exc)
            self._update_result_queue.put(
                {
                    "status": "access",
                    "access": {"allowed": False, "reason": "server_unavailable"},
                    "detail": str(exc),
                }
            )
            return
        if not access.get("allowed") or access.get("device_activated") is not True:
            self._update_result_queue.put({"status": "access", "access": access})
            return

        try:
            versions = fetch_hint_versions()
            server_version = int(versions.get(variant, {}).get("version") or 0)
        except Exception as exc:
            CLIENT_LOGGER.warning("Не удалось получить версии подсказок: %s", exc)
            self._update_result_queue.put(
                {
                    "status": "access",
                    "access": {"allowed": False, "reason": "server_unavailable"},
                    "detail": str(exc),
                }
            )
            return
        if protected_hint_exists and server_version <= local_version:
            self._update_result_queue.put({"status": "current", "access": access})
            return

        try:
            ok, reason, _installed_count = download_hint_update_remotely(
                code,
                install_path,
                self.fingerprint,
                variant,
                str(self.client_config.get("telegram_username", "")),
            )
        except Exception as exc:
            CLIENT_LOGGER.exception("Ошибка загрузки защищённой подсказки")
            ok, reason = False, f"connection_error: {network_error_message(exc)}"
        if ok:
            self._update_result_queue.put(
                {
                    "status": "updated",
                    "access": access,
                    "variant": variant,
                    "version": server_version,
                }
            )
            return
        if reason == "key_revoked":
            self._update_result_queue.put(
                {"status": "access", "access": {"allowed": False, "reason": "key_revoked"}}
            )
        elif reason.startswith("key_blocked"):
            self._update_result_queue.put(
                {
                    "status": "access",
                    "access": {
                        "allowed": False,
                        "reason": "key_blocked",
                        "block_reason": reason.partition("::")[2],
                    },
                }
            )
        elif reason.startswith("key_expired"):
            self._update_result_queue.put(
                {"status": "access", "access": {"allowed": False, "reason": "key_expired"}}
            )
        elif reason.startswith("connection_error") or reason.startswith("server_error"):
            self._update_result_queue.put(
                {"status": "access", "access": {"allowed": False, "reason": "server_unavailable"}}
            )
        else:
            self._update_result_queue.put({"status": "update_error"})

    def _poll_update_results(self) -> None:
        self._update_result_poll_after_id = None
        if self._closing_for_exit:
            return

        latest_result = None
        while True:
            try:
                latest_result = self._update_result_queue.get_nowait()
            except queue.Empty:
                break
        if latest_result is not None:
            self._update_check_running = False
            status = latest_result.get("status")
            if status == "access":
                self._apply_user_access_status(latest_result["access"])
                self._refresh_diagnostic_status(last_update="ошибка доступа или API")
            elif status == "current":
                self._apply_user_access_status(latest_result["access"])
                self._refresh_diagnostic_status(last_update="установлена актуальная версия")
            elif status == "updated":
                self._apply_user_access_status(latest_result["access"])
                self._finish_hint_update(
                    str(latest_result["variant"]),
                    int(latest_result["version"]),
                )
            elif status == "update_error":
                self._refresh_diagnostic_status(last_update="ошибка загрузки файла")
                self._show_update_error()
            self._schedule_update_check(UPDATE_CHECK_INTERVAL_MS)

        self._update_result_poll_after_id = self.after(
            ACCESS_RESULT_POLL_MS,
            self._poll_update_results,
        )

    def _apply_user_access_status(self, access: dict) -> bool:
        install_path = self.client_config.get("install_path", "")
        game_root = Path(install_path) if install_path else None
        if access.get("allowed") and access.get("device_activated") is True:
            self._access_allowed = True
            self._last_access_denial = ""
            self._refresh_diagnostic_status(
                api="доступен",
                activation="загружена",
                access="разрешён",
            )
            return True

        self._access_allowed = False
        fallback_reason = str(access.get("reason", "access_denied"))
        if access.get("allowed") and access.get("device_activated") is not True:
            fallback_reason = "device_not_activated"
            access = {**access, "reason": fallback_reason}
        reason = api_error_reason(access, fallback_reason)
        message = access_denied_message(reason)
        if game_root:
            if reason == "server_unavailable":
                protection_reason = "Подсказка удалена: нет соединения с API"
            elif reason.startswith("key_blocked"):
                protection_reason = "PNG удалён: ключ заблокирован"
            elif reason == "key_revoked":
                protection_reason = "PNG удалён: ключ отозван"
            elif reason.startswith("key_expired"):
                protection_reason = "PNG удалён: срок ключа истёк"
            elif reason == "device_not_activated":
                protection_reason = "PNG удалён: устройство не активировано"
            else:
                protection_reason = f"PNG удалён: доступ запрещён ({reason})"
            self._remove_exposed_hint(game_root, protection_reason)
        self._refresh_diagnostic_status(
            api="недоступен" if reason == "server_unavailable" else "доступен",
            access=message,
        )
        if hasattr(self, "user_result"):
            self.user_result.set(message)
        if reason != self._last_access_denial and self._tray_icon is not None:
            try:
                self._tray_icon.notify(message, APP_TITLE)
            except Exception:
                pass
        self._last_access_denial = reason
        return False

    def _notify_from_tray(self, message: str) -> bool:
        if self._tray_icon is None:
            return False
        try:
            self._tray_icon.notify(message, APP_TITLE)
            return True
        except Exception:
            return False

    def _show_update_error(self, message: str | None = None) -> None:
        message = message or "Не удалось обновить приватную подсказку. Проверьте подключение к интернету."
        if hasattr(self, "user_result"):
            self.user_result.set(message)
        if not self._notify_from_tray(message) and self.winfo_viewable():
            messagebox.showwarning(APP_TITLE, message)

    def _finish_hint_update(self, variant: str, server_version: int) -> None:
        install_path = self.client_config.get("install_path", "")
        ok_path, _path_reason, _hint_path = validate_game_root(Path(install_path))
        if not ok_path:
            self._show_update_error(
                "Не удалось установить обновление. Проверьте выбранную папку игры."
            )
            return

        versions = dict(self.client_config.get("versions", {}))
        versions[variant] = server_version
        self.client_config["versions"] = versions
        save_client_config(self.client_config)
        game_root = Path(install_path)
        self._remove_exposed_hint(game_root, "Старая версия PNG удалена перед обновлением")
        detected_process, _process_id, launcher_running = detect_game_process_details()
        self._refresh_diagnostic_status(
            game_process=detected_process or "не обнаружен",
            launcher_only=launcher_running and detected_process is None,
            last_update=f"обновлено до версии {server_version}",
        )
        if self._access_allowed and detected_process is not None:
            try:
                self._deploy_exposed_hint(game_root)
            except (OSError, RuntimeError, ValueError) as exc:
                self._remove_exposed_hint(game_root)
                self._record_protection_action(
                    f"Не удалось создать PNG после обновления: {exc}",
                    error=True,
                )
        message = "Приватная подсказка была обновлена."
        if hasattr(self, "user_result"):
            self.user_result.set(message)
        self._notify_from_tray(message)

    def _apply_window_style(self) -> None:
        apply_windows_window_style(self)

    def _handle_user_close(self) -> None:
        if self._closing_for_exit:
            self.exit_application()
            return
        self.hide_to_background()

    def _build_user_tab(self) -> None:
        frame = tk.Frame(self.user_tab, bg=COLOR_BG, padx=24, pady=18)
        frame.pack(fill=tk.BOTH, expand=True)
        frame.columnconfigure(0, weight=5, uniform="install")
        frame.columnconfigure(1, weight=4, uniform="install")
        frame.rowconfigure(0, weight=1)

        install_shell, install_card = self._glass_card(frame, padding=20)
        install_shell.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        install_card.columnconfigure(0, weight=1)
        install_card.rowconfigure(13, weight=1)

        ttk.Label(
            install_card,
            text="Установка подсказки",
            style="Panel.TLabel",
            font=("Segoe UI Semibold", 17),
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            install_card,
            text="Введите код из Telegram-бота, выберите папку Amazing Games и вариант фона.",
            style="PanelMuted.TLabel",
            wraplength=390,
        ).grid(row=1, column=0, sticky="w", pady=(4, 18))

        ttk.Label(install_card, text="1. Персональный код", style="Panel.TLabel").grid(row=2, column=0, sticky="w")
        self.code_var = tk.StringVar()
        tk.Entry(
            install_card,
            textvariable=self.code_var,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            insertbackground=COLOR_TEXT,
            relief=tk.FLAT,
            font=("Segoe UI", 11),
        ).grid(row=3, column=0, sticky="we", pady=(5, 14), ipady=12, ipadx=12)

        ttk.Label(install_card, text="3. Папка Amazing Games", style="Panel.TLabel").grid(row=6, column=0, sticky="w")
        ttk.Label(install_card, text="2. Telegram username", style="Panel.TLabel").grid(row=4, column=0, sticky="w")
        self.telegram_username_var = tk.StringVar()
        tk.Entry(
            install_card,
            textvariable=self.telegram_username_var,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            insertbackground=COLOR_TEXT,
            relief=tk.FLAT,
            font=("Segoe UI", 11),
        ).grid(row=5, column=0, sticky="we", pady=(5, 14), ipady=12, ipadx=12)

        path_row = ttk.Frame(install_card, style="Panel.TFrame")
        path_row.grid(row=7, column=0, sticky="we", pady=(5, 14))
        self.path_var = tk.StringVar(value="")
        tk.Entry(
            path_row,
            textvariable=self.path_var,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            insertbackground=COLOR_TEXT,
            relief=tk.FLAT,
            font=("Segoe UI", 10),
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=11, ipadx=12)
        tk.Button(
            path_row,
            text="Выбрать",
            command=self.pick_install_path,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            activebackground=COLOR_PANEL_HOVER,
            activeforeground=COLOR_TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=22,
            font=("Segoe UI Semibold", 10),
        ).pack(side=tk.LEFT, fill=tk.Y, padx=(10, 0))

        ttk.Label(install_card, text="4. Вариант фона", style="Panel.TLabel").grid(row=8, column=0, sticky="w")
        variant_row = ttk.Frame(install_card, style="Panel.TFrame")
        variant_row.grid(row=9, column=0, sticky="we", pady=(6, 16))
        variant_row.columnconfigure(0, weight=1)
        variant_row.columnconfigure(1, weight=1)
        self.variant_var = tk.StringVar(value="transparent")
        self.transparent_btn = tk.Button(
            variant_row,
            text="Прозрачный фон",
            command=lambda: self.set_variant("transparent"),
            relief=tk.FLAT,
            bd=0,
            pady=14,
            font=("Segoe UI Semibold", 10),
        )
        self.transparent_btn.grid(row=0, column=0, sticky="we", padx=(0, 8))
        self.black_btn = tk.Button(
            variant_row,
            text="Чёрный фон",
            command=lambda: self.set_variant("black"),
            relief=tk.FLAT,
            bd=0,
            pady=14,
            font=("Segoe UI Semibold", 10),
        )
        self.black_btn.grid(row=0, column=1, sticky="we", padx=(8, 0))
        self.transparent_btn._skip_auto_hover = True
        self.black_btn._skip_auto_hover = True
        self.set_variant("transparent")

        tk.Button(
            install_card,
            text="Установить подсказку",
            command=self.activate_code,
            bg=COLOR_ACCENT,
            fg="#111827",
            activebackground=COLOR_ACCENT_DARK,
            activeforeground="#111827",
            relief=tk.FLAT,
            bd=0,
            pady=15,
            font=("Segoe UI Semibold", 11),
        ).grid(row=10, column=0, sticky="we", pady=(0, 16))

        tk.Button(
            install_card,
            text="Проверить соединение",
            command=self.check_connection_now,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            activebackground=COLOR_PANEL_HOVER,
            activeforeground=COLOR_TEXT,
            relief=tk.FLAT,
            bd=0,
            pady=11,
            font=("Segoe UI Semibold", 10),
        ).grid(row=11, column=0, sticky="we", pady=(0, 16))

        ttk.Label(install_card, text="Статус", style="Panel.TLabel").grid(row=12, column=0, sticky="w", pady=(2, 6))
        self.user_result = tk.StringVar(value="Ожидаю выбор папки Amazing Games.")
        result_box = tk.Label(
            install_card,
            textvariable=self.user_result,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            anchor="w",
            justify=tk.LEFT,
            padx=14,
            pady=12,
            wraplength=390,
            height=3,
            font=("Segoe UI", 10),
        )
        result_box.grid(row=13, column=0, sticky="we")

        tk.Button(
            install_card,
            text="Полностью выйти из приложения",
            command=self.exit_application,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            activebackground=COLOR_PANEL_HOVER,
            activeforeground=COLOR_TEXT,
            relief=tk.FLAT,
            bd=0,
            pady=10,
            font=("Segoe UI Semibold", 9),
        ).grid(row=14, column=0, sticky="we", pady=(12, 0))

        info_shell, info_card = self._glass_card(frame, padding=20)
        info_shell.grid(row=0, column=1, sticky="nsew")
        info_card.columnconfigure(0, weight=1)

        ttk.Label(
            info_card,
            text="Инструкция",
            style="Panel.TLabel",
            font=("Segoe UI Semibold", 17),
        ).pack(anchor=tk.W)
        info_text = (
            "1. Нажмите «Выбрать».\n"
            "2. Укажите основную папку Amazing Games.\n"
            "3. Выберите фон подсказки.\n"
            "4. Нажмите «Установить подсказку».\n\n"
            "Код можно активировать только на одном устройстве. "
            "Если передать ключ другим людям, повторная активация будет заблокирована."
        )
        tk.Message(
            info_card,
            text=info_text,
            bg=COLOR_PANEL,
            fg=COLOR_MUTED,
            width=310,
            font=("Segoe UI", 10),
            justify=tk.LEFT,
        ).pack(anchor=tk.W, fill=tk.X, pady=(8, 18))

        folder_example = tk.Label(
            info_card,
            text="Выбирайте только:\nAmazing Games",
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_TEXT,
            anchor="w",
            justify=tk.LEFT,
            padx=14,
            pady=12,
            wraplength=300,
            font=("Segoe UI Semibold", 10),
        )
        folder_example.pack(fill=tk.X, pady=(0, 18))

        mode = "Серверный режим" if INSTALLER_API_URL else "Локальный тестовый режим"
        mode_color = COLOR_OK if INSTALLER_API_URL else COLOR_ACCENT
        tk.Label(
            info_card,
            text=mode,
            bg=mode_color,
            fg="#111827",
            padx=12,
            pady=8,
            font=("Segoe UI Semibold", 10),
        ).pack(anchor=tk.W)

    def _build_admin_tab(self) -> None:
        frame = tk.Frame(self.admin_tab, bg=COLOR_BG, padx=24, pady=18)
        frame.pack(fill=tk.BOTH, expand=True)

        top_shell, top_card = self._glass_card(frame, padding=18)
        top_shell.pack(fill=tk.X, pady=(0, 14))

        title_row = ttk.Frame(top_card, style="Panel.TFrame")
        title_row.pack(fill=tk.X)
        ttk.Label(
            title_row,
            text="Админ-панель доступа",
            style="Panel.TLabel",
            font=("Segoe UI Semibold", 15),
        ).pack(side=tk.LEFT)
        ttk.Button(title_row, text="Обновить", style="Accent.TButton", command=self.refresh_admin_data).pack(side=tk.RIGHT)
        self.admin_summary = tk.StringVar(value="Ключи: 0   Активированы: 0   Устройства: 0")
        tk.Label(
            title_row,
            textvariable=self.admin_summary,
            bg=COLOR_PANEL,
            fg=COLOR_ACCENT,
            font=("Segoe UI Semibold", 10),
        ).pack(side=tk.RIGHT, padx=(0, 16))

        hint = (
            "Выберите ключ или устройство. Двойной щелчок открывает Telegram-профиль; "
            "для пользователей без имени используется ссылка по идентификатору Telegram."
        )
        ttk.Label(top_card, text=hint, style="PanelMuted.TLabel", wraplength=850).pack(anchor=tk.W, pady=(6, 12))

        self.admin_token_var = tk.StringVar()
        if INSTALLER_API_URL:
            token_row = ttk.Frame(top_card, style="Panel.TFrame")
            token_row.pack(fill=tk.X)
            ttk.Label(token_row, text="Админ-токен:", style="Panel.TLabel").pack(side=tk.LEFT)
            tk.Entry(
                token_row,
                textvariable=self.admin_token_var,
                width=38,
                show="*",
                bg=COLOR_PANEL_SOFT,
                fg=COLOR_TEXT,
                insertbackground=COLOR_TEXT,
                relief=tk.FLAT,
                font=("Segoe UI", 10),
            ).pack(side=tk.LEFT, padx=(8, 0), ipady=8, ipadx=10)

        actions_row = ttk.Frame(top_card, style="Panel.TFrame")
        actions_row.pack(fill=tk.X, pady=(14, 0))
        ttk.Label(
            actions_row,
            text="Действия с выбранной строкой:",
            style="Panel.TLabel",
        ).pack(side=tk.LEFT, padx=(0, 8))
        for text, command, hover_color in (
            ("Telegram", self.open_selected_telegram_profile, COLOR_SECONDARY),
            ("Скопировать", self.copy_selected_device, COLOR_PANEL_HOVER),
            ("Причина блокировки", self.show_selected_block_reason, COLOR_ACCENT_DARK),
            ("Заблокировать", self.block_selected_key, COLOR_DANGER),
            ("Разблокировать", self.unblock_selected_key, COLOR_SECONDARY),
        ):
            tk.Button(
                actions_row,
                text=text,
                command=command,
                bg=COLOR_PANEL_SOFT,
                fg=COLOR_TEXT,
                activebackground=hover_color,
                activeforeground=COLOR_TEXT,
                relief=tk.FLAT,
                bd=0,
                padx=11,
                pady=8,
                font=("Segoe UI Semibold", 9),
            ).pack(side=tk.LEFT, padx=(0, 8))

        upload_row = ttk.Frame(top_card, style="Panel.TFrame")
        upload_row.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(upload_row, text="Обновить подсказку:", style="Panel.TLabel").pack(side=tk.LEFT)
        for text, variant in (
            ("Прозрачный PNG", "transparent"),
            ("Чёрный PNG", "black"),
        ):
            tk.Button(
                upload_row,
                text=text,
                command=lambda selected_variant=variant: self.upload_hint_variant(selected_variant),
                bg=COLOR_ACCENT if variant == "transparent" else COLOR_PANEL_SOFT,
                fg="#111827" if variant == "transparent" else COLOR_TEXT,
                activebackground=COLOR_ACCENT_DARK if variant == "transparent" else COLOR_PANEL_HOVER,
                activeforeground="#111827" if variant == "transparent" else COLOR_TEXT,
                relief=tk.FLAT,
                bd=0,
                padx=14,
                pady=8,
                font=("Segoe UI Semibold", 9),
            ).pack(side=tk.LEFT, padx=(8, 0))

        self.admin_status = tk.StringVar(value="")
        self.admin_status_label = tk.Label(
            frame,
            textvariable=self.admin_status,
            bg=COLOR_PANEL_SOFT,
            fg=COLOR_MUTED,
            anchor="w",
            padx=12,
            pady=10,
            highlightthickness=1,
            highlightbackground=COLOR_BORDER,
            font=("Segoe UI", 9),
        )
        self.admin_status_label.pack(fill=tk.X, pady=(0, 12))

        paned = ttk.PanedWindow(frame, orient=tk.VERTICAL)
        paned.pack(fill=tk.BOTH, expand=True)

        codes_frame = ttk.LabelFrame(paned, text="Ключи доступа")
        devices_frame = ttk.LabelFrame(paned, text="Активированные устройства")
        paned.add(codes_frame, weight=2)
        paned.add(devices_frame, weight=1)
        self.after(
            150,
            lambda: paned.sashpos(0, max(160, int(paned.winfo_height() * 0.62))),
        )

        self.codes_tree = ttk.Treeview(
            codes_frame,
            columns=("code", "user", "status", "devices", "reason"),
            show="headings",
            height=7,
        )
        for column, title, width in (
            ("code", "Ключ доступа", 220),
            ("user", "Telegram", 210),
            ("status", "Состояние", 120),
            ("devices", "Устройства", 90),
            ("reason", "Причина блокировки", 260),
        ):
            self.codes_tree.heading(column, text=title)
            self.codes_tree.column(column, width=width, minwidth=70, anchor=tk.W)
        self.codes_tree.tag_configure("active", foreground=COLOR_OK)
        self.codes_tree.tag_configure("used", foreground=COLOR_SECONDARY)
        self.codes_tree.tag_configure("blocked", foreground=COLOR_DANGER)
        self.codes_tree.tag_configure("expired", foreground=COLOR_ACCENT)
        codes_scrollbar = ttk.Scrollbar(
            codes_frame,
            orient=tk.VERTICAL,
            command=self.codes_tree.yview,
        )
        self.codes_tree.configure(yscrollcommand=codes_scrollbar.set)
        codes_scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 6), pady=6)
        self.codes_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.codes_tree.bind("<Double-1>", lambda _event: self.open_selected_telegram_profile())

        self.devices_tree = ttk.Treeview(
            devices_frame,
            columns=("code", "user", "device", "pc", "os_user", "path", "last", "count"),
            show="headings",
            height=4,
        )
        for column, title, width in (
            ("code", "Код установки", 200),
            ("user", "Пользователь", 150),
            ("device", "Отпечаток", 110),
            ("pc", "ПК", 120),
            ("os_user", "Windows", 120),
            ("path", "Папка", 220),
            ("last", "Последний запуск", 140),
            ("count", "Раз", 60),
        ):
            self.devices_tree.heading(column, text=title)
            self.devices_tree.column(column, width=width, anchor=tk.W)
        devices_scrollbar = ttk.Scrollbar(
            devices_frame,
            orient=tk.VERTICAL,
            command=self.devices_tree.yview,
        )
        self.devices_tree.configure(yscrollcommand=devices_scrollbar.set)
        devices_scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 6), pady=6)
        self.devices_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.devices_tree.bind("<Double-1>", lambda _event: self.open_selected_telegram_profile())

        self.refresh_admin_data()

    def pick_install_path(self) -> None:
        selected = filedialog.askdirectory(initialdir=self.path_var.get() or str(Path.home()))
        if selected:
            self.path_var.set(selected)
            ok, reason, hint_path = validate_game_root(Path(selected))
            if ok:
                self.user_result.set("Папка Amazing Games найдена. Можно устанавливать подсказку.")
            else:
                self.user_result.set(reason)

    def check_connection_now(self) -> None:
        if not INSTALLER_API_URL:
            self.user_result.set("API не настроен. Приложение работает в локальном тестовом режиме.")
            return
        self.user_result.set("Проверяю соединение с сервером...")
        threading.Thread(
            target=self._run_connection_check,
            daemon=True,
            name="MiltonConnectionCheck",
        ).start()

    def _run_connection_check(self) -> None:
        try:
            health = fetch_api_health()
            installer = health.get("installer", {})
            zip_installer = health.get("installer_zip", {})
            lines = [
                "Соединение с API работает.",
                f"API: {INSTALLER_API_URL}",
                f"EXE на сервере: {'есть' if installer.get('exists') else 'нет'}",
                f"Размер EXE: {int(installer.get('size') or 0)} байт",
                f"ZIP fallback: {'есть' if zip_installer.get('exists') else 'будет создан при первом скачивании'}",
            ]
            code = ""
            username = ""
            if hasattr(self, "code_var"):
                code = self.code_var.get().strip()
            if not code:
                code = str(self.client_config.get("code", "")).strip()
            if hasattr(self, "telegram_username_var"):
                username = self.telegram_username_var.get().strip()
            if not username:
                username = str(self.client_config.get("telegram_username", "")).strip()
            if code:
                try:
                    access = fetch_key_status(code, self.fingerprint, username)
                    lines.append(
                        "Статус ключа: "
                        + ("доступ разрешён" if access.get("allowed") else access_denied_message(str(access.get("reason", ""))))
                    )
                except Exception as exc:
                    lines.append(f"Статус ключа проверить не удалось: {network_error_message(exc)}")
            result = "\n".join(lines)
        except Exception as exc:
            CLIENT_LOGGER.warning("Проверка соединения не удалась: %s", exc)
            result = network_error_message(exc)
        self.after(0, lambda: self.user_result.set(result))

    def activate_code(self) -> None:
        code = self.code_var.get().strip()
        telegram_username = self.telegram_username_var.get().strip().lstrip("@")
        install_path = self.path_var.get().strip()
        variant = self.variant_var.get().strip() or "transparent"
        if not code:
            messagebox.showerror(APP_TITLE, "Введите персональный код установки.")
            return
        if not install_path:
            messagebox.showerror(APP_TITLE, "Выберите папку Amazing Games.")
            return

        try:
            target_dir = Path(install_path)
            ok_path, path_reason, hint_path = validate_game_root(target_dir)
            if not ok_path:
                self.user_result.set(path_reason)
                messagebox.showwarning(APP_TITLE, "Папка выбрана неправильно.")
                return
            if INSTALLER_API_URL:
                ok, reason, installed_count = activate_code_remotely(
                    code,
                    install_path,
                    self.fingerprint,
                    variant,
                    telegram_username,
                )
            else:
                ok, reason = db.register_private_install_device(
                    code=code,
                    device_fingerprint=self.fingerprint,
                    computer_name=socket.gethostname(),
                    os_user=getpass.getuser(),
                    platform=platform.platform(),
                    install_path=install_path,
                    telegram_username=telegram_username,
                )
                installed_count = install_private_hint_files(target_dir, variant) if ok else 0
        except sqlite3.Error as exc:
            CLIENT_LOGGER.exception("Ошибка локальной базы при активации")
            messagebox.showerror(APP_TITLE, "Не удалось проверить локальные данные приложения.")
            return
        except OSError as exc:
            CLIENT_LOGGER.exception("Ошибка файловой системы при активации")
            self._record_protection_action(
                f"Не удалось сохранить защищённую подсказку: {exc}",
                error=True,
            )
            messagebox.showerror(
                APP_TITLE,
                "Не удалось сохранить защищённую подсказку. Подробности доступны в диагностике.",
            )
            return
        except (RuntimeError, ValueError, zipfile.BadZipFile) as exc:
            CLIENT_LOGGER.exception("Получен некорректный файл подсказки")
            self._record_protection_action(
                f"Не удалось проверить или зашифровать подсказку: {exc}",
                error=True,
            )
            messagebox.showerror(
                APP_TITLE,
                "Сервер вернул некорректный файл подсказки. Подробности доступны в диагностике.",
            )
            return

        if ok:
            self._save_successful_activation(code, install_path, variant, telegram_username)
            self._access_allowed = True
            detected_process, _process_id, launcher_running = detect_game_process_details()
            self._refresh_diagnostic_status(
                api="доступен" if INSTALLER_API_URL else "локальный режим",
                activation="загружена",
                access="разрешён",
                game_process=detected_process or "не обнаружен",
                launcher_only=launcher_running and detected_process is None,
                last_update="подсказка получена при активации",
            )
            self._remove_exposed_hint(Path(install_path))
            if detected_process is not None:
                try:
                    self._deploy_exposed_hint(Path(install_path))
                except (OSError, RuntimeError, ValueError) as exc:
                    self._remove_exposed_hint(Path(install_path))
                    self._record_protection_action(
                        f"Не удалось создать PNG после активации: {exc}",
                        error=True,
                    )
            elif launcher_running:
                self._record_protection_action(
                    "Обнаружен только лаунчер, подсказка удалена"
                )
            else:
                self._record_protection_action(
                    "Подсказка удалена: игра не запущена"
                )
            self.user_result.set(
                "Доступ успешно активирован.\n\n"
                f"Вариант: {'чёрный фон' if variant == 'black' else 'прозрачный фон'}\n"
                "Защищённая подсказка сохранена. В папке игры она появится только при запуске "
                "amazing.exe или gta_sa.exe сразу после проверки доступа.\n"
                "Автозапуск с Windows включён автоматически. Код сохранён, дальше приложение "
                "сможет проверять обновления без повторной активации."
            )
            messagebox.showinfo(APP_TITLE, "Доступ успешно активирован.")
            self.refresh_admin_data()
            return

        if (
            reason == "key_revoked"
            or reason.startswith("key_blocked")
            or reason.startswith("key_expired")
        ):
            denial_message = access_denied_message(reason)
            self.user_result.set(denial_message)
            messagebox.showwarning(APP_TITLE, denial_message)
        elif reason == "already_used_on_other_device":
            self.user_result.set(
                "Этот код уже был использован на другом устройстве.\n\n"
                "Если это ваш доступ и вы потеряли файлы, напишите администратору для проверки."
            )
            messagebox.showwarning(APP_TITLE, "Код уже привязан к другому устройству.")
        elif reason == "code_not_found":
            self.user_result.set("Код не найден. Проверьте, что он введён полностью и без лишних пробелов.")
            messagebox.showwarning(APP_TITLE, "Код не найден.")
        elif reason.startswith("connection_error"):
            connection_message = reason.partition(":")[2].strip() or access_denied_message("server_unavailable")
            self.user_result.set(connection_message)
            messagebox.showwarning(APP_TITLE, connection_message)
        else:
            self.user_result.set(
                "Не удалось активировать код. Проверьте данные и повторите попытку позже."
            )

    def _selected_admin_tree(self) -> ttk.Treeview | None:
        if hasattr(self, "codes_tree") and self.codes_tree.selection():
            return self.codes_tree
        if hasattr(self, "devices_tree") and self.devices_tree.selection():
            return self.devices_tree
        return None

    def _selected_admin_values(self) -> tuple[str, ...]:
        tree = self._selected_admin_tree()
        if tree is None:
            return ()
        selected = tree.selection()
        if not selected:
            return ()
        values = tree.item(selected[0], "values")
        return tuple(str(value) for value in values)

    def _selected_telegram_link(self) -> str:
        values = self._selected_admin_values()
        if len(values) < 2:
            return ""
        user_value = values[1].strip()
        if user_value.startswith("@"):
            return f"https://t.me/{user_value[1:]}"
        if user_value.startswith("tg://user?id="):
            return user_value
        if user_value.isdigit():
            return f"tg://user?id={user_value}"
        return ""

    def open_selected_telegram_profile(self) -> None:
        link = self._selected_telegram_link()
        if not link:
            messagebox.showinfo(APP_TITLE, "У выбранной записи нет данных Telegram.")
            return
        try:
            if link.startswith("tg://") and os.name == "nt":
                os.startfile(link)
            else:
                webbrowser.open(link)
        except OSError:
            messagebox.showwarning(
                APP_TITLE,
                "Не удалось открыть профиль. Проверьте, установлен ли Telegram.",
            )

    def copy_selected_code(self) -> None:
        values = self._selected_admin_values()
        if not values:
            messagebox.showinfo(APP_TITLE, "Выберите строку с кодом или устройством.")
            return
        self.clipboard_clear()
        self.clipboard_append(values[0])
        self.admin_status.set("Код скопирован в буфер обмена.")

    def copy_selected_device(self) -> None:
        values = self._selected_admin_values()
        if not values:
            messagebox.showinfo(APP_TITLE, "Выберите строку устройства.")
            return
        tree = self._selected_admin_tree()
        if tree is self.codes_tree:
            text = (
                f"Код: {values[0]}\n"
                f"Пользователь: {values[1]}\n"
                f"Статус: {values[2]}\n"
                f"Устройств: {values[3]}\n"
                f"Причина блокировки: {values[4] or 'не указана'}"
            )
        else:
            text = (
                f"Код: {values[0]}\n"
                f"Пользователь: {values[1]}\n"
                f"Отпечаток: {values[2]}\n"
                f"ПК: {values[3]}\n"
                f"Windows: {values[4]}\n"
                f"Папка: {values[5]}\n"
                f"Последний запуск: {values[6]}\n"
                f"Запусков: {values[7]}"
            )
        self.clipboard_clear()
        self.clipboard_append(text)
        self.admin_status.set("Информация скопирована в буфер обмена.")

    def show_selected_block_reason(self) -> None:
        code = self._selected_key_code()
        if not code:
            messagebox.showinfo(APP_TITLE, "Выберите ключ или связанное устройство.")
            return
        row = getattr(self, "_admin_codes_by_code", {}).get(code, {})
        reason = str(row.get("block_reason") or "").strip()
        status = admin_status_label(str(row.get("status") or ""))
        if reason:
            message = f"Ключ: {code}\nСтатус: {status}\n\nПричина: {reason}"
        else:
            message = f"Ключ: {code}\nСтатус: {status}\n\nПричина блокировки не указана."
        messagebox.showinfo("Информация о ключе", message)

    def _selected_key_code(self) -> str:
        values = self._selected_admin_values()
        return values[0].strip() if values else ""

    def block_selected_key(self) -> None:
        code = self._selected_key_code()
        if not code:
            messagebox.showinfo(APP_TITLE, "Выберите ключ или связанное устройство.")
            return
        token = self.admin_token_var.get().strip()
        if INSTALLER_API_URL and not token:
            messagebox.showwarning(APP_TITLE, "Введите админ-токен.")
            return
        reason = simpledialog.askstring(
            "Блокировка ключа",
            "Укажите причину блокировки. Поле можно оставить пустым:",
            parent=self,
        )
        if reason is None:
            return
        try:
            if INSTALLER_API_URL:
                update_admin_key_status("/admin/block-key", code, token, reason)
            else:
                db.block_private_install_code(code, reason)
            self.admin_status.set(f"Ключ {code} заблокирован.")
            self.refresh_admin_data()
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"Не удалось заблокировать ключ: {exc}")

    def unblock_selected_key(self) -> None:
        code = self._selected_key_code()
        if not code:
            messagebox.showinfo(APP_TITLE, "Выберите ключ или связанное устройство.")
            return
        token = self.admin_token_var.get().strip()
        if INSTALLER_API_URL and not token:
            messagebox.showwarning(APP_TITLE, "Введите админ-токен.")
            return
        if not messagebox.askyesno(APP_TITLE, f"Разблокировать ключ {code}?"):
            return
        try:
            if INSTALLER_API_URL:
                update_admin_key_status("/admin/unblock-key", code, token)
            else:
                db.unblock_private_install_code(code)
            self.admin_status.set(f"Ключ {code} разблокирован.")
            self.refresh_admin_data()
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"Не удалось разблокировать ключ: {exc}")

    def upload_hint_variant(self, variant: str) -> None:
        token = self.admin_token_var.get().strip() if hasattr(self, "admin_token_var") else ""
        if INSTALLER_API_URL and not token:
            messagebox.showwarning(APP_TITLE, "Введите админ-токен перед загрузкой подсказки.")
            return

        selected = filedialog.askopenfilename(
            title="Выберите PNG-подсказку",
            filetypes=(("Изображение PNG", "*.png"), ("Все файлы", "*.*")),
        )
        if not selected:
            return

        file_path = Path(selected)
        if file_path.suffix.lower() != ".png":
            messagebox.showwarning(APP_TITLE, "Можно загрузить только PNG-файл.")
            return

        variant_label = "чёрный фон" if variant == "black" else "прозрачный фон"
        if not messagebox.askyesno(
            APP_TITLE,
            f"Загрузить файл как вариант «{variant_label}»?\n\n{file_path.name}",
        ):
            return

        try:
            if INSTALLER_API_URL:
                result = upload_admin_hint_file(file_path, variant, token)
                self.admin_status.set(
                    f"Подсказка обновлена: {result.get('filename')} ({result.get('size')} байт)."
                )
            else:
                PRIVATE_HINTS_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
                destination = PRIVATE_HINTS_SOURCE_DIR / (
                    "f1_help_overlay чёрный фон.png" if variant == "black" else "f1_help_overlay.png"
                )
                shutil.copy2(file_path, destination)
                self.admin_status.set(f"Локальная подсказка обновлена: {destination.name}.")
            messagebox.showinfo(APP_TITLE, "Подсказка успешно обновлена.")
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                reason = payload.get("reason", f"HTTP {exc.code}")
            except Exception:
                reason = f"HTTP {exc.code}"
            self.admin_status.set(f"Не удалось обновить подсказку: {reason}")
            messagebox.showerror(APP_TITLE, f"Не удалось обновить подсказку: {reason}")
        except Exception as exc:
            self.admin_status.set(f"Не удалось обновить подсказку: {exc}")
            messagebox.showerror(APP_TITLE, f"Не удалось обновить подсказку: {exc}")

    def refresh_admin_data(self) -> None:
        for item in self.codes_tree.get_children():
            self.codes_tree.delete(item)
        for item in self.devices_tree.get_children():
            self.devices_tree.delete(item)

        try:
            if INSTALLER_API_URL:
                token = self.admin_token_var.get().strip()
                if not token:
                    self.admin_status.set("Введите админ-токен и нажмите «Обновить», чтобы посмотреть серверную базу.")
                    return
                codes = fetch_admin_items("/admin/codes", token)
                devices = fetch_admin_items("/admin/devices", token)
                self.admin_status.set(f"Данные загружены с сервера. Кодов: {len(codes)}. Устройств: {len(devices)}.")
            else:
                codes = db.list_private_install_codes()
                devices = db.list_private_install_devices()
                self.admin_status.set(f"Локальный режим. Кодов: {len(codes)}. Устройств: {len(devices)}.")
        except urllib.error.HTTPError as exc:
            self.admin_status.set(f"Не удалось загрузить данные: сервер вернул ошибку {exc.code}.")
            return
        except Exception as exc:
            self.admin_status.set(f"Не удалось загрузить данные: {exc}")
            return

        activated_count = sum(1 for row in codes if int(row.get("device_count") or 0) > 0)
        self.admin_summary.set(
            f"Ключи: {len(codes)}   Активированы: {activated_count}   Устройства: {len(devices)}"
        )

        self._admin_codes_by_code = {}
        for row in codes:
            user_label = format_telegram_user(row.get("username"), row.get("user_id"))
            status = row.get("status", "")
            if status == "active" and int(row.get("device_count") or 0) > 0:
                status = "used"
            code = str(row.get("code", ""))
            cached_row = dict(row)
            cached_row["status"] = status
            self._admin_codes_by_code[code] = cached_row
            self.codes_tree.insert(
                "",
                tk.END,
                values=(
                    code,
                    user_label,
                    admin_status_label(status),
                    row.get("device_count", 0),
                    row.get("block_reason") or "—",
                ),
                tags=(status,),
            )

        for row in devices:
            user_label = format_telegram_user(row.get("username"), row.get("user_id"))
            self.devices_tree.insert(
                "",
                tk.END,
                values=(
                    row.get("code", ""),
                    user_label,
                    short_fingerprint(row.get("device_fingerprint", "")),
                    row.get("computer_name", ""),
                    row.get("os_user", ""),
                    row.get("install_path", ""),
                    row.get("last_used_at", ""),
                    row.get("use_count", ""),
                ),
            )


def main() -> None:
    db.init_db()
    InstallerApp().mainloop()


if __name__ == "__main__":
    main()
