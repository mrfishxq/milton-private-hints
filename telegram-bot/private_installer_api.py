"""
Tiny HTTP API for the private hints installer.

Run this on the Oracle server near bot_users.db and private_hints_files.
The desktop installer sends a personal code and device info here, then receives
the private PNG files as a zip archive when the code is valid.
"""

from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import logging
import os
from pathlib import Path
from datetime import datetime, timezone
import zipfile

import database as db


BASE_DIR = Path(__file__).resolve().parent
PRIVATE_HINTS_SOURCE_DIR = BASE_DIR / "private_hints_files"
PRIVATE_HINTS_MANIFEST = PRIVATE_HINTS_SOURCE_DIR / "manifest.json"
HOST = os.getenv("INSTALLER_API_HOST", "0.0.0.0")
PORT = int(os.getenv("INSTALLER_API_PORT", "8088"))
ADMIN_TOKEN = os.getenv("INSTALLER_ADMIN_TOKEN", os.getenv("ADMIN_API_TOKEN", "")).strip()
MAX_UPLOAD_SIZE = 15 * 1024 * 1024
APP_DOWNLOAD_FILE = Path(
    os.getenv(
        "APP_DOWNLOAD_FILE",
        str(BASE_DIR / "downloads" / "MiltonPrivateInstaller.exe"),
    )
).expanduser()
APP_DOWNLOAD_ZIP_FILE = Path(
    os.getenv(
        "APP_DOWNLOAD_ZIP_FILE",
        str(APP_DOWNLOAD_FILE.with_suffix(".zip")),
    )
).expanduser()
APP_DOWNLOAD_EXE_NAME = "MiltonPrivateInstaller.exe"
APP_DOWNLOAD_ZIP_NAME = "MiltonPrivateInstaller.zip"

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] installer-api: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("installer-api")


def hint_path_for_variant(variant: str) -> Path:
    filename = "f1_help_overlay чёрный фон.png" if variant == "black" else "f1_help_overlay.png"
    return PRIVATE_HINTS_SOURCE_DIR / filename


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_hints_manifest() -> dict:
    default = {
        "transparent": {"version": 0, "updated_at": ""},
        "black": {"version": 0, "updated_at": ""},
    }
    if not PRIVATE_HINTS_MANIFEST.exists():
        return default
    try:
        loaded = json.loads(PRIVATE_HINTS_MANIFEST.read_text(encoding="utf-8"))
    except Exception:
        return default
    for variant in default:
        default[variant].update(loaded.get(variant, {}))
    return default


def save_hints_manifest(manifest: dict) -> None:
    PRIVATE_HINTS_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    PRIVATE_HINTS_MANIFEST.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def bump_hint_version(variant: str) -> dict:
    manifest = load_hints_manifest()
    current = int(manifest.get(variant, {}).get("version") or 0)
    manifest[variant] = {
        "version": current + 1,
        "updated_at": _now_iso(),
    }
    save_hints_manifest(manifest)
    return manifest[variant]


def find_private_hint_file(variant: str) -> Path | None:
    if not PRIVATE_HINTS_SOURCE_DIR.exists():
        return None

    png_files = sorted(PRIVATE_HINTS_SOURCE_DIR.rglob("*.png"))
    if not png_files:
        return None

    normalized_variant = variant.strip().lower()
    if normalized_variant == "black":
        for source in png_files:
            name = source.name.lower()
            if "черн" in name or "чёрн" in name or "black" in name:
                return source
        return None

    for source in png_files:
        name = source.name.lower()
        if source.name == "f1_help_overlay.png":
            return source
        if "прозрач" in name or "transparent" in name:
            return source
    for source in png_files:
        name = source.name.lower()
        if "черн" not in name and "чёрн" not in name and "black" not in name:
            return source
    return None


def build_private_hints_zip(variant: str) -> bytes:
    source = find_private_hint_file(variant)
    if source is None:
        raise FileNotFoundError("private_hint_file_not_found")

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(source, "f1_help_overlay.png")
    return buffer.getvalue()


class InstallerApiHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _client_ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "").split(",", 1)[0].strip()
        if forwarded:
            return forwarded
        return self.client_address[0] if self.client_address else "unknown"

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _is_admin_allowed(self) -> bool:
        token = self.headers.get("X-Admin-Token", "").strip()
        return bool(ADMIN_TOKEN and hmac.compare_digest(token, ADMIN_TOKEN))

    def _send_app_download_v2(self, *, as_zip: bool = False) -> None:
        source_file = APP_DOWNLOAD_ZIP_FILE if as_zip else APP_DOWNLOAD_FILE
        download_name = APP_DOWNLOAD_ZIP_NAME if as_zip else APP_DOWNLOAD_EXE_NAME
        content_type = "application/zip" if as_zip else "application/octet-stream"
        client_ip = self._client_ip()
        logger.info(
            "download attempt ip=%s type=%s path=%s",
            client_ip,
            "zip" if as_zip else "exe",
            source_file,
        )

        if as_zip and not source_file.is_file() and APP_DOWNLOAD_FILE.is_file():
            try:
                source_file.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(source_file, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    archive.write(APP_DOWNLOAD_FILE, APP_DOWNLOAD_EXE_NAME)
                logger.info("created zip fallback path=%s", source_file)
            except OSError as exc:
                logger.exception("zip fallback create failed ip=%s error=%s", client_ip, exc)
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "reason": "installer_zip_create_error",
                        "message": "Не удалось подготовить ZIP-архив приложения.",
                    },
                )
                return

        if not source_file.is_file():
            logger.warning("download missing ip=%s type=%s path=%s", client_ip, "zip" if as_zip else "exe", source_file)
            self._send_json(
                404,
                {
                    "ok": False,
                    "reason": "installer_file_not_found",
                    "message": "Файл приложения временно недоступен. Обратитесь к администратору.",
                    "path": str(source_file),
                },
            )
            return

        try:
            installer_file = source_file.open("rb")
            file_size = os.fstat(installer_file.fileno()).st_size
        except OSError as exc:
            logger.exception("download read error ip=%s path=%s error=%s", client_ip, source_file, exc)
            self._send_json(
                500,
                {
                    "ok": False,
                    "reason": "installer_file_read_error",
                    "message": "Не удалось прочитать файл приложения. Обратитесь к администратору.",
                },
            )
            return

        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.send_header("Content-Length", str(file_size))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            while chunk := installer_file.read(1024 * 1024):
                self.wfile.write(chunk)
            logger.info("download success ip=%s type=%s size=%s", client_ip, "zip" if as_zip else "exe", file_size)
        except (BrokenPipeError, ConnectionResetError) as exc:
            logger.warning("download interrupted ip=%s type=%s error=%s", client_ip, "zip" if as_zip else "exe", exc)
        except OSError as exc:
            logger.warning("download os error ip=%s type=%s error=%s", client_ip, "zip" if as_zip else "exe", exc)
        finally:
            installer_file.close()

    def _health_payload(self) -> dict:
        installer_exists = APP_DOWNLOAD_FILE.is_file()
        zip_exists = APP_DOWNLOAD_ZIP_FILE.is_file()
        return {
            "ok": True,
            "api": "alive",
            "time": _now_iso(),
            "installer": {
                "path": str(APP_DOWNLOAD_FILE),
                "exists": installer_exists,
                "size": APP_DOWNLOAD_FILE.stat().st_size if installer_exists else 0,
            },
            "installer_zip": {
                "path": str(APP_DOWNLOAD_ZIP_FILE),
                "exists": zip_exists,
                "size": APP_DOWNLOAD_ZIP_FILE.stat().st_size if zip_exists else 0,
            },
        }

    def _send_app_download(self) -> None:
        if not APP_DOWNLOAD_FILE.is_file():
            self._send_json(
                404,
                {
                    "ok": False,
                    "reason": "installer_file_not_found",
                    "message": "Файл приложения временно недоступен.",
                },
            )
            return
        try:
            installer_file = APP_DOWNLOAD_FILE.open("rb")
            file_size = os.fstat(installer_file.fileno()).st_size
        except OSError:
            self._send_json(
                500,
                {
                    "ok": False,
                    "reason": "installer_file_read_error",
                    "message": "Не удалось прочитать файл приложения.",
                },
            )
            return
        try:
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "application/vnd.microsoft.portable-executable",
            )
            self.send_header(
                "Content-Disposition",
                'attachment; filename="MiltonPrivateInstaller.exe"',
            )
            self.send_header("Content-Length", str(file_size))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            while chunk := installer_file.read(1024 * 1024):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return
        except OSError:
            return
        finally:
            installer_file.close()

    def do_GET(self) -> None:
        request_path = self.path.split("?", 1)[0]
        if request_path == "/download-app":
            self._send_app_download_v2(as_zip=False)
            return
        if request_path == "/download-app-zip":
            self._send_app_download_v2(as_zip=True)
            return
        if request_path == "/health":
            self._send_json(200, self._health_payload())
            return
        if request_path == "/hint-versions":
            self._send_json(200, {"ok": True, "versions": load_hints_manifest()})
            return
        if request_path == "/admin/codes":
            if not self._is_admin_allowed():
                self._send_json(403, {"ok": False, "reason": "forbidden"})
                return
            self._send_json(200, {"ok": True, "items": db.list_private_install_codes()})
            return
        if request_path == "/admin/devices":
            if not self._is_admin_allowed():
                self._send_json(403, {"ok": False, "reason": "forbidden"})
                return
            self._send_json(200, {"ok": True, "items": db.list_private_install_devices()})
            return
        self._send_json(404, {"ok": False, "reason": "not_found"})

    def do_POST(self) -> None:
        if self.path == "/admin/upload-hint":
            self._handle_admin_upload_hint()
            return

        if self.path == "/admin/block-key":
            self._handle_admin_block_key()
            return

        if self.path == "/admin/unblock-key":
            self._handle_admin_unblock_key()
            return

        if self.path == "/key-status":
            self._handle_key_status()
            return

        if self.path == "/activate":
            self._handle_hint_download(register_device=True)
            return

        if self.path == "/download-update":
            self._handle_hint_download(register_device=False)
            return

        self._send_json(404, {"ok": False, "reason": "not_found"})

    def _read_json_payload(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1024 * 1024:
                return None
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return None

    def _handle_key_status(self) -> None:
        payload = self._read_json_payload()
        if payload is None:
            self._send_json(400, {"ok": False, "reason": "bad_json"})
            return
        code = str(payload.get("code", "")).strip()
        fingerprint = str(payload.get("device_fingerprint", "")).strip()
        telegram_username = str(payload.get("telegram_username", "")).strip()
        if not code or not fingerprint:
            self._send_json(400, {"ok": False, "reason": "missing_code_or_device"})
            return
        access = db.get_private_install_access_status(
            code,
            fingerprint,
            require_activated_device=True,
            telegram_username=telegram_username,
        )
        self._send_json(200, {"ok": True, **access})

    def _handle_admin_block_key(self) -> None:
        if not self._is_admin_allowed():
            self._send_json(403, {"ok": False, "reason": "forbidden"})
            return
        payload = self._read_json_payload()
        if payload is None:
            self._send_json(400, {"ok": False, "reason": "bad_json"})
            return
        code = str(payload.get("code", "")).strip()
        reason = str(payload.get("reason", "")).strip()
        if not code:
            self._send_json(400, {"ok": False, "reason": "missing_code"})
            return
        if not db.block_private_install_code(code, reason):
            self._send_json(404, {"ok": False, "reason": "code_not_found"})
            return
        self._send_json(200, {"ok": True, "code": code, "status": "blocked"})

    def _handle_admin_unblock_key(self) -> None:
        if not self._is_admin_allowed():
            self._send_json(403, {"ok": False, "reason": "forbidden"})
            return
        payload = self._read_json_payload()
        if payload is None:
            self._send_json(400, {"ok": False, "reason": "bad_json"})
            return
        code = str(payload.get("code", "")).strip()
        if not code:
            self._send_json(400, {"ok": False, "reason": "missing_code"})
            return
        if not db.unblock_private_install_code(code):
            self._send_json(409, {"ok": False, "reason": "key_not_blocked"})
            return
        status = db.get_private_install_access_status(code).get("status", "active")
        self._send_json(200, {"ok": True, "code": code, "status": status})

    def _handle_hint_download(self, *, register_device: bool) -> None:
        payload = self._read_json_payload()
        if payload is None:
            self._send_json(400, {"ok": False, "reason": "bad_json"})
            return

        code = str(payload.get("code", "")).strip()
        fingerprint = str(payload.get("device_fingerprint", "")).strip()
        telegram_username = str(payload.get("telegram_username", "")).strip()
        if not code or not fingerprint:
            self._send_json(400, {"ok": False, "reason": "missing_code_or_device"})
            return
        variant = str(payload.get("variant", "transparent")).strip().lower()
        if variant not in {"transparent", "black"}:
            self._send_json(400, {"ok": False, "reason": "bad_variant"})
            return

        if register_device:
            ok, reason = db.register_private_install_device(
                code=code,
                device_fingerprint=fingerprint,
                computer_name=str(payload.get("computer_name", "")),
                os_user=str(payload.get("os_user", "")),
                platform=str(payload.get("platform", "")),
                install_path=str(payload.get("install_path", "")),
                telegram_username=telegram_username,
            )
        else:
            ok, reason = self._validate_existing_device(code, fingerprint, telegram_username)
        if not ok:
            access = db.get_private_install_access_status(
                code,
                fingerprint,
                require_activated_device=not register_device,
                telegram_username=telegram_username,
            )
            self._send_json(
                409,
                {
                    "ok": False,
                    "reason": reason,
                    "status": access.get("status", ""),
                    "block_reason": access.get("block_reason", ""),
                    "expires_at": access.get("expires_at", ""),
                },
            )
            return

        try:
            archive = build_private_hints_zip(variant)
        except FileNotFoundError:
            self._send_json(404, {"ok": False, "reason": "private_hint_file_not_found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(archive)))
        self.end_headers()
        self.wfile.write(archive)

    def _validate_existing_device(
        self,
        code: str,
        fingerprint: str,
        telegram_username: str = "",
    ) -> tuple[bool, str]:
        access = db.get_private_install_access_status(
            code,
            fingerprint,
            require_activated_device=True,
            telegram_username=telegram_username,
        )
        if not access["allowed"]:
            return False, access["reason"]
        db.touch_private_install_device(code, fingerprint)
        return True, "ok"

    def _handle_admin_upload_hint(self) -> None:
        if not self._is_admin_allowed():
            self._send_json(403, {"ok": False, "reason": "forbidden"})
            return

        variant = self.headers.get("X-Hint-Variant", "transparent").strip().lower()
        if variant not in {"transparent", "black"}:
            self._send_json(400, {"ok": False, "reason": "bad_variant"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"ok": False, "reason": "bad_length"})
            return
        if length <= 0 or length > MAX_UPLOAD_SIZE:
            self._send_json(400, {"ok": False, "reason": "bad_file_size"})
            return

        data = self.rfile.read(length)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            self._send_json(400, {"ok": False, "reason": "not_png"})
            return

        PRIVATE_HINTS_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
        destination = hint_path_for_variant(variant)
        temp_destination = destination.with_name(destination.name + ".uploading")
        try:
            temp_destination.write_bytes(data)
            os.replace(temp_destination, destination)
        finally:
            try:
                if temp_destination.exists():
                    temp_destination.unlink()
            except OSError:
                pass
        version_info = bump_hint_version(variant)
        self._send_json(
            200,
            {
                "ok": True,
                "variant": variant,
                "filename": destination.name,
                "size": len(data),
                "version": version_info.get("version"),
                "updated_at": version_info.get("updated_at"),
            },
        )


def main() -> None:
    db.init_db()
    server = ThreadingHTTPServer((HOST, PORT), InstallerApiHandler)
    print(f"Installer API started on {HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
