import asyncio
from io import BytesIO
from datetime import datetime, timedelta
import html
import logging
import os
from pathlib import Path
import re
import secrets
import zipfile

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import config as app_config
from config import (
    ADMIN_ID,
    BOT_TOKEN,
    PRIVATE_CHANNEL_ID,
    REQUIRED_CHANNEL_URL,
    REQUIRED_CHANNEL_USERNAME,
)
import database as db
import messages as msg

try:
    from PIL import Image
except Exception:
    Image = None

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
PRIVATE_DEMO_IMAGE_PATH = BASE_DIR / "assets" / "private_demo_preview.png"
APP_DOWNLOAD_DIR = BASE_DIR / "downloads"
APP_INSTALLER_PATH = APP_DOWNLOAD_DIR / "MiltonPrivateInstaller.exe"
APP_INSTALLER_ZIP_PATH = APP_DOWNLOAD_DIR / "MiltonPrivateInstaller.zip"
DEFAULT_APP_DOWNLOAD_URL = "https://disk.yandex.ru/d/TE7PvgiG7IWdUw"
APP_DOWNLOAD_URL = getattr(
    app_config,
    "APP_DOWNLOAD_URL",
    os.getenv(
        "APP_DOWNLOAD_URL",
        getattr(app_config, "PRIVATE_INSTALLER_DOWNLOAD_URL", ""),
    ),
).strip() or DEFAULT_APP_DOWNLOAD_URL
APP_DOWNLOAD_ZIP_URL = getattr(
    app_config,
    "APP_DOWNLOAD_ZIP_URL",
    os.getenv("APP_DOWNLOAD_ZIP_URL", ""),
)
FINAL_HINT_FILENAME = "f1_help_overlay.png"


def is_stateless_test_user(user) -> bool:
    return db.is_stateless_test_username(getattr(user, "username", ""))

SERVERS = {
    msg.BTN_SERVER_YELLOW: {
        "key": "yellow",
        "label": "YELLOW",
    }
}

ORGANIZATIONS = {
    msg.BTN_ORG_FSB: {"key": "fsb", "label": "ФСБ"},
    msg.BTN_ORG_MVD: {"key": "mvd", "label": "ППС/ДПС"},
    msg.BTN_ORG_VCH: {"key": "vch", "label": "ВЧ"},
    msg.BTN_ORG_PR: {"key": "pr", "label": "ПР"},
    msg.BTN_ORG_FSIN: {"key": "fsin", "label": "ФСИН"},
}

BACKGROUND_VARIANTS = {
    msg.BTN_MVD_BG_TRANSPARENT: {
        "suffix": "transparent",
        "label": "прозрачный фон",
    },
    msg.BTN_MVD_BG_BLACK: {
        "suffix": "black",
        "label": "чёрный фон",
    },
}

STATUS_LABELS = {
    "actual": "Актуальна",
    "updating": "В процессе обновления",
    "stale": "Не актуальна",
}

STATUS_ICONS = {
    "actual": "🟢",
    "updating": "🟡",
    "stale": "🔴",
}

STATUS_BUTTONS = {
    msg.BTN_STATUS_ACTUAL: "actual",
    msg.BTN_STATUS_UPDATING: "updating",
    msg.BTN_STATUS_STALE: "stale",
}


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def is_admin_in_user_mode(ctx: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    return is_admin(user_id) and ctx.user_data.get("admin_interface_mode") == "user"


def is_admin_panel_mode(ctx: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    return is_admin(user_id) and not is_admin_in_user_mode(ctx, user_id)


def user_display_name(user) -> str:
    parts = [user.first_name or "", user.last_name or ""]
    return " ".join(part for part in parts if part) or "Без имени"


def generate_private_install_code() -> str:
    return "MILTON-" + secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16].upper()


def normalize_admin_entered_username(username: str) -> str:
    return username.strip().lstrip("@").lower()


def build_manual_access_key_message(username: str, install_code: str) -> str:
    download_url = APP_DOWNLOAD_URL.strip() or "Ссылка на приложение временно не настроена"
    return (
        "<b>Готовое сообщение для пользователя</b>\n\n"
        f"Пользователь: <b>@{html.escape(username)}</b>\n"
        f"Ключ доступа:\n<code>{html.escape(install_code)}</code>\n\n"
        f"📥 Скачать приложение:\n{html.escape(download_url)}\n\n"
        "Инструкция:\n"
        "1. Скачайте и запустите MiltonPrivateInstaller.exe.\n"
        "2. Введите свой Telegram username и ключ доступа.\n"
        "3. Выберите папку Amazing Games.\n"
        "4. Нажмите «Установить подсказку».\n\n"
        "Если браузер или Windows предупреждает о файле, это может происходить из-за того, "
        "что приложение собрано без цифровой подписи. Скачивайте приложение только по этой официальной ссылке.\n\n"
        "Не передавайте ключ другим пользователям."
    )


def create_manual_access_key_for_username(username: str) -> str | None:
    normalized_username = normalize_admin_entered_username(username)
    if not normalized_username:
        return None
    for _attempt in range(10):
        code = generate_private_install_code()
        if db.create_manual_private_install_code(normalized_username, code):
            return code
    return None


def get_or_create_secure_install_code(user_id: int) -> dict | None:
    existing = db.get_current_private_install_code_for_user(user_id)
    if existing:
        return existing
    private_request = db.get_latest_approved_private_request(user_id)
    if not private_request:
        return None
    for _attempt in range(5):
        code = generate_private_install_code()
        db.create_private_install_code(private_request["id"], user_id, code)
        created = db.get_current_private_install_code_for_user(user_id)
        if created:
            return created
    return None


def private_migration_admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Отключить старые ключи",
                    callback_data="migration_revoke",
                )
            ],
            [
                InlineKeyboardButton(
                    "Опубликовать объявление",
                    callback_data="migration_announce",
                ),
                InlineKeyboardButton(
                    "Статистика",
                    callback_data="migration_status",
                ),
            ],
            [
                InlineKeyboardButton(
                    "Отправить ключ по ID",
                    callback_data="migration_resend",
                )
            ],
        ]
    )


def private_migration_status_text() -> str:
    status = db.get_private_install_migration_status()
    backup = status["last_backup_path"] or "ещё не создана"
    return (
        "<b>Миграция защищённого приложения</b>\n\n"
        f"Текущее поколение ключей: <b>{status['current_generation']}</b>\n"
        f"Новых ключей выдано: <b>{status['current_keys']}</b>\n"
        f"Новое приложение активировали: <b>{status['activated_keys']}</b>\n"
        f"Старых ключей отозвано: <b>{status['revoked_keys']}</b>\n"
        f"Последняя миграция: {status['last_migration_at'] or 'не запускалась'}\n"
        f"Резервная копия: <code>{html.escape(backup)}</code>"
    )


async def send_secure_installer_access(ctx, user_id: int, install_code: str) -> None:
    download_url = APP_DOWNLOAD_URL.strip()
    valid_download_url = download_url.startswith(("https://", "http://"))
    reply_markup = None
    if valid_download_url:
        reply_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("📥 Скачать приложение", url=download_url)]]
        )

    await ctx.bot.send_message(
        chat_id=user_id,
        text=msg.PRIVATE_MIGRATION_ACCESS.format(
            install_code=install_code,
            download_url=(
                html.escape(download_url)
                if valid_download_url
                else "Ссылка временно недоступна"
            ),
            zip_download_url="",
        ),
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
    )
    if not valid_download_url:
        await ctx.bot.send_message(
            chat_id=user_id,
            text="Ссылка на приложение ещё не настроена. Обратитесь к администратору.",
        )


def main_keyboard(include_admin_switch: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [msg.BTN_SECTION_READY, msg.BTN_SECTION_CUSTOM],
        [msg.BTN_SECTION_FAVORITES],
        [msg.BTN_CONTACT_ADMIN],
    ]
    if include_admin_switch:
        rows.append([msg.BTN_ADMIN_SWITCH_ADMIN])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def favorites_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [msg.BTN_FAVORITES_OPEN, msg.BTN_FAVORITES_NOTIFY],
            [msg.BTN_BACK],
        ],
        resize_keyboard=True,
    )


def custom_private_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [msg.BTN_PRIVATE_HOW, msg.BTN_PRIVATE_WHAT],
            [msg.BTN_PRIVATE_DEMO, msg.BTN_PRIVATE_STATUS],
            [msg.BTN_CUSTOM_REVIEWS],
            [msg.BTN_BACK],
        ],
        resize_keyboard=True,
    )


def private_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [msg.BTN_PRIVATE_HOW, msg.BTN_PRIVATE_WHAT],
            [msg.BTN_PRIVATE_DEMO, msg.BTN_PRIVATE_STATUS],
            [msg.BTN_BACK],
        ],
        resize_keyboard=True,
    )


def ai_keyboard(has_access: bool = False) -> ReplyKeyboardMarkup:
    if has_access:
        rows = [
            [msg.BTN_AI_ASK, msg.BTN_AI_STATUS],
            [msg.BTN_BACK],
        ]
    else:
        rows = [
            [msg.BTN_AI_HOW, msg.BTN_AI_ASK],
            [msg.BTN_AI_SEND, msg.BTN_AI_STATUS],
            [msg.BTN_BACK],
        ]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def org_keyboard() -> ReplyKeyboardMarkup:
    status_map = db.get_hint_status_map("yellow")
    fsb = user_org_button_label("fsb", status_map)
    mvd = user_org_button_label("mvd", status_map)
    vch = user_org_button_label("vch", status_map)
    pr = user_org_button_label("pr", status_map)
    fsin = user_org_button_label("fsin", status_map)
    return ReplyKeyboardMarkup(
        [
            [fsb, mvd],
            [vch, pr],
            [fsin],
            [msg.BTN_BACK],
        ],
        resize_keyboard=True,
    )


def admin_keyboard(include_show_notifications: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [msg.BTN_ADMIN_UPDATE, msg.BTN_ADMIN_SET_STATUS],
        [msg.BTN_ADMIN_LIST, msg.BTN_ADMIN_CUSTOM_ORDERS],
        [msg.BTN_ADMIN_STATS, msg.BTN_ADMIN_REVIEWS],
        [msg.BTN_ADMIN_BLACKLIST_ADD, msg.BTN_ADMIN_BLACKLIST_REMOVE],
        [msg.BTN_ADMIN_BLACKLIST_LIST],
        [msg.BTN_ADMIN_BROADCAST],
        [msg.BTN_ADMIN_APP],
        [msg.BTN_ADMIN_PRIVATE_MIGRATION],
        [msg.BTN_ADMIN_HELP],
    ]
    if include_show_notifications:
        rows.insert(0, [msg.BTN_ADMIN_SHOW_NOTIFICATIONS])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def admin_private_review_keyboard(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Одобрить",
                    callback_data=f"private_approve:{request_id}",
                ),
                InlineKeyboardButton(
                    "❌ Отклонить",
                    callback_data=f"private_deny:{request_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    "🔄 Плохой скриншот",
                    callback_data=f"private_deny_bad:{request_id}",
                ),
                InlineKeyboardButton(
                    "🔍 Платёж не найден",
                    callback_data=f"private_deny_notfound:{request_id}",
                ),
            ],
        ]
    )


def photo_purpose_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    msg.BTN_PHOTO_TO_ADMIN,
                    callback_data="photo_choice:admin",
                )
            ],
            [
                InlineKeyboardButton(
                    msg.BTN_PHOTO_PRIVATE_PAYMENT,
                    callback_data="photo_choice:private_payment",
                )
            ],
        ]
    )


def admin_app_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("📤 Загрузить EXE/ZIP", callback_data="app_upload")],
        [InlineKeyboardButton("ℹ️ Информация о файлах", callback_data="app_info")],
        [InlineKeyboardButton("📣 Разослать обновление", callback_data="app_broadcast_prepare")],
    ]
    if APP_DOWNLOAD_URL.strip().startswith(("http://", "https://")):
        rows.append([InlineKeyboardButton("📥 Скачать приложение", url=APP_DOWNLOAD_URL.strip())])
    return InlineKeyboardMarkup(rows)


def app_file_info_text() -> str:
    def describe(path: Path) -> str:
        if not path.is_file():
            return f"{path.name}: нет файла"
        stat = path.stat()
        updated_at = datetime.fromtimestamp(stat.st_mtime).strftime("%d.%m.%Y %H:%M")
        return f"{path.name}: есть, {stat.st_size} байт, обновлён {updated_at}"

    return (
        "<b>🖥 Приложение для приватных подсказок</b>\n\n"
        f"{describe(APP_INSTALLER_PATH)}\n"
        f"{describe(APP_INSTALLER_ZIP_PATH)}\n\n"
        f"Основная ссылка для пользователей:\n<code>{html.escape(APP_DOWNLOAD_URL.strip())}</code>\n\n"
        f"Резервная ZIP-ссылка API:\n<code>{html.escape(APP_DOWNLOAD_ZIP_URL.strip())}</code>\n\n"
        "Пользователям отправляется основная ссылка на Яндекс Диск. "
        "PyInstaller EXE без цифровой подписи иногда вызывает ложные предупреждения, "
        "а прямые HTTP/IP-ссылки часто выглядят подозрительно для браузеров и Windows."
    )


def app_update_message_text() -> str:
    return (
        "<b>🖥 Вышла новая версия приложения для приватных подсказок.</b>\n\n"
        f"📥 Скачать приложение:\n{html.escape(APP_DOWNLOAD_URL.strip())}\n\n"
        "Инструкция:\n"
        "1. Скачайте новую версию.\n"
        "2. Закройте старое приложение через меню Exit/Выход.\n"
        "3. Запустите новый файл.\n"
        "4. Ваш ключ доступа должен сохраниться, если активация уже была выполнена.\n\n"
        "Если браузер или Windows предупреждает о файле, это может происходить из-за того, "
        "что приложение собрано без цифровой подписи. Скачивайте приложение только по этой официальной ссылке.\n\n"
        "Если возникли проблемы — напишите администратору."
    )


def app_download_keyboard() -> InlineKeyboardMarkup:
    rows = []
    if APP_DOWNLOAD_URL.strip().startswith(("http://", "https://")):
        rows.append([InlineKeyboardButton("📥 Скачать приложение", url=APP_DOWNLOAD_URL.strip())])
    return InlineKeyboardMarkup(rows) if rows else None


def refresh_app_zip_from_exe() -> None:
    if not APP_INSTALLER_PATH.is_file():
        return
    APP_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    temp_zip = APP_INSTALLER_ZIP_PATH.with_suffix(".zip.uploading")
    with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(APP_INSTALLER_PATH, APP_INSTALLER_PATH.name)
    os.replace(temp_zip, APP_INSTALLER_ZIP_PATH)


def detect_hint_variant_from_filename(filename: str | None) -> str | None:
    if not filename:
        return None
    normalized = filename.casefold().replace("ё", "е")
    is_black = any(marker in normalized for marker in ("черный фон", "black background", "black"))
    has_transparent_marker = any(marker in normalized for marker in ("прозрачный фон", "прозрач", "transparent"))
    if is_black and has_transparent_marker:
        return None
    return "black" if is_black else "transparent"


def hint_variant_label(variant: str) -> str:
    return "чёрный фон" if variant == "black" else "прозрачный фон"


def get_uploaded_original_filename(message) -> str:
    document = getattr(message, "document", None)
    return (getattr(document, "file_name", "") or "").strip()


def hint_variant_choice_keyboard(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Прозрачный фон", callback_data=f"{prefix}:transparent"),
                InlineKeyboardButton("Чёрный фон", callback_data=f"{prefix}:black"),
            ]
        ]
    )


def classify_hint_png_variant(image_bytes: bytes) -> str | None:
    if Image is None:
        return None
    try:
        with Image.open(BytesIO(image_bytes)) as image:
            rgba = image.convert("RGBA")
            width, height = rgba.size
            if width <= 0 or height <= 0:
                return None
            alpha = rgba.getchannel("A")
            extrema = alpha.getextrema()
            if extrema and extrema[0] < 250:
                return "transparent"

            sample_points = []
            step_x = max(1, width // 12)
            step_y = max(1, height // 12)
            for x in range(0, width, step_x):
                sample_points.append((x, 0))
                sample_points.append((x, height - 1))
            for y in range(0, height, step_y):
                sample_points.append((0, y))
                sample_points.append((width - 1, y))
            if not sample_points:
                return None
            dark = 0
            for x, y in sample_points:
                r, g, b, _a = rgba.getpixel((min(x, width - 1), min(y, height - 1)))
                if (r + g + b) / 3 <= 45:
                    dark += 1
            if dark / len(sample_points) >= 0.65:
                return "black"
    except Exception:
        logger.exception("Failed to classify hint png")
    return None


async def download_message_image_bytes(message, media_kind: str) -> bytes:
    if media_kind == "document":
        telegram_file = await message.document.get_file()
    else:
        telegram_file = await message.photo[-1].get_file()
    data = await telegram_file.download_as_bytearray()
    return bytes(data)


def subscription_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    msg.BTN_SUBSCRIBE,
                    url=REQUIRED_CHANNEL_URL,
                )
            ],
            [
                InlineKeyboardButton(
                    msg.BTN_CHECK_SUBSCRIPTION,
                    callback_data="check_subscription",
                )
            ],
        ]
    )


def admin_server_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            list(SERVERS.keys()),
            [msg.BTN_ADMIN_CANCEL],
        ],
        resize_keyboard=True,
    )


def admin_org_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [msg.BTN_ORG_FSB, msg.BTN_ORG_MVD],
            [msg.BTN_ORG_VCH, msg.BTN_ORG_PR],
            [msg.BTN_ORG_FSIN],
            [msg.BTN_ADMIN_CANCEL],
        ],
        resize_keyboard=True,
    )


def mvd_background_keyboard(cancel_button: str = None, include_both: bool = False) -> ReplyKeyboardMarkup:
    back_btn = cancel_button or msg.BTN_BACK
    rows = [[msg.BTN_MVD_BG_TRANSPARENT, msg.BTN_MVD_BG_BLACK]]
    if include_both:
        rows.append([msg.BTN_MVD_BG_BOTH])
    rows.append([back_btn])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def ready_context_keyboard(org_key: str | None = None) -> ReplyKeyboardMarkup:
    if org_key and (org_key.endswith("_transparent") or org_key.endswith("_black")):
        return mvd_background_keyboard()
    return org_keyboard()


def admin_status_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [msg.BTN_STATUS_ACTUAL, msg.BTN_STATUS_UPDATING],
            [msg.BTN_STATUS_STALE],
            [msg.BTN_ADMIN_CANCEL],
        ],
        resize_keyboard=True,
    )


def clear_admin_upload_state(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    ctx.user_data.pop("admin_mode", None)
    ctx.user_data.pop("admin_server_key", None)
    ctx.user_data.pop("admin_server_label", None)
    ctx.user_data.pop("admin_org_key", None)
    ctx.user_data.pop("admin_org_label", None)
    ctx.user_data.pop("admin_base_org_key", None)
    ctx.user_data.pop("admin_base_org_label", None)
    ctx.user_data.pop("admin_org_keys", None)
    ctx.user_data.pop("admin_pair_base_org_key", None)
    ctx.user_data.pop("admin_pair_base_org_label", None)
    ctx.user_data.pop("admin_price_order_id", None)
    ctx.user_data.pop("admin_delivery_order_id", None)
    ctx.user_data.pop("admin_private_deny_request_id", None)
    ctx.user_data.pop("admin_ai_deny_request_id", None)
    ctx.user_data.pop("pending_hint_pair_files", None)
    ctx.user_data.pop("pending_hint_pair_unknown_file", None)
    ctx.user_data.pop("pending_hint_single_file", None)


def clear_custom_order_state(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    ctx.user_data.pop("custom_order_mode", None)
    ctx.user_data.pop("custom_order_server", None)
    ctx.user_data.pop("custom_order_org", None)
    ctx.user_data.pop("custom_order_server_manual", None)
    ctx.user_data.pop("custom_order_org_manual", None)
    ctx.user_data.pop("awaiting_payment_order_id", None)
    ctx.user_data.pop("awaiting_review_order_id", None)
    ctx.user_data.pop("awaiting_private_review_request_id", None)
    ctx.user_data.pop("awaiting_ai_question", None)
    ctx.user_data.pop("awaiting_ai_payment_screenshot", None)


def status_label(status_key: str) -> str:
    return STATUS_LABELS.get(status_key, status_key)


def status_icon(status_key: str) -> str:
    return STATUS_ICONS.get(status_key, "⚪")


def status_with_icon(status_key: str) -> str:
    return f"{status_icon(status_key)} {status_label(status_key)}"


def get_base_org_key(org_key: str) -> str:
    for variant in BACKGROUND_VARIANTS.values():
        suffix = "_" + variant["suffix"]
        if org_key.endswith(suffix):
            return org_key[: -len(suffix)]
    return org_key


def get_org_label_by_key(org_key: str) -> str:
    base_key = get_base_org_key(org_key)
    for organization in ORGANIZATIONS.values():
        if organization["key"] == base_key:
            return organization["label"]
    return base_key


def hint_display_label(org_key: str) -> str:
    base_label = get_org_label_by_key(org_key)
    for variant in BACKGROUND_VARIANTS.values():
        suffix = "_" + variant["suffix"]
        if org_key.endswith(suffix):
            return build_variant_label(base_label, variant["label"])
    return base_label


def build_variant_key(base_org_key: str, background_suffix: str) -> str:
    return f"{base_org_key}_{background_suffix}"


def build_variant_label(base_org_label: str, background_label: str) -> str:
    return f"{base_org_label} • {background_label}"


def get_background_variant(text: str) -> dict | None:
    return BACKGROUND_VARIANTS.get(text)


def user_org_button_label(org_key: str, status_map: dict[str, str] | None = None) -> str:
    organization = next(
        (item for item in ORGANIZATIONS.values() if item["key"] == org_key),
        None,
    )
    if not organization:
        return org_key

    statuses = []
    status_map = status_map or {}
    for variant in BACKGROUND_VARIANTS.values():
        status = status_map.get(build_variant_key(org_key, variant["suffix"]))
        if status:
            statuses.append(status)
    if "actual" in statuses:
        status = "actual"
    elif "updating" in statuses:
        status = "updating"
    else:
        status = "stale"
    return f"{status_icon(status)} {organization['label']}"


def normalize_org_button_text(text: str) -> str:
    prefixes = ("🟢 ", "🟡 ", "🔴 ")
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix):]
    return text


def normalize_notification_org_text(text: str) -> str:
    prefixes = ("✅ ", "⚪ ", "🔔 ")
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix):]
    return text


def notification_keyboard(user_id: int, server_key: str = "yellow") -> ReplyKeyboardMarkup:
    subscribed = set(db.list_org_notification_prefs(user_id, server_key))
    rows = []
    row = []
    for button_label in (
        msg.BTN_ORG_FSB,
        msg.BTN_ORG_MVD,
        msg.BTN_ORG_VCH,
        msg.BTN_ORG_PR,
        msg.BTN_ORG_FSIN,
    ):
        organization = ORGANIZATIONS[button_label]
        prefix = "✅" if organization["key"] in subscribed else "⚪"
        row.append(f"{prefix} {organization['label']}")
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([msg.BTN_BACK])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def build_hint_inline_keyboard(
    user_id: int,
    server_key: str,
    org_key: str,
) -> InlineKeyboardMarkup | None:
    if is_admin(user_id):
        return None

    base_org_key = get_base_org_key(org_key)
    favorite_text = (
        msg.BTN_HINT_FAVORITE_REMOVE
        if db.is_favorite_hint(user_id, server_key, org_key)
        else msg.BTN_HINT_FAVORITE_ADD
    )
    notify_text = (
        msg.BTN_HINT_NOTIFY_REMOVE
        if db.is_org_notification_enabled(user_id, server_key, base_org_key)
        else msg.BTN_HINT_NOTIFY_ADD
    )
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    favorite_text,
                    callback_data=f"fav_toggle:{server_key}:{org_key}",
                )
            ],
            [
                InlineKeyboardButton(
                    notify_text,
                    callback_data=f"notif_toggle:{server_key}:{base_org_key}:{org_key}",
                )
            ],
            [
                InlineKeyboardButton(
                    msg.BTN_REPORT_STALE,
                    callback_data=f"report_stale:{server_key}:{org_key}",
                )
            ],
        ]
    )


def should_delete_user_trigger_message(text: str | None) -> bool:
    if not text:
        return False

    button_texts = {
        msg.BTN_SECTION_READY,
        msg.BTN_SECTION_CUSTOM,
        msg.BTN_SECTION_FAVORITES,
        msg.BTN_SECTION_SHOWCASE,
        msg.BTN_CUSTOM_HINT,
        msg.BTN_FAVORITES_OPEN,
        msg.BTN_FAVORITES_NOTIFY,
        msg.BTN_SECTION_PRIVATE,
        msg.BTN_CONTACT_ADMIN,
        msg.BTN_CUSTOM_REVIEWS,
        msg.BTN_BACK,
        msg.BTN_SERVER_YELLOW,
        msg.BTN_SERVER_OTHER,
        msg.BTN_ORG_FSB,
        msg.BTN_ORG_MVD,
        msg.BTN_ORG_VCH,
        msg.BTN_ORG_PR,
        msg.BTN_ORG_FSIN,
        msg.BTN_ORG_OTHER,
        msg.BTN_PRIVATE_HOW,
        msg.BTN_PRIVATE_WHAT,
        msg.BTN_PRIVATE_DEMO,
        msg.BTN_PRIVATE_STATUS,
        msg.BTN_MVD_BG_TRANSPARENT,
        msg.BTN_MVD_BG_BLACK,
        msg.BTN_REPORT_STALE,
    }

    if text in button_texts:
        return True

    normalized_notification = normalize_notification_org_text(text)
    if normalized_notification in ORGANIZATIONS:
        return True

    return get_organization_from_button_text(text) is not None


def get_organization_from_button_text(text: str) -> dict | None:
    normalized = normalize_org_button_text(text)
    return ORGANIZATIONS.get(normalized)


def order_status_label(status: str) -> str:
    labels = {
        "pending_review": "На рассмотрении",
        "waiting_user_decision": "Ожидает решения пользователя",
        "waiting_payment": "Ожидает оплату",
        "payment_sent": "Оплата на проверке",
        "in_progress": "В работе",
        "delivered": "Отправлен, ждёт отзыв",
        "completed": "Завершён",
        "declined_by_admin": "Отклонён админом",
        "declined_by_user": "Отклонён пользователем",
    }
    return labels.get(status, status)


def format_short_datetime(value: str) -> str:
    if not value:
        return "—"
    try:
        dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value
    return dt.strftime("%d.%m %H:%M")


def build_admin_order_reminder() -> str:
    orders = db.list_active_custom_orders()
    if not orders:
        return ""

    counts = {
        "pending_review": 0,
        "waiting_user_decision": 0,
        "waiting_payment": 0,
        "payment_sent": 0,
        "in_progress": 0,
        "delivered": 0,
    }
    for order in orders:
        status = order["status"]
        if status in counts:
            counts[status] += 1

    lines = []
    if counts["pending_review"]:
        lines.append(f"• На рассмотрении: <b>{counts['pending_review']}</b>")
    if counts["waiting_user_decision"]:
        lines.append(f"• Ожидают решения по цене: <b>{counts['waiting_user_decision']}</b>")
    if counts["waiting_payment"]:
        lines.append(f"• Ожидают оплату: <b>{counts['waiting_payment']}</b>")
    if counts["payment_sent"]:
        lines.append(f"• Оплата на проверке: <b>{counts['payment_sent']}</b>")
    if counts["in_progress"]:
        lines.append(f"• В работе: <b>{counts['in_progress']}</b>")
    if counts["delivered"]:
        lines.append(f"• Ждут отзыв: <b>{counts['delivered']}</b>")

    if not lines:
        return ""
    return "\n\n⏰ <b>Напоминание по заказам</b>\n" + "\n".join(lines)


def build_admin_panel_text() -> str:
    return msg.ADMIN_WELCOME + build_admin_order_reminder()


async def send_admin_notification(
    ctx: ContextTypes.DEFAULT_TYPE,
    *,
    kind: str,
    ref_id: int = 0,
    text: str = "",
    file_id: str = "",
    parse_mode: str | None = None,
) -> None:
    if ctx.user_data.get("admin_interface_mode") == "user":
        db.queue_admin_notification(
            kind=kind,
            ref_id=ref_id,
            text=text,
            file_id=file_id,
            parse_mode=parse_mode or "",
        )
        return

    if kind == "text":
        await ctx.bot.send_message(
            chat_id=ADMIN_ID,
            text=text,
            parse_mode=parse_mode,
        )
    elif kind == "photo":
        await ctx.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=file_id,
            caption=text or None,
            parse_mode=parse_mode,
        )
    elif kind == "document":
        await ctx.bot.send_document(
            chat_id=ADMIN_ID,
            document=file_id,
            caption=text or None,
            parse_mode=parse_mode,
        )


async def flush_admin_notifications(ctx: ContextTypes.DEFAULT_TYPE) -> int:
    notifications = db.get_admin_notifications()
    if not notifications:
        return 0

    for item in notifications:
        kind = item["kind"]
        ref_id = item.get("ref_id", 0)
        if kind == "custom_order_card":
            order = db.get_custom_order(ref_id)
            if not order:
                continue
            await ctx.bot.send_message(
                chat_id=ADMIN_ID,
                text=msg.CUSTOM_ORDER_ADMIN_CARD.format(
                    order_id=order["id"],
                    name=f"{order['first_name']} {order['last_name']}".strip() or "Без имени",
                    user_id=order["user_id"],
                    username=order["username"] or "нет",
                    server=order["requested_server"],
                    organization=order["requested_org"],
                    details=order["details"],
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_order_review_keyboard(order["id"]),
            )
            continue

        if kind == "private_request_card":
            private_request = db.get_private_request_by_id(ref_id)
            if not private_request:
                continue
            await ctx.bot.send_message(
                chat_id=ADMIN_ID,
                text=msg.ADMIN_PRIVATE_NEW_REQUEST.format(
                    request_id=private_request["id"],
                    name=f"{private_request['first_name']} {private_request['last_name']}".strip() or "Без имени",
                    user_id=private_request["user_id"],
                    username=private_request["username"] or "нет",
                    date=private_request["created_at"],
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_private_review_keyboard(private_request["id"]),
            )
            continue

        if kind == "payment_card":
            order = db.get_custom_order(ref_id)
            if not order:
                continue
            await ctx.bot.send_message(
                chat_id=ADMIN_ID,
                text=msg.ADMIN_PAYMENT_CARD.format(
                    order_id=order["id"],
                    name=f"{order['first_name']} {order['last_name']}".strip() or "Без имени",
                    user_id=order["user_id"],
                    server=order["requested_server"],
                    organization=order["requested_org"],
                    price=order["admin_price"],
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_payment_review_keyboard(order["id"]),
            )
            continue

        await send_admin_notification(
            ctx,
            kind=kind,
            text=item["text"],
            file_id=item["file_id"],
            parse_mode=item["parse_mode"] or None,
        )

    db.clear_admin_notifications()
    return len(notifications)


async def notify_users_about_hint_update(
    ctx: ContextTypes.DEFAULT_TYPE,
    server_key: str,
    server_label: str,
    org_key: str,
    org_label: str,
    is_new_hint: bool,
) -> tuple[int, int]:
    user_ids = db.get_user_ids_for_hint_update(server_key, get_base_org_key(org_key))
    text = (
        msg.HINT_BROADCAST_ADDED
        if is_new_hint
        else msg.HINT_BROADCAST_UPDATED
    ).format(server=server_label, organization=org_label)

    sent = 0
    failed = 0
    for user_id in user_ids:
        if user_id == ADMIN_ID:
            continue
        try:
            await ctx.bot.send_message(
                chat_id=user_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )
            sent += 1
        except Exception:
            failed += 1
    return sent, failed


async def run_broadcast_job(
    app,
    admin_chat_id: int,
    formatted_text: str,
) -> None:
    user_ids = [user_id for user_id in db.get_all_user_ids() if user_id != ADMIN_ID]
    sent = 0
    failed = 0

    batch_size = 25
    pause_seconds = 0.15

    try:
        for index, user_id in enumerate(user_ids, start=1):
            try:
                await app.bot.send_message(
                    chat_id=user_id,
                    text=formatted_text,
                    parse_mode=ParseMode.HTML,
                )
                sent += 1
            except Exception:
                failed += 1

            if index % batch_size == 0:
                await asyncio.sleep(pause_seconds)
    finally:
        app.bot_data["broadcast_task"] = None
        try:
            await app.bot.send_message(
                chat_id=admin_chat_id,
                text=msg.ADMIN_BROADCAST_DONE.format(sent=sent, failed=failed),
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            logger.exception("Failed to send broadcast summary to admin")


async def run_app_update_broadcast_job(app, admin_chat_id: int) -> None:
    user_ids = [user_id for user_id in db.get_private_app_user_ids() if user_id != ADMIN_ID]
    sent = 0
    failed = 0
    text = app_update_message_text()
    reply_markup = app_download_keyboard()
    try:
        for index, user_id in enumerate(user_ids, start=1):
            try:
                await app.bot.send_message(
                    chat_id=user_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
                sent += 1
            except Exception:
                failed += 1
            if index % 25 == 0:
                await asyncio.sleep(0.15)
    finally:
        app.bot_data["app_broadcast_task"] = None
        try:
            await app.bot.send_message(
                chat_id=admin_chat_id,
                text=f"Рассылка приложения завершена.\n\nДоставлено: <b>{sent}</b>\nНе доставлено: <b>{failed}</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_keyboard(),
            )
        except Exception:
            logger.exception("Failed to send app broadcast summary to admin")


def remaining_order_time(order: dict) -> str:
    if order["status"] not in {"in_progress", "delivered"} or not order.get("work_started_at"):
        return "Не начат"

    try:
        started_at = datetime.strptime(order["work_started_at"], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return "Неизвестно"

    deadline = started_at + timedelta(days=7)
    now = datetime.utcnow()
    if now >= deadline:
        return "Срок истёк"

    delta = deadline - now
    days = delta.days
    hours = delta.seconds // 3600
    return f"{days} д. {hours} ч."


def review_stars(rating: int) -> str:
    rating = max(0, min(5, rating))
    return "⭐" * rating


def normalize_price_input(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return cleaned

    if re.fullmatch(r"\d+", cleaned):
        return f"{cleaned}₽"

    return cleaned


def is_release_timing_question(text: str) -> bool:
    normalized = " ".join((text or "").lower().split())
    if not normalized:
        return False

    simplified = normalized.replace("ё", "е")
    stripped = "".join(ch for ch in simplified if ch.isalnum() or ch.isspace())

    timing_markers = (
        "когда",
        "скоро",
        "скок",
        "сколько ждать",
        "как скоро",
        "долго еще",
        "долго ещё",
        "через сколько",
        "кагда",
        "када",
        "кокда",
        "когла",
        "скора",
        "скора?",
        "скоро?",
        "долго еше",
        "через скоко",
        "через сколька",
    )
    hint_markers = (
        "подсказ",
        "выйдут",
        "выйдет",
        "будут",
        "будет",
        "обнова",
        "обнов",
        "готово",
        "заказ",
        "подсказки",
        "подсказка",
        "потсказ",
        "падсказ",
        "потсказки",
        "падсказки",
        "выйдит",
        "выйду",
        "выйт",
        "будит",
        "будут?",
        "обнава",
        "обнава",
        "закас",
        "заказ",
    )

    has_timing = any(marker in stripped for marker in timing_markers)
    has_hint_topic = any(marker in stripped for marker in hint_markers)
    return has_timing and has_hint_topic


def custom_order_server_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [msg.BTN_SERVER_YELLOW, msg.BTN_SERVER_OTHER],
            [msg.BTN_BACK],
        ],
        resize_keyboard=True,
    )


def custom_order_org_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [msg.BTN_ORG_FSB, msg.BTN_ORG_MVD],
            [msg.BTN_ORG_VCH, msg.BTN_ORG_PR],
            [msg.BTN_ORG_FSIN, msg.BTN_ORG_OTHER],
            [msg.BTN_BACK],
        ],
        resize_keyboard=True,
    )


def admin_order_review_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    msg.BTN_ORDER_APPROVE,
                    callback_data=f"order_approve:{order_id}",
                ),
                InlineKeyboardButton(
                    msg.BTN_ORDER_REJECT,
                    callback_data=f"order_reject:{order_id}",
                ),
            ]
        ]
    )


def user_price_decision_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    msg.BTN_PRICE_ACCEPT,
                    callback_data=f"price_accept:{order_id}",
                ),
                InlineKeyboardButton(
                    msg.BTN_PRICE_DECLINE,
                    callback_data=f"price_decline:{order_id}",
                ),
            ]
        ]
    )


def admin_payment_review_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    msg.BTN_PAYMENT_APPROVE,
                    callback_data=f"payment_approve:{order_id}",
                ),
                InlineKeyboardButton(
                    msg.BTN_PAYMENT_REJECT,
                    callback_data=f"payment_reject:{order_id}",
                ),
            ]
        ]
    )


def admin_order_delivery_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    msg.BTN_ORDER_SEND_FILE,
                    callback_data=f"order_send_file:{order_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    msg.BTN_ORDER_DELETE,
                    callback_data=f"order_delete:{order_id}",
                )
            ],
        ]
    )


def admin_order_delete_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    msg.BTN_ORDER_DELETE,
                    callback_data=f"order_delete:{order_id}",
                )
            ]
        ]
    )


def review_rating_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("1⭐", callback_data=f"review_rate:{order_id}:1"),
                InlineKeyboardButton("2⭐", callback_data=f"review_rate:{order_id}:2"),
                InlineKeyboardButton("3⭐", callback_data=f"review_rate:{order_id}:3"),
                InlineKeyboardButton("4⭐", callback_data=f"review_rate:{order_id}:4"),
                InlineKeyboardButton("5⭐", callback_data=f"review_rate:{order_id}:5"),
            ]
        ]
    )


def admin_ai_review_keyboard(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Одобрить",
                    callback_data=f"ai_access_approve:{request_id}",
                ),
                InlineKeyboardButton(
                    "❌ Отклонить",
                    callback_data=f"ai_access_deny:{request_id}",
                ),
            ]
        ]
    )


def private_review_rating_keyboard(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("1⭐", callback_data=f"private_review_rate:{request_id}:1"),
                InlineKeyboardButton("2⭐", callback_data=f"private_review_rate:{request_id}:2"),
                InlineKeyboardButton("3⭐", callback_data=f"private_review_rate:{request_id}:3"),
                InlineKeyboardButton("4⭐", callback_data=f"private_review_rate:{request_id}:4"),
                InlineKeyboardButton("5⭐", callback_data=f"private_review_rate:{request_id}:5"),
            ]
        ]
    )


def extract_user_id_from_admin_message(message_text: str | None) -> int | None:
    if not message_text:
        return None

    match = re.search(r"ID:\s*(\d+)", message_text)
    if not match:
        return None

    try:
        return int(match.group(1))
    except ValueError:
        return None


async def ensure_user_subscribed(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> bool:
    user = update.effective_user
    if not user or is_admin(user.id):
        db.cleanup_expired_custom_orders()
        return True

    if db.is_user_blacklisted(user.id):
        if update.message:
            await send_user_service_message(
                update,
                ctx,
                msg.USER_BLACKLIST_BLOCKED,
                reply_markup=ReplyKeyboardRemove(),
                parse_mode=ParseMode.HTML,
                cleanup=False,
            )
        else:
            query = update.callback_query
            if query:
                await query.answer("Вы в чёрном списке.", show_alert=True)
                await query.message.reply_text(
                    msg.USER_BLACKLIST_BLOCKED,
                    parse_mode=ParseMode.HTML,
                    reply_markup=ReplyKeyboardRemove(),
                )
        return False

    if await is_user_subscribed(user.id, ctx):
        db.cleanup_expired_custom_orders()
        db.touch_user_activity(
            user_id=user.id,
            username=user.username or "",
            first_name=user.first_name or "",
            last_name=user.last_name or "",
        )
        return True

    if update.message:
        await send_user_service_message(
            update,
            ctx,
            msg.SUBSCRIPTION_REQUIRED,
            reply_markup=subscription_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return False

    query = update.callback_query
    if query:
        await query.answer("Сначала подпишитесь на канал.", show_alert=True)
        await query.message.reply_text(
            msg.SUBSCRIPTION_REQUIRED,
            parse_mode=ParseMode.HTML,
            reply_markup=subscription_keyboard(),
        )
        return False

    return False


async def is_user_subscribed(
    user_id: int, ctx: ContextTypes.DEFAULT_TYPE
) -> bool:
    try:
        member = await ctx.bot.get_chat_member(REQUIRED_CHANNEL_USERNAME, user_id)
    except Exception:
        return False

    return member.status in {"member", "administrator", "creator"}


async def is_user_in_private_channel(
    user_id: int, ctx: ContextTypes.DEFAULT_TYPE
) -> bool:
    if is_admin(user_id):
        return True
    try:
        member = await ctx.bot.get_chat_member(PRIVATE_CHANNEL_ID, user_id)
    except Exception:
        return False
    return member.status in {"member", "administrator", "creator"}


async def handle_secure_migration_start(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    user = update.effective_user
    if not user or db.is_user_blacklisted(user.id):
        return
    migration = db.get_private_install_migration_status()
    if not migration["migration_ready"]:
        await update.message.reply_text(msg.PRIVATE_MIGRATION_NOT_READY)
        return
    if not await is_user_in_private_channel(user.id, ctx):
        await update.message.reply_text(msg.PRIVATE_MIGRATION_NOT_MEMBER)
        return
    code_row = get_or_create_secure_install_code(user.id)
    if not code_row:
        await update.message.reply_text(msg.PRIVATE_MIGRATION_NOT_ELIGIBLE)
        return
    db.touch_user_activity(
        user_id=user.id,
        username=user.username or "",
        first_name=user.first_name or "",
        last_name=user.last_name or "",
    )
    await send_secure_installer_access(ctx, user.id, code_row["code"])


async def enqueue_user_cleanup_message(
    chat_id: int, message_id: int, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    queue = ctx.user_data.get("user_cleanup_message_ids", [])
    queue.append(message_id)

    while len(queue) > 10:
        old_message_id = queue.pop(0)
        try:
            await ctx.bot.delete_message(chat_id=chat_id, message_id=old_message_id)
        except Exception:
            pass

    ctx.user_data["user_cleanup_message_ids"] = queue


async def track_user_trigger_message(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if is_admin(update.effective_user.id):
        return

    if not should_delete_user_trigger_message(update.message.text):
        return

    await enqueue_user_cleanup_message(
        update.effective_chat.id,
        update.message.message_id,
        ctx,
    )


async def send_user_service_message(
    update: Update,
    ctx: ContextTypes.DEFAULT_TYPE,
    text: str,
    reply_markup=None,
    parse_mode: str | None = None,
    cleanup: bool = True,
) -> None:
    if is_admin_panel_mode(ctx, update.effective_user.id):
        await update.message.reply_text(
            text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
        return

    chat_id = update.effective_chat.id
    await track_user_trigger_message(update, ctx)
    sent = await update.message.reply_text(
        text,
        reply_markup=reply_markup,
        parse_mode=parse_mode,
    )
    if cleanup:
        await enqueue_user_cleanup_message(chat_id, sent.message_id, ctx)


async def send_hint(
    update: Update,
    ctx: ContextTypes.DEFAULT_TYPE,
    server_key: str,
    server_label: str,
    org_key: str,
    org_label: str,
) -> None:
    await send_hint_to_chat(
        ctx=ctx,
        chat_id=update.effective_chat.id,
        user_id=update.effective_user.id,
        server_key=server_key,
        server_label=server_label,
        org_key=org_key,
        org_label=org_label,
        user_data=ctx.user_data,
    )


async def send_hint_to_chat(
    ctx: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user_id: int,
    server_key: str,
    server_label: str,
    org_key: str,
    org_label: str,
    user_data: dict | None = None,
) -> None:
    hint = db.get_hint(server_key, org_key)
    section_keyboard = ready_context_keyboard(org_key)
    if not hint:
        await ctx.bot.send_message(
            chat_id=chat_id,
            text=msg.HINT_NOT_FOUND.format(
                server=server_label,
                organization=org_label,
            ),
            reply_markup=section_keyboard,
            parse_mode=ParseMode.HTML,
        )
        return

    if not is_admin(user_id):
        db.increment_hint_download(server_key, org_key, user_id)

    if user_data is not None:
        user_data["last_hint_server_key"] = server_key
        user_data["last_hint_server_label"] = server_label
        user_data["last_hint_org_key"] = org_key
        user_data["last_hint_org_label"] = org_label

    caption = msg.HINT_CAPTION.format(
        server=server_label,
        organization=org_label,
    )
    caption = (
        caption
        + "\n\n"
        + msg.HINT_STATUS_LINE.format(status=status_with_icon(hint["status"]))
    )
    hint_reply_markup = build_hint_inline_keyboard(user_id, server_key, org_key)
    if hint["media_type"] == "document":
        await ctx.bot.send_document(
            chat_id=chat_id,
            document=hint["file_id"],
            filename=FINAL_HINT_FILENAME,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=hint_reply_markup,
        )
    else:
        await ctx.bot.send_photo(
            chat_id=chat_id,
            photo=hint["file_id"],
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=hint_reply_markup,
        )


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if (
        ctx.args
        and ctx.args[0] == "secure_migration"
        and not is_admin_panel_mode(ctx, update.effective_user.id)
    ):
        await handle_secure_migration_start(update, ctx)
        return
    if is_admin_panel_mode(ctx, update.effective_user.id):
        clear_admin_upload_state(ctx)
        await update.message.reply_text(
            build_admin_panel_text(),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    if not await ensure_user_subscribed(update, ctx):
        return

    await update.message.reply_text(
        msg.WELCOME,
        reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
        parse_mode=ParseMode.HTML,
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if is_admin_panel_mode(ctx, update.effective_user.id):
        await update.message.reply_text(
            msg.ADMIN_HELP,
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
    else:
        if not await ensure_user_subscribed(update, ctx):
            return
        await send_user_service_message(
            update,
            ctx,
            msg.HOW_IT_WORKS,
            reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
            parse_mode=ParseMode.HTML,
        )


async def handle_how_it_works(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    await send_user_service_message(
        update,
        ctx,
        msg.HOW_IT_WORKS,
        reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
        parse_mode=ParseMode.HTML,
    )


async def handle_ready_section(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    await track_user_trigger_message(update, ctx)
    await update.message.reply_text(
        "📂 Выберите сервер с готовыми подсказками.",
        reply_markup=ReplyKeyboardMarkup(
            [[msg.BTN_SERVER_YELLOW], [msg.BTN_BACK]],
            resize_keyboard=True,
        ),
    )


async def handle_favorites_section(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "favorites"
    ctx.user_data.pop("notification_settings_mode", None)
    await send_user_service_message(
        update,
        ctx,
        msg.FAVORITES_WELCOME,
        reply_markup=favorites_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_showcase_section(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "showcase"
    await send_user_service_message(
        update,
        ctx,
        msg.SHOWCASE_TEXT,
        reply_markup=ReplyKeyboardMarkup(
            [[msg.BTN_BACK]],
            resize_keyboard=True,
        ),
        parse_mode=ParseMode.HTML,
    )


async def handle_favorites_open(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return

    favorites = db.list_favorite_hints(update.effective_user.id)
    if not favorites:
        await send_user_service_message(
            update,
            ctx,
            msg.FAVORITES_EMPTY,
            reply_markup=favorites_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    keyboard_rows = []
    for item in favorites:
        keyboard_rows.append(
            [
                InlineKeyboardButton(
                    f"{item['server_key'].upper()} / {hint_display_label(item['org_key'])}",
                    callback_data=f"open_hint:{item['server_key']}:{item['org_key']}",
                )
            ]
        )
    await send_user_service_message(
        update,
        ctx,
        msg.FAVORITES_LIST_HEADER,
        reply_markup=InlineKeyboardMarkup(keyboard_rows),
        parse_mode=ParseMode.HTML,
    )


async def handle_favorites_notify(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "favorites"
    ctx.user_data["notification_settings_mode"] = True
    await send_user_service_message(
        update,
        ctx,
        msg.FAVORITES_NOTIFICATION_SETTINGS,
        reply_markup=notification_keyboard(update.effective_user.id),
        parse_mode=ParseMode.HTML,
    )


async def handle_private_section(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "combined"
    await send_user_service_message(
        update,
        ctx,
        msg.PRIVATE_WELCOME,
        reply_markup=private_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_ai_section(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "ai"
    has_access = db.has_ai_access(update.effective_user.id)
    await send_user_service_message(
        update,
        ctx,
        msg.AI_WELCOME,
        reply_markup=ai_keyboard(has_access=has_access),
        parse_mode=ParseMode.HTML,
    )


async def handle_ai_how(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "ai"
    await send_user_service_message(
        update,
        ctx,
        msg.AI_HOW_IT_WORKS,
        reply_markup=ai_keyboard(has_access=db.has_ai_access(update.effective_user.id)),
        parse_mode=ParseMode.HTML,
    )


async def handle_ai_send(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "ai"
    if db.has_ai_access(update.effective_user.id):
        await send_user_service_message(
            update,
            ctx,
            msg.AI_ALREADY_APPROVED,
            reply_markup=ai_keyboard(has_access=True),
            parse_mode=ParseMode.HTML,
        )
        return
    ctx.user_data["awaiting_ai_payment_screenshot"] = True
    await send_user_service_message(
        update,
        ctx,
        msg.AI_SEND_SCREENSHOT_HINT,
        reply_markup=ai_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_ai_status(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "ai"
    request = db.get_last_ai_request_by_user(update.effective_user.id)
    if db.has_ai_access(update.effective_user.id):
        text = msg.AI_STATUS_APPROVED
    elif not request:
        text = msg.AI_STATUS_NONE
    elif request["status"] == "pending":
        text = msg.AI_STATUS_PENDING
    elif request["status"] == "approved":
        text = msg.AI_STATUS_APPROVED
    else:
        reason = request.get("deny_reason") or "Причина не указана."
        text = msg.AI_ACCESS_DENIED.format(reason=reason)
    await send_user_service_message(
        update,
        ctx,
        text,
        reply_markup=ai_keyboard(has_access=db.has_ai_access(update.effective_user.id)),
        parse_mode=ParseMode.HTML,
    )


async def handle_ai_ask(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["user_menu_section"] = "ai"
    if not db.has_ai_access(update.effective_user.id):
        await send_user_service_message(
            update,
            ctx,
            msg.AI_NO_ACCESS,
            reply_markup=ai_keyboard(has_access=False),
            parse_mode=ParseMode.HTML,
        )
        return
    ctx.user_data["awaiting_ai_question"] = True
    await send_user_service_message(
        update,
        ctx,
        msg.AI_QUESTION_PROMPT,
        reply_markup=ai_keyboard(has_access=True),
        parse_mode=ParseMode.HTML,
    )


async def handle_private_how(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    await send_user_service_message(
        update,
        ctx,
        msg.PRIVATE_HOW_IT_WORKS,
        reply_markup=private_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_private_what(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    await send_user_service_message(
        update,
        ctx,
        msg.PRIVATE_WHAT_IS_INSIDE,
        reply_markup=private_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_private_demo(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return

    await track_user_trigger_message(update, ctx)
    await update.message.reply_text(
        msg.PRIVATE_DEMO_INTRO,
        reply_markup=private_keyboard(),
        parse_mode=ParseMode.HTML,
    )

    if not PRIVATE_DEMO_IMAGE_PATH.exists():
        await update.message.reply_text(
            msg.PRIVATE_DEMO_FALLBACK,
            reply_markup=private_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    with PRIVATE_DEMO_IMAGE_PATH.open("rb") as demo_file:
        await ctx.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=demo_file,
            caption="🖼 Демо-предпросмотр • сжатое фото",
            protect_content=True,
        )


async def handle_private_send(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    ctx.user_data["awaiting_private_payment_screenshot"] = True
    await send_user_service_message(
        update,
        ctx,
        msg.PRIVATE_SEND_SCREENSHOT_HINT,
        reply_markup=private_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_private_status(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    req = db.get_last_private_request_by_user(update.effective_user.id)
    if is_stateless_test_user(update.effective_user) and (
        not req or req["status"] in {"approved", "denied"}
    ):
        text = msg.PRIVATE_STATUS_NONE
    elif not req:
        text = msg.PRIVATE_STATUS_NONE
    elif req["status"] == "pending":
        text = msg.PRIVATE_STATUS_PENDING
    elif req["status"] == "approved":
        text = msg.PRIVATE_STATUS_APPROVED
    else:
        text = msg.PRIVATE_STATUS_DENIED

    await send_user_service_message(
        update,
        ctx,
        text,
        reply_markup=private_keyboard(),
    )


async def handle_custom_hint_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    clear_custom_order_state(ctx)
    ctx.user_data["user_menu_section"] = "combined"
    await send_user_service_message(
        update,
        ctx,
        msg.PRIVATE_WELCOME,
        reply_markup=custom_private_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_custom_order_start(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    clear_custom_order_state(ctx)
    ctx.user_data["user_menu_section"] = "combined"
    ctx.user_data["custom_order_mode"] = "pick_server"
    await send_user_service_message(
        update,
        ctx,
        msg.CUSTOM_HINT_INTRO + "\n\n" + msg.CUSTOM_HINT_PICK_SERVER,
        reply_markup=custom_order_server_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_server_yellow(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if (
        is_admin_panel_mode(ctx, update.effective_user.id)
        and ctx.user_data.get("admin_mode") in {"pick_server", "pick_status_server"}
    ):
        await handle_admin_text(update, ctx)
        return

    if not await ensure_user_subscribed(update, ctx):
        return

    if ctx.user_data.get("custom_order_mode") == "pick_server":
        ctx.user_data["custom_order_server"] = "YELLOW"
        ctx.user_data["custom_order_server_manual"] = False
        ctx.user_data["custom_order_mode"] = "pick_org"
        await send_user_service_message(
            update,
            ctx,
            msg.CUSTOM_HINT_PICK_ORG,
            reply_markup=custom_order_org_keyboard(),
        )
        return

    server = SERVERS[msg.BTN_SERVER_YELLOW]
    ctx.user_data["selected_server_key"] = server["key"]
    ctx.user_data["selected_server_label"] = server["label"]
    ctx.user_data.pop("selected_ready_org_base_key", None)
    ctx.user_data.pop("selected_ready_org_base_label", None)
    await send_user_service_message(
        update,
        ctx,
        msg.SERVER_SELECTED.format(server=server["label"]),
        reply_markup=org_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_back(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if is_admin_panel_mode(ctx, update.effective_user.id):
        clear_admin_upload_state(ctx)
        await update.message.reply_text(
            build_admin_panel_text(),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    if not await ensure_user_subscribed(update, ctx):
        return

    if ctx.user_data.pop("awaiting_hint_report_reason", False):
        await send_user_service_message(
            update,
            ctx,
            msg.MAIN_MENU_RETURN,
            reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
            parse_mode=ParseMode.HTML,
        )
        return

    if ctx.user_data.pop("notification_settings_mode", False):
        ctx.user_data["user_menu_section"] = "favorites"
        await send_user_service_message(
            update,
            ctx,
            msg.FAVORITES_WELCOME,
            reply_markup=favorites_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    custom_mode = ctx.user_data.get("custom_order_mode")
    if custom_mode:
        if custom_mode == "pick_server":
            clear_custom_order_state(ctx)
            await send_user_service_message(
                update,
                ctx,
                msg.CUSTOM_PRIVATE_WELCOME,
                reply_markup=custom_private_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return
        if custom_mode == "await_details":
            if ctx.user_data.get("custom_order_org_manual"):
                ctx.user_data["custom_order_mode"] = "await_other_org"
                await send_user_service_message(
                    update,
                    ctx,
                    msg.CUSTOM_HINT_ASK_OTHER_ORG,
                    reply_markup=ReplyKeyboardMarkup(
                        [[msg.BTN_BACK]],
                        resize_keyboard=True,
                    ),
                )
                return

            ctx.user_data["custom_order_mode"] = "pick_org"
            await send_user_service_message(
                update,
                ctx,
                msg.CUSTOM_HINT_PICK_ORG,
                reply_markup=custom_order_org_keyboard(),
            )
            return

        if custom_mode == "await_other_org":
            ctx.user_data["custom_order_mode"] = "pick_org"
            await send_user_service_message(
                update,
                ctx,
                msg.CUSTOM_HINT_PICK_ORG,
                reply_markup=custom_order_org_keyboard(),
            )
            return

        if custom_mode == "pick_org":
            if ctx.user_data.get("custom_order_server_manual"):
                ctx.user_data["custom_order_mode"] = "await_other_server"
                await send_user_service_message(
                    update,
                    ctx,
                    msg.CUSTOM_HINT_ASK_OTHER_SERVER,
                    reply_markup=ReplyKeyboardMarkup(
                        [[msg.BTN_BACK]],
                        resize_keyboard=True,
                    ),
                )
                return

            ctx.user_data["custom_order_mode"] = "pick_server"
            ctx.user_data.pop("custom_order_server", None)
            await send_user_service_message(
                update,
                ctx,
                msg.CUSTOM_HINT_INTRO + "\n\n" + msg.CUSTOM_HINT_PICK_SERVER,
                reply_markup=custom_order_server_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return

        if custom_mode == "await_other_server":
            ctx.user_data["custom_order_mode"] = "pick_server"
            ctx.user_data.pop("custom_order_server", None)
            ctx.user_data.pop("custom_order_server_manual", None)
            await send_user_service_message(
                update,
                ctx,
                msg.CUSTOM_HINT_INTRO + "\n\n" + msg.CUSTOM_HINT_PICK_SERVER,
                reply_markup=custom_order_server_keyboard(),
                parse_mode=ParseMode.HTML,
        )
        return

    if ctx.user_data.get("user_menu_section") in {"favorites", "showcase"}:
        ctx.user_data.pop("user_menu_section", None)
        await send_user_service_message(
            update,
            ctx,
            msg.MAIN_MENU_RETURN,
            reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
            parse_mode=ParseMode.HTML,
        )
        return

    if ctx.user_data.get("user_menu_section") == "combined":
        ctx.user_data.pop("user_menu_section", None)
        await send_user_service_message(
            update,
            ctx,
            msg.MAIN_MENU_RETURN,
            reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
            parse_mode=ParseMode.HTML,
        )
        return

    if ctx.user_data.get("selected_server_key"):
        if ctx.user_data.pop("selected_ready_org_base_key", None):
            ctx.user_data.pop("selected_ready_org_base_label", None)
            await send_user_service_message(
                update,
                ctx,
                msg.SERVER_SELECTED.format(server=ctx.user_data.get("selected_server_label", "")),
                reply_markup=org_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return
        ctx.user_data.pop("selected_server_key", None)
        ctx.user_data.pop("selected_server_label", None)
        await send_user_service_message(
            update,
            ctx,
            "Выберите сервер с готовыми подсказками.",
            reply_markup=ReplyKeyboardMarkup(
                [[msg.BTN_SERVER_YELLOW], [msg.BTN_BACK]],
                resize_keyboard=True,
            ),
        )
        return

    clear_custom_order_state(ctx)
    await send_user_service_message(
        update,
        ctx,
        msg.MAIN_MENU_RETURN,
        reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
        parse_mode=ParseMode.HTML,
    )


async def handle_org_button(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if is_admin_panel_mode(ctx, update.effective_user.id):
        handled_admin_state = await handle_admin_text(update, ctx)
        if handled_admin_state:
            return

    if not await ensure_user_subscribed(update, ctx):
        return

    if ctx.user_data.get("notification_settings_mode"):
        normalized = normalize_notification_org_text(update.message.text)
        organization = ORGANIZATIONS.get(normalized)
        if organization:
            enabled = not db.is_org_notification_enabled(
                update.effective_user.id,
                "yellow",
                organization["key"],
            )
            db.set_org_notification_enabled(
                update.effective_user.id,
                "yellow",
                organization["key"],
                enabled,
            )
            await send_user_service_message(
                update,
                ctx,
                msg.FAVORITES_NOTIFICATION_SAVED + "\n\n" + msg.FAVORITES_NOTIFICATION_SETTINGS,
                reply_markup=notification_keyboard(update.effective_user.id),
                parse_mode=ParseMode.HTML,
            )
            return

    if ctx.user_data.get("custom_order_mode") == "pick_org":
        org = get_organization_from_button_text(update.message.text)
        if not org:
            await update.message.reply_text(
                msg.CUSTOM_HINT_PICK_ORG,
                reply_markup=custom_order_org_keyboard(),
            )
            return
        ctx.user_data["custom_order_org"] = org["label"]
        ctx.user_data["custom_order_org_manual"] = False
        ctx.user_data["custom_order_mode"] = "await_details"
        await update.message.reply_text(
            msg.CUSTOM_HINT_ASK_DETAILS,
            reply_markup=ReplyKeyboardMarkup(
                [[msg.BTN_BACK]],
                resize_keyboard=True,
            ),
        )
        return

    selected_server_key = ctx.user_data.get("selected_server_key")
    selected_server_label = ctx.user_data.get("selected_server_label")
    if not selected_server_key or not selected_server_label:
        await update.message.reply_text(
            "Сначала выберите сервер.",
            reply_markup=main_keyboard(),
        )
        return

    org = get_organization_from_button_text(update.message.text)
    if not org:
        await update.message.reply_text(
            "Сначала выберите организацию кнопкой ниже.",
            reply_markup=org_keyboard(),
        )
        return

    ctx.user_data["selected_ready_org_base_key"] = org["key"]
    ctx.user_data["selected_ready_org_base_label"] = org["label"]
    await send_user_service_message(
        update,
        ctx,
        msg.MVD_BG_PICK,
        reply_markup=mvd_background_keyboard(),
    )


async def handle_mvd_background_choice(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if (
        is_admin_panel_mode(ctx, update.effective_user.id)
        and ctx.user_data.get("admin_mode") in {"pick_bg_variant", "pick_status_bg_variant"}
    ):
        await handle_admin_text(update, ctx)
        return

    if not await ensure_user_subscribed(update, ctx):
        return

    selected_server_key = ctx.user_data.get("selected_server_key")
    selected_server_label = ctx.user_data.get("selected_server_label")
    if not selected_server_key or not selected_server_label:
        await update.message.reply_text(
            "Сначала выберите сервер.",
            reply_markup=main_keyboard(),
        )
        return

    background = get_background_variant(update.message.text)
    base_org_key = ctx.user_data.get("selected_ready_org_base_key")
    base_org_label = ctx.user_data.get("selected_ready_org_base_label")
    if not background:
        await update.message.reply_text(
            msg.MVD_BG_PICK,
            reply_markup=mvd_background_keyboard(),
        )
        return
    if not base_org_key or not base_org_label:
        await update.message.reply_text(
            msg.SERVER_SELECTED.format(server=selected_server_label),
            reply_markup=org_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    await send_hint(
        update,
        ctx,
        selected_server_key,
        selected_server_label,
        build_variant_key(base_org_key, background["suffix"]),
        build_variant_label(base_org_label, background["label"]),
    )


async def handle_server_other(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    if ctx.user_data.get("custom_order_mode") != "pick_server":
        await update.message.reply_text(
            msg.UNKNOWN_TEXT,
            reply_markup=main_keyboard(),
        )
        return

    ctx.user_data["custom_order_mode"] = "await_other_server"
    await update.message.reply_text(
        msg.CUSTOM_HINT_ASK_OTHER_SERVER,
        reply_markup=ReplyKeyboardMarkup(
            [[msg.BTN_BACK]],
            resize_keyboard=True,
        ),
    )


async def handle_org_other(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not await ensure_user_subscribed(update, ctx):
        return
    if ctx.user_data.get("custom_order_mode") != "pick_org":
        await update.message.reply_text(
            msg.UNKNOWN_TEXT,
            reply_markup=main_keyboard(),
        )
        return

    ctx.user_data["custom_order_mode"] = "await_other_org"
    await update.message.reply_text(
        msg.CUSTOM_HINT_ASK_OTHER_ORG,
        reply_markup=ReplyKeyboardMarkup(
            [[msg.BTN_BACK]],
            resize_keyboard=True,
        ),
    )


async def handle_contact_admin_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        if not await ensure_user_subscribed(update, ctx):
            return
    ctx.user_data["awaiting_admin_message"] = True
    await update.message.reply_text(
        msg.CONTACT_ADMIN_PROMPT,
        reply_markup=(
            admin_keyboard()
            if is_admin_panel_mode(ctx, update.effective_user.id)
            else main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id))
        ),
        parse_mode=ParseMode.HTML,
    )


async def handle_admin_broadcast_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    ctx.user_data["admin_mode"] = "await_broadcast_text"
    await update.message.reply_text(
        msg.ADMIN_BROADCAST_PROMPT,
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_admin_app_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return
    clear_admin_upload_state(ctx)
    await update.message.reply_text(
        app_file_info_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=admin_app_keyboard(),
        disable_web_page_preview=True,
    )


async def handle_admin_private_migration_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return
    clear_admin_upload_state(ctx)
    ctx.user_data["admin_mode"] = "await_manual_access_username"
    await update.message.reply_text(
        "Введите Telegram username пользователя, для которого нужно создать ключ.\n\n"
        "Пример: <code>@username</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=admin_keyboard(),
    )


async def handle_admin_blacklist_add_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    ctx.user_data["admin_mode"] = "await_blacklist_add"
    await update.message.reply_text(
        msg.ADMIN_BLACKLIST_ADD_PROMPT,
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_admin_blacklist_remove_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    ctx.user_data["admin_mode"] = "await_blacklist_remove"
    await update.message.reply_text(
        msg.ADMIN_BLACKLIST_REMOVE_PROMPT,
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_admin_blacklist_list_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    users = db.list_blacklisted_users()
    if not users:
        await update.message.reply_text(
            msg.ADMIN_BLACKLIST_LIST_EMPTY,
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    text = msg.ADMIN_BLACKLIST_LIST_HEADER + "".join(
        msg.ADMIN_BLACKLIST_LIST_ITEM.format(
            username=user["username"] or "нет_тега",
            user_id=user["user_id"],
            added_at=user["added_at"],
        )
        for user in users
    )
    await update.message.reply_text(
        text,
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_switch_to_user_menu(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin(update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    ctx.user_data["admin_interface_mode"] = "user"
    await update.message.reply_text(
        msg.ADMIN_SWITCHED_TO_USER,
        reply_markup=main_keyboard(include_admin_switch=True),
        parse_mode=ParseMode.HTML,
    )


async def handle_switch_to_admin_menu(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin(update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    ctx.user_data["admin_interface_mode"] = "admin"
    pending = db.count_admin_notifications()
    text = msg.ADMIN_SWITCHED_TO_ADMIN + "\n\n" + build_admin_panel_text()
    if pending:
        text += "\n\n" + msg.ADMIN_QUEUED_NOTIFICATIONS.format(count=pending)
    else:
        text += "\n\n" + msg.ADMIN_NO_QUEUED_NOTIFICATIONS
    await update.message.reply_text(
        text,
        reply_markup=admin_keyboard(include_show_notifications=pending > 0),
        parse_mode=ParseMode.HTML,
    )


async def handle_show_admin_notifications(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    shown = await flush_admin_notifications(ctx)
    await update.message.reply_text(
        (
            f"📥 Показано отложенных уведомлений: <b>{shown}</b>."
            if shown
            else msg.ADMIN_NO_QUEUED_NOTIFICATIONS
        ),
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_admin_update_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    ctx.user_data["admin_mode"] = "pick_server"
    await update.message.reply_text(
        msg.ADMIN_PICK_SERVER,
        reply_markup=admin_server_keyboard(),
    )


async def handle_admin_set_status_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    ctx.user_data["admin_mode"] = "pick_status_server"
    await update.message.reply_text(
        msg.ADMIN_PICK_SERVER,
        reply_markup=admin_server_keyboard(),
    )


async def handle_admin_list_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    hints = [
        hint
        for hint in db.list_hints()
        if hint["org_key"].endswith("_transparent") or hint["org_key"].endswith("_black")
    ]
    if not hints:
        await update.message.reply_text(
            msg.ADMIN_LIST_EMPTY,
            reply_markup=admin_keyboard(),
        )
        return

    server_labels = {data["key"]: data["label"] for data in SERVERS.values()}
    org_labels = {data["key"]: data["label"] for data in ORGANIZATIONS.values()}
    for org in ORGANIZATIONS.values():
        for background in BACKGROUND_VARIANTS.values():
            org_labels[build_variant_key(org["key"], background["suffix"])] = build_variant_label(
                org["label"],
                background["label"],
            )

    text = msg.ADMIN_LIST_HEADER
    for hint in hints:
        text += msg.ADMIN_LIST_ITEM.format(
            server=server_labels.get(hint["server_key"], hint["server_key"]),
            organization=org_labels.get(hint["org_key"], hint["org_key"]),
            status_icon=status_icon(hint["status"]),
            download_count=hint.get("download_count", 0),
            report_count=hint["report_count"],
            updated_at=format_short_datetime(hint["updated_at"]),
        )

    await update.message.reply_text(
        text,
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_admin_stats_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    stats = db.get_user_stats()
    await update.message.reply_text(
        msg.ADMIN_STATS_HEADER + msg.ADMIN_STATS_BODY.format(**stats),
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_admin_custom_orders_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    orders = db.list_admin_visible_custom_orders()
    if not orders:
        await update.message.reply_text(
            msg.ADMIN_CUSTOM_ORDERS_EMPTY,
            reply_markup=admin_keyboard(),
        )
        return

    await update.message.reply_text(
        msg.ADMIN_CUSTOM_ORDERS_HEADER,
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )
    for order in orders:
        await update.message.reply_text(
            msg.ADMIN_CUSTOM_ORDER_CARD.format(
                order_id=order["id"],
                name=f"{order['first_name']} {order['last_name']}".strip() or "Без имени",
                username=order["username"] or "нет",
                user_id=order["user_id"],
                server=order["requested_server"],
                organization=order["requested_org"],
                status=order_status_label(order["status"]),
                remaining=remaining_order_time(order),
                details=order["details"],
            ),
            reply_markup=(
                admin_order_delivery_keyboard(order["id"])
                if order["status"] == "in_progress"
                else admin_order_delete_keyboard(order["id"])
            ),
            parse_mode=ParseMode.HTML,
        )


async def handle_reviews_btn(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    admin = is_admin_panel_mode(ctx, update.effective_user.id)
    if not admin:
        if not await ensure_user_subscribed(update, ctx):
            return
    reviews = db.list_completed_reviews()
    keyboard = (
        admin_keyboard()
        if admin
        else main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id))
    )
    if not reviews:
        if admin:
            await update.message.reply_text(
                msg.REVIEW_LIST_EMPTY,
                reply_markup=keyboard,
            )
        else:
            await send_user_service_message(
                update,
                ctx,
                msg.REVIEW_LIST_EMPTY,
                reply_markup=keyboard,
            )
        return

    text = msg.REVIEW_LIST_HEADER
    for review in reviews:
        tag = (
            f"@{review['username']}"
            if review.get("username")
            else f"{review['first_name']} {review['last_name']}".strip() or "Без имени"
        )
        text += (
            msg.REVIEW_LIST_ITEM.format(
                stars=review_stars(review["review_rating"]),
                rating=review["review_rating"],
                tag=tag,
                comment=review["review_comment"] or "Без комментария",
                server=review["requested_server"],
                organization=review["requested_org"],
            )
            + "\n"
        )
    if admin:
        await update.message.reply_text(
            text,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
        )
    else:
        await send_user_service_message(
            update,
            ctx,
            text,
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
        )


async def handle_admin_cancel(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_admin_panel_mode(ctx, update.effective_user.id):
        return

    clear_admin_upload_state(ctx)
    await update.message.reply_text(
        msg.ADMIN_CANCELLED,
        reply_markup=admin_keyboard(),
    )


async def handle_admin_text(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> bool:
    admin_mode = ctx.user_data.get("admin_mode")
    text = update.message.text

    if admin_mode in {
        "await_manual_access_username",
        "await_private_migration_confirmation",
        "await_private_migration_user_id",
    } and not is_admin_panel_mode(ctx, update.effective_user.id):
        clear_admin_upload_state(ctx)
        return False

    if admin_mode == "await_manual_access_username":
        normalized_username = normalize_admin_entered_username(text)
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", normalized_username):
            await update.message.reply_text(
                "Укажите Telegram username в формате <b>@username</b>.\n\n"
                "Username должен быть без пробелов, от 5 до 32 символов.",
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return True
        install_code = create_manual_access_key_for_username(normalized_username)
        if not install_code:
            clear_admin_upload_state(ctx)
            await update.message.reply_text(
                "Не удалось создать уникальный ключ. Попробуйте ещё раз.",
                reply_markup=admin_keyboard(),
            )
            return True
        clear_admin_upload_state(ctx)
        await update.message.reply_text(
            build_manual_access_key_message(normalized_username, install_code),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return True

    if admin_mode == "await_private_migration_confirmation":
        if text.strip() != "ОТКЛЮЧИТЬ СТАРЫЕ КЛЮЧИ":
            await update.message.reply_text(
                "Фраза не совпала. Миграция не запущена. Повторите точную фразу "
                "или нажмите «Назад».",
                reply_markup=admin_keyboard(),
            )
            return True
        try:
            result = db.revoke_private_install_keys_for_migration(
                initiated_by=update.effective_user.id
            )
        except Exception:
            logger.exception("Private installer migration failed")
            clear_admin_upload_state(ctx)
            await update.message.reply_text(
                "Миграция не выполнена из-за ошибки базы данных. Старые ключи не следует "
                "считать отключёнными. Проверьте журнал сервиса.",
                reply_markup=admin_keyboard(),
            )
            return True
        clear_admin_upload_state(ctx)
        await update.message.reply_text(
            "<b>Миграция выполнена.</b>\n\n"
            f"Отозвано ключей: <b>{result['revoked_count']}</b>\n"
            f"Новое поколение: <b>{result['to_generation']}</b>\n"
            f"Резервная копия: <code>{html.escape(result['backup_path'])}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=private_migration_admin_keyboard(),
        )
        return True

    if admin_mode == "await_private_migration_user_id":
        try:
            target_user_id = int(text.strip())
        except ValueError:
            await update.message.reply_text(
                "Нужен числовой Telegram ID пользователя.",
                reply_markup=admin_keyboard(),
            )
            return True
        migration = db.get_private_install_migration_status()
        if not migration["migration_ready"]:
            clear_admin_upload_state(ctx)
            await update.message.reply_text(
                "Сначала выполните отзыв старых ключей.",
                reply_markup=admin_keyboard(),
            )
            return True
        if not await is_user_in_private_channel(target_user_id, ctx):
            clear_admin_upload_state(ctx)
            await update.message.reply_text(
                "Пользователь не найден в приватном канале или бот не может проверить его статус.",
                reply_markup=admin_keyboard(),
            )
            return True
        code_row = get_or_create_secure_install_code(target_user_id)
        if not code_row:
            clear_admin_upload_state(ctx)
            await update.message.reply_text(
                "У пользователя нет ранее одобренного приватного доступа.",
                reply_markup=admin_keyboard(),
            )
            return True
        clear_admin_upload_state(ctx)
        try:
            await send_secure_installer_access(ctx, target_user_id, code_row["code"])
        except Exception:
            logger.exception("Failed to resend secure installer access")
            await update.message.reply_text(
                "Не удалось отправить сообщение. Пользователь должен сначала открыть бота.",
                reply_markup=admin_keyboard(),
            )
            return True
        delivery = db.get_private_install_delivery_status(target_user_id)
        await update.message.reply_text(
            f"Приложение и ключ отправлены пользователю {target_user_id}. "
            f"Активированных устройств: {delivery['device_count'] if delivery else 0}.",
            reply_markup=admin_keyboard(),
        )
        return True

    if admin_mode == "await_custom_price":
        order_id = ctx.user_data.get("admin_price_order_id")
        if not order_id:
            clear_admin_upload_state(ctx)
            return True

        price_text = normalize_price_input(text)
        changed = db.set_custom_order_price(order_id, price_text)
        order = db.get_custom_order(order_id)
        clear_admin_upload_state(ctx)
        if not changed or not order:
            await update.message.reply_text(
                "Не удалось отправить цену. Попробуйте еще раз.",
                reply_markup=admin_keyboard(),
            )
            return True

        await ctx.bot.send_message(
            chat_id=order["user_id"],
            text=msg.USER_PRICE_OFFER.format(order_id=order_id, price=price_text),
            parse_mode=ParseMode.HTML,
            reply_markup=user_price_decision_keyboard(order_id),
        )
        await update.message.reply_text(
            f"Цена по заявке #{order_id} отправлена пользователю.",
            reply_markup=admin_keyboard(),
        )
        return True

    if admin_mode == "await_broadcast_text":
        if ctx.application.bot_data.get("broadcast_task"):
            await update.message.reply_text(
                msg.ADMIN_BROADCAST_ALREADY_RUNNING,
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return True

        clear_admin_upload_state(ctx)
        formatted_text = msg.USER_BROADCAST_TEMPLATE.format(message=text)
        task = asyncio.create_task(
            run_broadcast_job(
                ctx.application,
                update.effective_chat.id,
                formatted_text,
            )
        )
        ctx.application.bot_data["broadcast_task"] = task
        await update.message.reply_text(
            msg.ADMIN_BROADCAST_STARTED,
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return True

    if admin_mode in {"await_blacklist_add", "await_blacklist_remove"}:
        username = text.strip()
        if not username.startswith("@") or len(username) < 2:
            await update.message.reply_text(
                msg.ADMIN_BLACKLIST_INVALID,
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return True

        normalized = username.lstrip("@")
        if admin_mode == "await_blacklist_add":
            user_row = db.find_user_by_username(normalized)
            clear_admin_upload_state(ctx)
            if not user_row:
                await update.message.reply_text(
                    msg.ADMIN_BLACKLIST_USER_NOT_FOUND.format(username=normalized),
                    reply_markup=admin_keyboard(),
                    parse_mode=ParseMode.HTML,
                )
                return True

            if db.is_user_blacklisted(user_row["user_id"]):
                await update.message.reply_text(
                    msg.ADMIN_BLACKLIST_ALREADY_ADDED.format(username=user_row["username"] or normalized),
                    reply_markup=admin_keyboard(),
                    parse_mode=ParseMode.HTML,
                )
                return True

            db.add_user_to_blacklist(
                user_row["user_id"],
                user_row.get("username", ""),
                user_row.get("first_name", ""),
                user_row.get("last_name", ""),
            )
            try:
                await ctx.bot.send_message(
                    chat_id=user_row["user_id"],
                    text=msg.USER_BLACKLIST_ADDED,
                    parse_mode=ParseMode.HTML,
                    reply_markup=ReplyKeyboardRemove(),
                )
            except Exception:
                pass
            await update.message.reply_text(
                msg.ADMIN_BLACKLIST_ADDED.format(username=user_row["username"] or normalized),
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return True

        blacklisted_row = db.find_blacklisted_user_by_username(normalized)
        clear_admin_upload_state(ctx)
        if not blacklisted_row:
            await update.message.reply_text(
                msg.ADMIN_BLACKLIST_NOT_FOUND.format(username=normalized),
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return True

        db.remove_user_from_blacklist(blacklisted_row["user_id"])
        try:
            await ctx.bot.send_message(
                chat_id=blacklisted_row["user_id"],
                text=msg.USER_BLACKLIST_REMOVED,
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
        except Exception:
            pass
        await update.message.reply_text(
            msg.ADMIN_BLACKLIST_REMOVED.format(username=blacklisted_row["username"] or normalized),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return True

    if admin_mode == "await_private_deny_reason":
        request_id = ctx.user_data.get("admin_private_deny_request_id")
        if not request_id:
            clear_admin_upload_state(ctx)
            return True

        reason_text = text.strip()
        if len(reason_text) < 6:
            await update.message.reply_text(
                msg.ADMIN_PRIVATE_DENY_REASON_TOO_SHORT,
                reply_markup=admin_keyboard(),
            )
            return True

        private_request = db.get_private_request_by_id(request_id)
        clear_admin_upload_state(ctx)
        if not private_request:
            await update.message.reply_text(
                "Заявка не найдена.",
                reply_markup=admin_keyboard(),
            )
            return True

        changed = db.deny_private_request(request_id, reason_text)
        if not changed:
            await update.message.reply_text(
                "Не удалось отклонить заявку. Возможно, она уже обработана.",
                reply_markup=admin_keyboard(),
            )
            return True

        user_name = (
            f"{private_request['first_name']} {private_request['last_name']}".strip()
            or "Без имени"
        )
        await ctx.bot.send_message(
            chat_id=private_request["user_id"],
            text=msg.PRIVATE_DENIED_USER.format(reason=reason_text),
            parse_mode=ParseMode.HTML,
        )
        await update.message.reply_text(
            msg.ADMIN_PRIVATE_DENIED.format(
                request_id=request_id,
                name=user_name,
            ),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return True

    if admin_mode == "await_ai_deny_reason":
        request_id = ctx.user_data.get("admin_ai_deny_request_id")
        if not request_id:
            clear_admin_upload_state(ctx)
            return True

        reason_text = text.strip()
        if len(reason_text) < 6:
            await update.message.reply_text(
                msg.ADMIN_AI_DENY_REASON_TOO_SHORT,
                reply_markup=admin_keyboard(),
            )
            return True

        ai_request = db.get_ai_request_by_id(request_id)
        clear_admin_upload_state(ctx)
        if not ai_request:
            await update.message.reply_text(
                "Заявка не найдена.",
                reply_markup=admin_keyboard(),
            )
            return True

        changed = db.deny_ai_request(request_id, reason_text)
        if not changed:
            await update.message.reply_text(
                "Не удалось отклонить заявку. Возможно, она уже обработана.",
                reply_markup=admin_keyboard(),
            )
            return True

        user_name = (
            f"{ai_request['first_name']} {ai_request['last_name']}".strip()
            or "Без имени"
        )
        await ctx.bot.send_message(
            chat_id=ai_request["user_id"],
            text=msg.AI_ACCESS_DENIED.format(reason=reason_text),
            parse_mode=ParseMode.HTML,
        )
        await update.message.reply_text(
            msg.ADMIN_AI_DENIED.format(request_id=request_id, name=user_name),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return True

    if not admin_mode:
        return False

    if admin_mode == "pick_server":
        server = SERVERS.get(text)
        if not server:
            await update.message.reply_text(
                msg.ADMIN_PICK_SERVER,
                reply_markup=admin_server_keyboard(),
            )
            return True

        ctx.user_data["admin_mode"] = "pick_org"
        ctx.user_data["admin_server_key"] = server["key"]
        ctx.user_data["admin_server_label"] = server["label"]
        await update.message.reply_text(
            msg.ADMIN_PICK_ORG,
            reply_markup=admin_org_keyboard(),
        )
        return True

    if admin_mode == "pick_status_server":
        server = SERVERS.get(text)
        if not server:
            await update.message.reply_text(
                msg.ADMIN_PICK_SERVER,
                reply_markup=admin_server_keyboard(),
            )
            return True

        ctx.user_data["admin_mode"] = "pick_status_org"
        ctx.user_data["admin_server_key"] = server["key"]
        ctx.user_data["admin_server_label"] = server["label"]
        await update.message.reply_text(
            msg.ADMIN_PICK_ORG,
            reply_markup=admin_org_keyboard(),
        )
        return True

    if admin_mode == "pick_org":
        organization = get_organization_from_button_text(text)
        if not organization:
            await update.message.reply_text(
                msg.ADMIN_PICK_ORG,
                reply_markup=admin_org_keyboard(),
            )
            return True

        ctx.user_data["admin_mode"] = "pick_bg_variant"
        ctx.user_data["admin_base_org_key"] = organization["key"]
        ctx.user_data["admin_base_org_label"] = organization["label"]
        ctx.user_data["admin_org_label"] = organization["label"]
        await update.message.reply_text(
            msg.MVD_BG_PICK,
            reply_markup=mvd_background_keyboard(msg.BTN_ADMIN_CANCEL, include_both=True),
        )
        return True

    if admin_mode == "pick_status_org":
        organization = get_organization_from_button_text(text)
        if not organization:
            await update.message.reply_text(
                msg.ADMIN_PICK_ORG,
                reply_markup=admin_org_keyboard(),
            )
            return True

        ctx.user_data["admin_mode"] = "pick_status_bg_variant"
        ctx.user_data["admin_base_org_key"] = organization["key"]
        ctx.user_data["admin_base_org_label"] = organization["label"]
        ctx.user_data["admin_org_label"] = organization["label"]
        await update.message.reply_text(
            msg.MVD_BG_PICK,
            reply_markup=mvd_background_keyboard(msg.BTN_ADMIN_CANCEL, include_both=True),
        )
        return True

    if admin_mode == "pick_bg_variant":
        if text == msg.BTN_MVD_BG_BOTH:
            base_org_key = ctx.user_data.get("admin_base_org_key")
            base_org_label = ctx.user_data.get("admin_org_label")
            ctx.user_data["admin_mode"] = "await_upload_pair"
            ctx.user_data["admin_pair_base_org_key"] = base_org_key
            ctx.user_data["admin_pair_base_org_label"] = base_org_label
            ctx.user_data["pending_hint_pair_files"] = {}
            await update.message.reply_text(
                "Отправьте две PNG-версии подсказки как документы.\n\n"
                "Бот определяет версию по имени файла:\n"
                "• <code>название подсказки прозрачный фон.png</code>\n"
                "• <code>название подсказки черный фон.png</code>\n\n"
                "Также подходят слова <code>чёрный фон</code>, <code>black</code>, <code>transparent</code>, <code>прозрачный</code>.\n"
                "Если имя не распознано, бот попросит выбрать версию вручную.",
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return True
        background = get_background_variant(text)
        if not background:
            await update.message.reply_text(
                msg.MVD_BG_PICK,
                reply_markup=mvd_background_keyboard(msg.BTN_ADMIN_CANCEL, include_both=True),
            )
            return True

        base_org_key = ctx.user_data.get("admin_base_org_key")
        base_org_label = ctx.user_data.get("admin_org_label")
        ctx.user_data["admin_mode"] = "await_upload"
        ctx.user_data["admin_org_key"] = build_variant_key(base_org_key, background["suffix"])
        ctx.user_data["admin_org_label"] = build_variant_label(base_org_label, background["label"])
        await update.message.reply_text(
            msg.ADMIN_SEND_PNG.format(
                server=ctx.user_data["admin_server_label"],
                organization=ctx.user_data["admin_org_label"],
            ),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return True

    if admin_mode == "pick_status_bg_variant":
        if text == msg.BTN_MVD_BG_BOTH:
            base_org_key = ctx.user_data.get("admin_base_org_key")
            base_org_label = ctx.user_data.get("admin_org_label")
            ctx.user_data["admin_mode"] = "pick_status_value"
            ctx.user_data["admin_org_keys"] = [
                build_variant_key(base_org_key, variant["suffix"])
                for variant in BACKGROUND_VARIANTS.values()
            ]
            ctx.user_data["admin_org_label"] = f"{base_org_label} / обе версии"
            await update.message.reply_text(
                msg.ADMIN_PICK_STATUS,
                reply_markup=admin_status_keyboard(),
            )
            return True
        background = get_background_variant(text)
        if not background:
            await update.message.reply_text(
                msg.MVD_BG_PICK,
                reply_markup=mvd_background_keyboard(msg.BTN_ADMIN_CANCEL, include_both=True),
            )
            return True

        base_org_key = ctx.user_data.get("admin_base_org_key")
        base_org_label = ctx.user_data.get("admin_org_label")
        ctx.user_data["admin_mode"] = "pick_status_value"
        ctx.user_data["admin_org_key"] = build_variant_key(base_org_key, background["suffix"])
        ctx.user_data["admin_org_label"] = build_variant_label(base_org_label, background["label"])
        await update.message.reply_text(
            msg.ADMIN_PICK_STATUS,
            reply_markup=admin_status_keyboard(),
        )
        return True

    if admin_mode == "pick_status_value":
        status = STATUS_BUTTONS.get(text)
        if not status:
            await update.message.reply_text(
                msg.ADMIN_PICK_STATUS,
                reply_markup=admin_status_keyboard(),
            )
            return True

        org_keys = ctx.user_data.get("admin_org_keys") or [ctx.user_data["admin_org_key"]]
        changed = all(
            db.set_hint_status(ctx.user_data["admin_server_key"], org_key, status)
            for org_key in org_keys
        )
        if not changed:
            clear_admin_upload_state(ctx)
            await update.message.reply_text(
                msg.ADMIN_STATUS_SET_FAILED,
                reply_markup=admin_keyboard(),
            )
            return True

        server_label = ctx.user_data["admin_server_label"]
        org_label = ctx.user_data["admin_org_label"]
        clear_admin_upload_state(ctx)
        await update.message.reply_text(
            msg.ADMIN_STATUS_SET.format(
                server=server_label,
                organization=org_label,
                status=status_label(status),
            ),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return True

    return False


async def handle_custom_order_text(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> bool:
    if not await ensure_user_subscribed(update, ctx):
        return True

    mode = ctx.user_data.get("custom_order_mode")
    if not mode:
        return False

    text = update.message.text

    if mode == "await_other_server":
        ctx.user_data["custom_order_server"] = text
        ctx.user_data["custom_order_server_manual"] = True
        ctx.user_data["custom_order_mode"] = "pick_org"
        await update.message.reply_text(
            msg.CUSTOM_HINT_PICK_ORG,
            reply_markup=custom_order_org_keyboard(),
        )
        return True

    if mode == "await_other_org":
        ctx.user_data["custom_order_org"] = text
        ctx.user_data["custom_order_org_manual"] = True
        ctx.user_data["custom_order_mode"] = "await_details"
        await update.message.reply_text(
            msg.CUSTOM_HINT_ASK_DETAILS,
            reply_markup=ReplyKeyboardMarkup(
                [[msg.BTN_BACK]],
                resize_keyboard=True,
            ),
        )
        return True

    if mode == "await_details":
        user = update.effective_user
        order_id = db.create_custom_order(
            user_id=user.id,
            username=user.username or "",
            first_name=user.first_name or "",
            last_name=user.last_name or "",
            requested_server=ctx.user_data.get("custom_order_server", ""),
            requested_org=ctx.user_data.get("custom_order_org", ""),
            details=text,
        )
        if ctx.user_data.get("admin_interface_mode") == "user":
            db.queue_admin_notification(kind="custom_order_card", ref_id=order_id)
            db.set_custom_order_admin_msg_id(order_id, 0)
        else:
            admin_message = await ctx.bot.send_message(
                chat_id=ADMIN_ID,
                text=msg.CUSTOM_ORDER_ADMIN_CARD.format(
                    order_id=order_id,
                    name=user_display_name(user),
                    user_id=user.id,
                    username=user.username or "???",
                    server=ctx.user_data.get("custom_order_server", ""),
                    organization=ctx.user_data.get("custom_order_org", ""),
                    details=text,
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_order_review_keyboard(order_id),
            )
            db.set_custom_order_admin_msg_id(order_id, admin_message.message_id)
        clear_custom_order_state(ctx)
        await update.message.reply_text(
            msg.CUSTOM_HINT_SUBMITTED,
            reply_markup=main_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return True

    return False


def extract_media_from_message(message) -> tuple[str | None, str | None]:
    if message.document and message.document.mime_type == "image/png":
        return message.document.file_id, "document"
    if message.photo:
        return message.photo[-1].file_id, "photo"
    return None, None


async def send_photo_as_admin_contact(
    ctx: ContextTypes.DEFAULT_TYPE,
    user,
    chat_id: int,
    file_id: str,
    media_kind: str,
    caption: str = "",
) -> None:
    message_text = caption.strip() or "Пользователь отправил фото без текста."
    await ctx.bot.send_message(
        chat_id=ADMIN_ID,
        text=msg.ADMIN_CONTACT_MESSAGE.format(
            name=user_display_name(user),
            user_id=user.id,
            username=user.username or "нет",
            message=html.escape(message_text),
        ),
        parse_mode=ParseMode.HTML,
    )
    if media_kind == "document":
        await ctx.bot.send_document(chat_id=ADMIN_ID, document=file_id)
    else:
        await ctx.bot.send_photo(chat_id=ADMIN_ID, photo=file_id)
    await ctx.bot.send_message(
        chat_id=chat_id,
        text=msg.CONTACT_ADMIN_SENT,
        reply_markup=main_keyboard(is_admin_in_user_mode(ctx, user.id)),
        parse_mode=ParseMode.HTML,
    )


async def process_private_payment_screenshot(
    ctx: ContextTypes.DEFAULT_TYPE,
    user,
    chat_id: int,
    file_id: str,
    media_kind: str,
) -> None:
    if db.get_pending_private_request_by_user(user.id):
        await ctx.bot.send_message(
            chat_id=chat_id,
            text=msg.PRIVATE_ALREADY_PENDING,
            reply_markup=private_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    if not is_stateless_test_user(user) and db.get_last_approved_private_request(user.id):
        await ctx.bot.send_message(
            chat_id=chat_id,
            text=msg.PRIVATE_ALREADY_APPROVED,
            reply_markup=private_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    request_id = db.create_private_request(
        user_id=user.id,
        username=user.username or "",
        first_name=user.first_name or "",
        last_name=user.last_name or "",
        file_id=file_id,
    )
    await ctx.bot.send_message(
        chat_id=chat_id,
        text=msg.PRIVATE_SCREENSHOT_RECEIVED,
        reply_markup=private_keyboard(),
        parse_mode=ParseMode.HTML,
    )
    now_str = datetime.utcnow().strftime("%d.%m.%Y %H:%M UTC")
    if ctx.user_data.get("admin_interface_mode") == "user":
        db.queue_admin_notification(kind="private_request_card", ref_id=request_id)
        db.queue_admin_notification(kind=media_kind, file_id=file_id)
        db.set_private_request_admin_msg_id(request_id, 0)
    else:
        admin_message = await ctx.bot.send_message(
            chat_id=ADMIN_ID,
            text=msg.ADMIN_PRIVATE_NEW_REQUEST.format(
                request_id=request_id,
                name=user_display_name(user),
                user_id=user.id,
                username=user.username or "нет",
                date=now_str,
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=admin_private_review_keyboard(request_id),
        )
        if media_kind == "document":
            await ctx.bot.send_document(chat_id=ADMIN_ID, document=file_id)
        else:
            await ctx.bot.send_photo(chat_id=ADMIN_ID, photo=file_id)
        db.set_private_request_admin_msg_id(request_id, admin_message.message_id)


async def save_admin_hint_upload(
    ctx: ContextTypes.DEFAULT_TYPE,
    reply_message,
    *,
    variant: str,
    file_id: str,
    media_type: str,
) -> None:
    server_key = ctx.user_data["admin_server_key"]
    server_label = ctx.user_data["admin_server_label"]
    base_org_key = ctx.user_data.get("admin_base_org_key") or get_base_org_key(ctx.user_data["admin_org_key"])
    base_org_label = ctx.user_data.get("admin_base_org_label") or ctx.user_data.get("admin_org_label", "")
    org_key = build_variant_key(base_org_key, variant)
    org_label = build_variant_label(base_org_label, hint_variant_label(variant))

    existing_hint = db.get_hint(server_key, org_key)
    db.upsert_hint(server_key, org_key, file_id, media_type)
    sent, failed = await notify_users_about_hint_update(
        ctx,
        server_key,
        server_label,
        org_key,
        org_label,
        is_new_hint=existing_hint is None,
    )
    clear_admin_upload_state(ctx)

    await reply_message.reply_text(
        f"Обнаружена версия: {hint_variant_label(variant)}.\n\n"
        + msg.ADMIN_UPDATE_SUCCESS.format(
            server=server_label,
            organization=org_label,
        )
        + msg.ADMIN_HINT_BROADCAST_RESULT.format(sent=sent, failed=failed)
        + f"\n\nДля пользователей итоговое имя файла: <code>{FINAL_HINT_FILENAME}</code>.",
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def add_pending_hint_pair_file(
    ctx: ContextTypes.DEFAULT_TYPE,
    reply_message,
    *,
    variant: str,
    file_id: str,
    media_type: str,
    original_filename: str = "",
) -> None:
    pending = dict(ctx.user_data.get("pending_hint_pair_files") or {})
    if variant in pending:
        await reply_message.reply_text(
            f"Версия «{hint_variant_label(variant)}» уже получена. Отправьте вторую версию.",
            reply_markup=admin_keyboard(),
        )
        return

    pending[variant] = {
        "file_id": file_id,
        "media_type": media_type,
        "original_filename": original_filename,
    }
    ctx.user_data["pending_hint_pair_files"] = pending

    if set(pending) != {"transparent", "black"}:
        need = "чёрный фон" if variant == "transparent" else "прозрачный фон"
        await reply_message.reply_text(
            f"Обнаружена версия: {hint_variant_label(variant)}.\n"
            f"Теперь отправьте файл для версии: {need}.",
            reply_markup=admin_keyboard(),
        )
        return

    server_key = ctx.user_data["admin_server_key"]
    server_label = ctx.user_data["admin_server_label"]
    base_org_key = ctx.user_data["admin_pair_base_org_key"]
    base_org_label = ctx.user_data["admin_pair_base_org_label"]
    existing_before_update = [
        db.get_hint(server_key, build_variant_key(base_org_key, variant_key))
        for variant_key in ("transparent", "black")
    ]
    for variant_key, data in pending.items():
        org_key = build_variant_key(base_org_key, variant_key)
        db.upsert_hint(server_key, org_key, data["file_id"], data["media_type"])
    sent, failed = await notify_users_about_hint_update(
        ctx,
        server_key,
        server_label,
        base_org_key,
        base_org_label,
        is_new_hint=not any(existing_before_update),
    )
    clear_admin_upload_state(ctx)
    await reply_message.reply_text(
        f"Обнаружены 2 версии: прозрачный фон и чёрный фон.\n"
        f"Обе обновлены для {server_label} / {base_org_label}.\n\n"
        + msg.ADMIN_HINT_BROADCAST_RESULT.format(sent=sent, failed=failed)
        + "\n\n"
        f"Для пользователей итоговое имя файла всегда: <code>{FINAL_HINT_FILENAME}</code>.",
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


async def handle_media(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if is_admin_panel_mode(ctx, update.effective_user.id) and ctx.user_data.get("admin_mode") == "await_app_upload":
        document = update.message.document
        if not document:
            await update.message.reply_text(
                "Отправьте EXE или ZIP именно как документ.",
                reply_markup=admin_keyboard(),
            )
            return
        filename = (document.file_name or "").strip()
        suffix = Path(filename).suffix.lower()
        if suffix not in {".exe", ".zip"}:
            await update.message.reply_text(
                "Нужен файл MiltonPrivateInstaller.exe или MiltonPrivateInstaller.zip.",
                reply_markup=admin_keyboard(),
            )
            return
        APP_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        destination = APP_INSTALLER_ZIP_PATH if suffix == ".zip" else APP_INSTALLER_PATH
        temp_destination = destination.with_name(destination.name + ".uploading")
        try:
            telegram_file = await document.get_file()
            await telegram_file.download_to_drive(custom_path=str(temp_destination))
            os.replace(temp_destination, destination)
            if suffix == ".exe":
                refresh_app_zip_from_exe()
            clear_admin_upload_state(ctx)
            await update.message.reply_text(
                "Файл приложения обновлён.\n\n" + app_file_info_text(),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_app_keyboard(),
                disable_web_page_preview=True,
            )
        except Exception:
            logger.exception("Failed to upload private installer app")
            try:
                if temp_destination.exists():
                    temp_destination.unlink()
            except OSError:
                pass
            await update.message.reply_text(
                "Не удалось сохранить файл приложения. Попробуйте ещё раз.",
                reply_markup=admin_keyboard(),
            )
        return

    if is_admin_panel_mode(ctx, update.effective_user.id) and ctx.user_data.get("admin_mode") == "await_upload_pair":
        file_id, media_type = extract_media_from_message(update.message)
        if not file_id or not media_type:
            await update.message.reply_text(
                "Отправьте PNG как документ или фото. Лучше документом, чтобы сохранить прозрачность.",
                reply_markup=admin_keyboard(),
            )
            return
        original_filename = get_uploaded_original_filename(update.message)
        variant = detect_hint_variant_from_filename(original_filename)
        if variant not in {"transparent", "black"}:
            ctx.user_data["pending_hint_pair_unknown_file"] = {
                "file_id": file_id,
                "media_type": media_type,
                "original_filename": original_filename,
            }
            await update.message.reply_text(
                "Не удалось определить версию по имени файла.\n\n"
                "Назовите файл, например:\n"
                "• <code>название подсказки прозрачный фон.png</code>\n"
                "• <code>название подсказки черный фон.png</code>\n\n"
                "Или выберите версию вручную:",
                parse_mode=ParseMode.HTML,
                reply_markup=hint_variant_choice_keyboard("hint_pair_choose"),
            )
            return
        await add_pending_hint_pair_file(
            ctx,
            update.message,
            variant=variant,
            file_id=file_id,
            media_type=media_type,
            original_filename=original_filename,
        )
        return

    if not is_admin_panel_mode(ctx, update.effective_user.id):
        if not await ensure_user_subscribed(update, ctx):
            return
        file_id, media_kind = extract_media_from_message(update.message)
        caption = update.message.caption_html or update.message.caption or ""
        if not file_id or not media_kind:
            return

        if ctx.user_data.pop("awaiting_admin_message", False):
            await send_photo_as_admin_contact(
                ctx,
                update.effective_user,
                update.effective_chat.id,
                file_id,
                media_kind,
                caption,
            )
            return

        if ctx.user_data.pop("awaiting_private_payment_screenshot", False):
            await process_private_payment_screenshot(
                ctx,
                update.effective_user,
                update.effective_chat.id,
                file_id,
                media_kind,
            )
            return

        ai_payment_flow = False

        if ai_payment_flow:
            ctx.user_data.pop("awaiting_ai_payment_screenshot", None)
            if not file_id:
                await update.message.reply_text(
                    msg.AI_SEND_SCREENSHOT_HINT,
                    reply_markup=ai_keyboard(has_access=False),
                    parse_mode=ParseMode.HTML,
                )
                return

            if db.get_pending_ai_request_by_user(update.effective_user.id):
                await update.message.reply_text(
                    msg.AI_ALREADY_PENDING,
                    reply_markup=ai_keyboard(has_access=False),
                    parse_mode=ParseMode.HTML,
                )
                return

            if db.has_ai_access(update.effective_user.id):
                await update.message.reply_text(
                    msg.AI_ALREADY_APPROVED,
                    reply_markup=ai_keyboard(has_access=True),
                    parse_mode=ParseMode.HTML,
                )
                return

            user = update.effective_user
            request_id = db.create_ai_access_request(
                user_id=user.id,
                username=user.username or "",
                first_name=user.first_name or "",
                last_name=user.last_name or "",
                file_id=file_id,
            )
            await update.message.reply_text(
                msg.AI_SCREENSHOT_RECEIVED,
                reply_markup=ai_keyboard(has_access=False),
                parse_mode=ParseMode.HTML,
            )
            now_str = datetime.utcnow().strftime("%d.%m.%Y %H:%M UTC")
            if ctx.user_data.get("admin_interface_mode") == "user":
                db.queue_admin_notification(kind="text", text=msg.ADMIN_AI_NEW_REQUEST.format(
                    request_id=request_id,
                    name=user_display_name(user),
                    user_id=user.id,
                    username=user.username or "нет",
                    date=now_str,
                ), parse_mode=ParseMode.HTML)
                db.queue_admin_notification(kind=media_kind, file_id=file_id)
                db.set_ai_request_admin_msg_id(request_id, 0)
            else:
                admin_message = await ctx.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=msg.ADMIN_AI_NEW_REQUEST.format(
                        request_id=request_id,
                        name=user_display_name(user),
                        user_id=user.id,
                        username=user.username or "нет",
                        date=now_str,
                    ),
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_ai_review_keyboard(request_id),
                )
                if media_kind == "document":
                    await ctx.bot.send_document(chat_id=ADMIN_ID, document=file_id)
                else:
                    await ctx.bot.send_photo(chat_id=ADMIN_ID, photo=file_id)
                db.set_ai_request_admin_msg_id(request_id, admin_message.message_id)
            return

        order_id = ctx.user_data.get("awaiting_payment_order_id")
        order = db.get_custom_order(order_id) if order_id else None
        if order_id and not order:
            ctx.user_data.pop("awaiting_payment_order_id", None)
            await update.message.reply_text(
                "⏳ Время на оплату по заказу истекло. Если подсказка всё ещё нужна, оформите новый заказ.",
                reply_markup=main_keyboard(),
            )
            return
        if not order:
            order = db.get_waiting_payment_order_by_user(update.effective_user.id)
            order_id = order["id"] if order else None
        if not order_id or not order:
            ctx.user_data["pending_photo_choice"] = {
                "file_id": file_id,
                "media_kind": media_kind,
                "caption": caption,
            }
            await update.message.reply_text(
                msg.PHOTO_PURPOSE_PROMPT,
                reply_markup=photo_purpose_keyboard(),
            )
            return

        if not file_id:
            await update.message.reply_text(
                msg.PAYMENT_SCREENSHOT_PROMPT,
                reply_markup=main_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return

        attached = db.attach_custom_order_payment(order_id, file_id)
        order = db.get_custom_order(order_id)
        if not attached or not order:
            await update.message.reply_text(
                "Сейчас бот не ожидает оплату по этой заявке.",
                reply_markup=main_keyboard(),
            )
            return

        user = update.effective_user
        if ctx.user_data.get("admin_interface_mode") == "user":
            db.queue_admin_notification(kind="payment_card", ref_id=order_id)
            media_kind = "document" if update.message.document and update.message.document.mime_type == "image/png" else "photo"
            db.queue_admin_notification(kind=media_kind, file_id=file_id)
            db.set_custom_order_payment_admin_msg_id(order_id, 0)
        else:
            admin_message = await ctx.bot.send_message(
                chat_id=ADMIN_ID,
                text=msg.ADMIN_PAYMENT_CARD.format(
                    order_id=order_id,
                    name=user_display_name(user),
                    user_id=user.id,
                    server=order["requested_server"],
                    organization=order["requested_org"],
                    price=order["admin_price"],
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_payment_review_keyboard(order_id),
            )
            if update.message.document and update.message.document.mime_type == "image/png":
                await ctx.bot.send_document(chat_id=ADMIN_ID, document=file_id)
            else:
                await ctx.bot.send_photo(chat_id=ADMIN_ID, photo=file_id)

            db.set_custom_order_payment_admin_msg_id(order_id, admin_message.message_id)
        ctx.user_data.pop("awaiting_payment_order_id", None)
        await update.message.reply_text(
            msg.PAYMENT_SCREENSHOT_RECEIVED,
            reply_markup=main_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    delivery_order_id = ctx.user_data.get("admin_delivery_order_id")
    if delivery_order_id:
        file_id = None
        media_type = None
        if update.message.document and update.message.document.mime_type == "image/png":
            file_id = update.message.document.file_id
            media_type = "document"
        elif update.message.photo:
            file_id = update.message.photo[-1].file_id
            media_type = "photo"

        if not file_id or not media_type:
            await update.message.reply_text(
                msg.ADMIN_SEND_ORDER_FILE_PROMPT.format(order_id=delivery_order_id),
                reply_markup=admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return

        order = db.get_custom_order(delivery_order_id)
        changed = db.mark_custom_order_delivered(delivery_order_id, file_id)
        clear_admin_upload_state(ctx)
        if not order or not changed:
            await update.message.reply_text(
                "Не удалось отправить файл по заказу.",
                reply_markup=admin_keyboard(),
            )
            return

        if media_type == "document":
            await ctx.bot.send_document(
                chat_id=order["user_id"],
                document=file_id,
                filename=FINAL_HINT_FILENAME,
                caption=msg.USER_ORDER_FILE_SENT,
                parse_mode=ParseMode.HTML,
            )
        else:
            await ctx.bot.send_photo(
                chat_id=order["user_id"],
                photo=file_id,
                caption=msg.USER_ORDER_FILE_SENT,
                parse_mode=ParseMode.HTML,
            )

        await ctx.bot.send_message(
            chat_id=order["user_id"],
            text=msg.USER_REVIEW_RATING_PROMPT,
            parse_mode=ParseMode.HTML,
            reply_markup=review_rating_keyboard(delivery_order_id),
        )
        await update.message.reply_text(
            msg.ADMIN_ORDER_FILE_SENT.format(order_id=delivery_order_id),
            reply_markup=admin_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    if ctx.user_data.get("admin_mode") != "await_upload":
        await update.message.reply_text(
            "Сначала нажмите «Обновить подсказку» и выберите сервер и организацию.",
            reply_markup=admin_keyboard(),
        )
        return

    file_id = None
    media_type = None

    if update.message.document and update.message.document.mime_type == "image/png":
        file_id = update.message.document.file_id
        media_type = "document"
    elif update.message.photo:
        file_id = update.message.photo[-1].file_id
        media_type = "photo"

    if not file_id or not media_type:
        await update.message.reply_text(
            "Отправьте PNG как документ или фото.",
            reply_markup=admin_keyboard(),
        )
        return

    original_filename = get_uploaded_original_filename(update.message)
    variant = detect_hint_variant_from_filename(original_filename)
    if variant not in {"transparent", "black"}:
        ctx.user_data["pending_hint_single_file"] = {
            "file_id": file_id,
            "media_type": media_type,
            "original_filename": original_filename,
        }
        await update.message.reply_text(
            "Не удалось определить версию по имени файла.\n\n"
            "Назовите файл, например:\n"
            "• <code>название подсказки прозрачный фон.png</code>\n"
            "• <code>название подсказки черный фон.png</code>\n\n"
            "Или выберите версию вручную:",
            parse_mode=ParseMode.HTML,
            reply_markup=hint_variant_choice_keyboard("hint_single_choose"),
        )
        return

    await save_admin_hint_upload(
        ctx,
        update.message,
        variant=variant,
        file_id=file_id,
        media_type=media_type,
    )


async def handle_report_stale(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if is_admin_panel_mode(ctx, update.effective_user.id):
        return

    if not await ensure_user_subscribed(update, ctx):
        return

    server_key = ctx.user_data.get("last_hint_server_key")
    server_label = ctx.user_data.get("last_hint_server_label")
    org_key = ctx.user_data.get("last_hint_org_key")
    org_label = ctx.user_data.get("last_hint_org_label")

    if not server_key or not org_key:
        await update.message.reply_text(
            "Сначала откройте нужную подсказку, а потом отправьте отметку.",
            reply_markup=main_keyboard(),
        )
        return

    hint = db.get_hint(server_key, org_key)
    if not hint:
        await update.message.reply_text(
            msg.HINT_NOT_FOUND.format(
                server=server_label,
                organization=org_label,
            ),
            reply_markup=ready_context_keyboard(org_key),
            parse_mode=ParseMode.HTML,
        )
        return

    report_count = db.get_report_count(server_key, org_key)
    if report_count >= 15:
        await update.message.reply_text(
            msg.HINT_REPORTED_ALREADY,
            reply_markup=ready_context_keyboard(org_key),
        )
        return

    ctx.user_data["awaiting_hint_report_reason"] = True
    await send_user_service_message(
        update,
        ctx,
        msg.HINT_REPORT_REASON_PROMPT,
        reply_markup=ReplyKeyboardMarkup(
            [[msg.BTN_BACK]],
            resize_keyboard=True,
        ),
    )


async def handle_callback(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    data = query.data or ""
    if data == "check_subscription":
        if await is_user_subscribed(query.from_user.id, ctx):
            await query.answer("Подписка подтверждена.")
            if db.has_seen_welcome(query.from_user.id):
                sent = await query.message.reply_text(
                    msg.SUBSCRIPTION_CONFIRMED,
                    reply_markup=main_keyboard(),
                )
                await enqueue_user_cleanup_message(
                    query.message.chat_id,
                    sent.message_id,
                    ctx,
                )
            else:
                db.mark_welcome_seen(query.from_user.id)
                await query.message.reply_text(
                    msg.WELCOME,
                    reply_markup=main_keyboard(),
                    parse_mode=ParseMode.HTML,
                )
        else:
            await query.answer("Подписка не найдена.", show_alert=True)
            sent = await query.message.reply_text(
                msg.SUBSCRIPTION_CHECK_FAILED,
                parse_mode=ParseMode.HTML,
                reply_markup=subscription_keyboard(),
            )
            await enqueue_user_cleanup_message(
                query.message.chat_id,
                sent.message_id,
                ctx,
            )
        return

    await query.answer()

    if not is_admin_panel_mode(ctx, query.from_user.id):
        if not await ensure_user_subscribed(update, ctx):
            return

    if data.startswith("photo_choice:"):
        pending_photo = ctx.user_data.pop("pending_photo_choice", None)
        if not pending_photo:
            await query.message.reply_text("Фото уже обработано или устарело. Отправьте его ещё раз.")
            return
        choice = data.split(":", 1)[1]
        file_id = str(pending_photo.get("file_id", ""))
        media_kind = str(pending_photo.get("media_kind", "photo"))
        caption = str(pending_photo.get("caption", ""))
        if not file_id:
            await query.message.reply_text("Не удалось найти фото. Отправьте его ещё раз.")
            return
        if choice == "admin":
            await query.edit_message_text("Фото будет отправлено администратору.")
            await send_photo_as_admin_contact(
                ctx,
                query.from_user,
                query.message.chat_id,
                file_id,
                media_kind,
                caption,
            )
            return
        if choice == "private_payment":
            await query.edit_message_text("Фото будет использовано как скрин оплаты приватных подсказок.")
            await process_private_payment_screenshot(
                ctx,
                query.from_user,
                query.message.chat_id,
                file_id,
                media_kind,
            )
            return
        await query.message.reply_text("Неизвестное действие.")
        return

    if data.startswith("hint_pair_choose:"):
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        variant = data.split(":", 1)[1]
        if variant not in {"transparent", "black"}:
            await query.message.reply_text("Неизвестный вариант подсказки.")
            return
        pending_file = ctx.user_data.pop("pending_hint_pair_unknown_file", None)
        if not pending_file or ctx.user_data.get("admin_mode") != "await_upload_pair":
            await query.message.reply_text("Файл уже обработан или устарел. Отправьте его ещё раз.")
            return
        await query.edit_message_text(f"Выбрана версия: {hint_variant_label(variant)}.")
        await add_pending_hint_pair_file(
            ctx,
            query.message,
            variant=variant,
            file_id=str(pending_file.get("file_id", "")),
            media_type=str(pending_file.get("media_type", "document")),
            original_filename=str(pending_file.get("original_filename", "")),
        )
        return

    if data.startswith("hint_single_choose:"):
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        variant = data.split(":", 1)[1]
        if variant not in {"transparent", "black"}:
            await query.message.reply_text("Неизвестный вариант подсказки.")
            return
        pending_file = ctx.user_data.pop("pending_hint_single_file", None)
        if not pending_file or ctx.user_data.get("admin_mode") != "await_upload":
            await query.message.reply_text("Файл уже обработан или устарел. Отправьте его ещё раз.")
            return
        await query.edit_message_text(f"Выбрана версия: {hint_variant_label(variant)}.")
        await save_admin_hint_upload(
            ctx,
            query.message,
            variant=variant,
            file_id=str(pending_file.get("file_id", "")),
            media_type=str(pending_file.get("media_type", "document")),
        )
        return

    if data.startswith("app_"):
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        if data == "app_info":
            await query.message.reply_text(
                app_file_info_text(),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_app_keyboard(),
                disable_web_page_preview=True,
            )
            return
        if data == "app_upload":
            clear_admin_upload_state(ctx)
            ctx.user_data["admin_mode"] = "await_app_upload"
            await query.message.reply_text(
                "Отправьте файл <b>MiltonPrivateInstaller.exe</b> или <b>MiltonPrivateInstaller.zip</b> документом в этот чат.\n\n"
                "Бот сохранит его в папку <code>/home/ubuntu/telegram-bot/downloads/</code>. "
                "Ссылка для пользователей останется той же.",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_keyboard(),
            )
            return
        if data == "app_broadcast_prepare":
            count = len([user_id for user_id in db.get_private_app_user_ids() if user_id != ADMIN_ID])
            await query.message.reply_text(
                f"Рассылка будет отправлена пользователям приватных подсказок: <b>{count}</b>.\n\n"
                "Подтвердить отправку?",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("✅ Да, разослать", callback_data="app_broadcast_confirm")],
                        [InlineKeyboardButton("Отмена", callback_data="app_info")],
                    ]
                ),
            )
            return
        if data == "app_broadcast_confirm":
            if ctx.application.bot_data.get("app_broadcast_task"):
                await query.message.reply_text("Рассылка приложения уже идёт.", reply_markup=admin_keyboard())
                return
            task = asyncio.create_task(
                run_app_update_broadcast_job(ctx.application, query.message.chat_id)
            )
            ctx.application.bot_data["app_broadcast_task"] = task
            await query.message.reply_text(
                "Рассылка новой версии приложения запущена в фоне.",
                reply_markup=admin_keyboard(),
            )
            return

    if data.startswith("migration_"):
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        if data == "migration_revoke":
            ctx.user_data["admin_mode"] = "await_private_migration_confirmation"
            await query.message.reply_text(
                "Для запуска миграции отправьте точную фразу:\n\n"
                "<code>ОТКЛЮЧИТЬ СТАРЫЕ КЛЮЧИ</code>\n\n"
                "Перед отзывом база будет автоматически сохранена в папку backups.",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_keyboard(),
            )
            return
        if data == "migration_status":
            await query.edit_message_text(
                private_migration_status_text(),
                parse_mode=ParseMode.HTML,
                reply_markup=private_migration_admin_keyboard(),
            )
            return
        if data == "migration_resend":
            ctx.user_data["admin_mode"] = "await_private_migration_user_id"
            await query.message.reply_text(
                "Отправьте Telegram ID пользователя. Бот проверит одобренный приватный доступ "
                "и повторно отправит приложение с ключом.",
                reply_markup=admin_keyboard(),
            )
            return
        if data == "migration_announce":
            migration = db.get_private_install_migration_status()
            if not migration["migration_ready"]:
                await query.message.reply_text(
                    "Сначала отключите старые ключи и создайте новое поколение."
                )
                return
            try:
                bot_user = await ctx.bot.get_me()
                start_url = f"https://t.me/{bot_user.username}?start=secure_migration"
                await ctx.bot.send_message(
                    chat_id=PRIVATE_CHANNEL_ID,
                    text=msg.PRIVATE_MIGRATION_ANNOUNCEMENT,
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(
                        [[InlineKeyboardButton("Получить новое приложение и ключ", url=start_url)]]
                    ),
                )
                await query.message.reply_text(
                    "Объявление опубликовано в приватном канале.",
                    reply_markup=admin_keyboard(),
                )
            except Exception:
                logger.exception("Failed to publish private migration announcement")
                await query.message.reply_text(
                    "Не удалось опубликовать объявление. Проверьте PRIVATE_CHANNEL_ID "
                    "и права бота в канале.",
                    reply_markup=admin_keyboard(),
                )
            return

    if data.startswith("fav_toggle:"):
        _, server_key, org_key = data.split(":", 2)
        if db.is_favorite_hint(query.from_user.id, server_key, org_key):
            db.remove_favorite_hint(query.from_user.id, server_key, org_key)
        else:
            db.add_favorite_hint(query.from_user.id, server_key, org_key)
        await query.edit_message_reply_markup(
            reply_markup=build_hint_inline_keyboard(
                query.from_user.id,
                server_key,
                org_key,
            )
        )
        return

    if data.startswith("notif_toggle:"):
        _, server_key, org_key, variant_org_key = data.split(":", 3)
        enabled = not db.is_org_notification_enabled(
            query.from_user.id,
            server_key,
            org_key,
        )
        db.set_org_notification_enabled(
            query.from_user.id,
            server_key,
            org_key,
            enabled,
        )
        await query.edit_message_reply_markup(
            reply_markup=build_hint_inline_keyboard(
                query.from_user.id,
                server_key,
                variant_org_key,
            )
        )
        return

    if data.startswith("open_hint:"):
        _, server_key, org_key = data.split(":", 2)
        server_label = next(
            (item["label"] for item in SERVERS.values() if item["key"] == server_key),
            server_key.upper(),
        )
        await send_hint_to_chat(
            ctx=ctx,
            chat_id=query.message.chat_id,
            user_id=query.from_user.id,
            server_key=server_key,
            server_label=server_label,
            org_key=org_key,
            org_label=hint_display_label(org_key),
            user_data=ctx.user_data,
        )
        return

    if data.startswith("report_stale:"):
        _, server_key, org_key = data.split(":", 2)
        hint = db.get_hint(server_key, org_key)
        if not hint:
            return
        ctx.user_data["last_hint_server_key"] = server_key
        ctx.user_data["last_hint_server_label"] = next(
            (item["label"] for item in SERVERS.values() if item["key"] == server_key),
            server_key.upper(),
        )
        ctx.user_data["last_hint_org_key"] = org_key
        ctx.user_data["last_hint_org_label"] = hint_display_label(org_key)

        report_count = db.get_report_count(server_key, org_key)
        if report_count >= 15:
            await query.message.reply_text(
                msg.HINT_REPORTED_ALREADY,
                reply_markup=ready_context_keyboard(org_key),
            )
            return

        ctx.user_data["awaiting_hint_report_reason"] = True
        await query.message.reply_text(
            msg.HINT_REPORT_REASON_PROMPT,
            reply_markup=ReplyKeyboardMarkup(
                [[msg.BTN_BACK]],
                resize_keyboard=True,
            ),
        )
        return

    if data.startswith("review_rate:"):
        parts = data.split(":")
        if len(parts) != 3:
            return
        try:
            order_id = int(parts[1])
            rating = int(parts[2])
        except ValueError:
            return
        order = db.get_custom_order(order_id)
        if not order or query.from_user.id != order["user_id"]:
            return
        changed = db.set_order_review_rating(order_id, rating)
        if changed:
            ctx.user_data["awaiting_review_order_id"] = order_id
            await query.edit_message_text(
                f"Оценка {rating}/5 сохранена. " + msg.USER_REVIEW_COMMENT_PROMPT
            )
        return

    if data.startswith("private_review_rate:"):
        parts = data.split(":")
        if len(parts) != 3:
            return
        try:
            request_id = int(parts[1])
            rating = int(parts[2])
        except ValueError:
            return
        private_request = db.get_private_request_by_id(request_id)
        if not private_request or query.from_user.id != private_request["user_id"]:
            return
        changed = db.set_private_review_rating(request_id, rating)
        if changed:
            ctx.user_data["awaiting_private_review_request_id"] = request_id
            await query.edit_message_text(
                f"Оценка {rating}/5 сохранена. " + msg.PRIVATE_REVIEW_COMMENT_PROMPT
            )
        return

    if ":" not in data:
        return

    action, raw_id = data.split(":", 1)
    try:
        target_id = int(raw_id)
    except ValueError:
        return

    order = db.get_custom_order(target_id)
    if not order and not data.startswith("private_"):
        await query.edit_message_text("Заявка не найдена.")
        return

    if action == "order_approve":
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        ctx.user_data["admin_mode"] = "await_custom_price"
        ctx.user_data["admin_price_order_id"] = target_id
        await query.message.reply_text(
            msg.ADMIN_SEND_PRICE_PROMPT.format(order_id=target_id),
            parse_mode=ParseMode.HTML,
            reply_markup=admin_keyboard(),
        )
        return

    if action == "order_reject":
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        changed = db.decline_custom_order(target_id)
        if changed:
            await ctx.bot.send_message(
                chat_id=order["user_id"],
                text=msg.USER_ORDER_REJECTED,
                parse_mode=ParseMode.HTML,
            )
            await query.edit_message_text(
                msg.ADMIN_ORDER_REJECTED.format(order_id=target_id)
            )
        return

    if action == "price_accept":
        if query.from_user.id != order["user_id"]:
            return
        changed = db.accept_custom_order_price(target_id)
        if changed:
            ctx.user_data["awaiting_payment_order_id"] = target_id
            await query.edit_message_text(
                f"Заявка #{target_id}: пользователь согласился на цену."
            )
            await ctx.bot.send_message(
                chat_id=order["user_id"],
                text=msg.PAYMENT_DETAILS + "\n\n" + msg.PAYMENT_SCREENSHOT_PROMPT,
                parse_mode=ParseMode.HTML,
            )
            await ctx.bot.send_message(
                chat_id=ADMIN_ID,
                text=msg.ADMIN_PRICE_ACCEPTED.format(
                    order_id=target_id,
                    name=f"{order['first_name']} {order['last_name']}".strip() or "Без имени",
                    user_id=order["user_id"],
                    username=order["username"] or "нет",
                ),
                parse_mode=ParseMode.HTML,
            )
        return

    if action == "price_decline":
        if query.from_user.id != order["user_id"]:
            return
        changed = db.decline_custom_order_price(target_id)
        if changed:
            await query.edit_message_text(
                msg.USER_PRICE_DECLINED.format(order_id=target_id)
            )
            await ctx.bot.send_message(
                chat_id=ADMIN_ID,
                text=msg.ADMIN_PRICE_DECLINED.format(
                    order_id=target_id,
                    name=f"{order['first_name']} {order['last_name']}".strip() or "Без имени",
                    user_id=order["user_id"],
                    username=order["username"] or "нет",
                ),
                parse_mode=ParseMode.HTML,
            )
        return

    if action == "payment_approve":
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        changed = db.approve_custom_order_payment(target_id)
        if changed:
            await ctx.bot.send_message(
                chat_id=order["user_id"],
                text=msg.USER_PAYMENT_APPROVED,
                parse_mode=ParseMode.HTML,
            )
            await query.edit_message_text(
                f"Оплата по заявке #{target_id} подтверждена."
            )
        return

    if action == "payment_reject":
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        changed = db.reject_custom_order_payment(target_id)
        if changed:
            await ctx.bot.send_message(
                chat_id=order["user_id"],
                text=msg.USER_PAYMENT_REJECTED,
                parse_mode=ParseMode.HTML,
            )
            await query.edit_message_text(
                f"Оплата по заявке #{target_id} отклонена."
            )
        return

    if action == "order_send_file":
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        ctx.user_data["admin_delivery_order_id"] = target_id
        await query.message.reply_text(
            msg.ADMIN_SEND_ORDER_FILE_PROMPT.format(order_id=target_id),
            parse_mode=ParseMode.HTML,
            reply_markup=admin_keyboard(),
        )
        return

    if action == "order_delete":
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        changed = db.delete_custom_order(target_id)
        if changed:
            await query.edit_message_text(
                msg.ADMIN_ORDER_DELETED.format(order_id=target_id)
            )
        return

    if action.startswith("private_"):
        if not is_admin_panel_mode(ctx, query.from_user.id):
            return
        private_request = db.get_private_request_by_id(target_id)
        if not private_request:
            await query.edit_message_text("Заявка не найдена.")
            return
        user_name = (
            f"{private_request['first_name']} {private_request['last_name']}".strip()
            or "Без имени"
        )

        if action == "private_approve":
            try:
                db.approve_private_request(target_id)
                install_code = generate_private_install_code()
                db.create_private_install_code(
                    request_id=target_id,
                    user_id=private_request["user_id"],
                    code=install_code,
                )
                await ctx.bot.send_message(
                    chat_id=private_request["user_id"],
                    text=msg.PRIVATE_APPROVED_USER,
                    parse_mode=ParseMode.HTML,
                )
                await send_secure_installer_access(
                    ctx,
                    private_request["user_id"],
                    install_code,
                )
                await ctx.bot.send_message(
                    chat_id=private_request["user_id"],
                    text=msg.PRIVATE_REVIEW_REQUEST_MESSAGE,
                    reply_markup=private_review_rating_keyboard(target_id),
                )
                await query.edit_message_text(
                    msg.ADMIN_PRIVATE_APPROVED.format(
                        request_id=target_id,
                        name=user_name,
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:
                await query.edit_message_text(f"Ошибка: {exc}")
            return

        if action == "private_deny":
            ctx.user_data["admin_mode"] = "await_private_deny_reason"
            ctx.user_data["admin_private_deny_request_id"] = target_id
            await query.message.reply_text(
                msg.ADMIN_PRIVATE_DENY_PROMPT.format(request_id=target_id),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_keyboard(),
            )
            return

        if action in {"private_deny_bad", "private_deny_notfound"}:
            reason_key = {
                "private_deny_bad": "bad_screenshot",
                "private_deny_notfound": "not_found",
            }[action]
            reason_text = msg.PRIVATE_DENY_REASONS[reason_key]
            db.deny_private_request(target_id, reason_text)
            await ctx.bot.send_message(
                chat_id=private_request["user_id"],
                text=msg.PRIVATE_DENIED_USER.format(reason=reason_text),
                parse_mode=ParseMode.HTML,
            )
            await query.edit_message_text(
                msg.ADMIN_PRIVATE_DENIED.format(
                    request_id=target_id,
                    name=user_name,
                ),
                parse_mode=ParseMode.HTML,
            )
            return

    if action.startswith("ai_access_"):
        await query.edit_message_text("AI-раздел сейчас отключён.")
        return


async def handle_unknown_text(
    update: Update, ctx: ContextTypes.DEFAULT_TYPE
) -> None:
    if is_admin_panel_mode(ctx, update.effective_user.id):
        reply_to = update.message.reply_to_message
        reply_text = None
        if reply_to:
            reply_text = reply_to.text or reply_to.caption

        target_user_id = extract_user_id_from_admin_message(reply_text)
        if target_user_id is not None:
            await ctx.bot.send_message(
                chat_id=target_user_id,
                text=msg.USER_ADMIN_REPLY.format(
                    message=update.message.text_html or update.message.text
                ),
                parse_mode=ParseMode.HTML,
            )
            await update.message.reply_text(
                msg.ADMIN_REPLY_SENT,
                reply_markup=admin_keyboard(),
            )
            return

        handled_admin_state = await handle_admin_text(update, ctx)
        if handled_admin_state:
            return

        await update.message.reply_text(
            msg.ADMIN_REPLY_HINT,
            reply_markup=admin_keyboard(),
        )
        return

    if not await ensure_user_subscribed(update, ctx):
        return

    if ctx.user_data.get("awaiting_hint_report_reason"):
        reason = update.message.text.strip()
        if len(reason) < 6:
            await update.message.reply_text(
                msg.HINT_REPORT_REASON_TOO_SHORT,
                reply_markup=ReplyKeyboardMarkup(
                    [[msg.BTN_BACK]],
                    resize_keyboard=True,
                ),
            )
            return

        ctx.user_data.pop("awaiting_hint_report_reason", None)
        server_key = ctx.user_data.get("last_hint_server_key")
        server_label = ctx.user_data.get("last_hint_server_label")
        org_key = ctx.user_data.get("last_hint_org_key")
        org_label = ctx.user_data.get("last_hint_org_label")
        if not server_key or not org_key:
            await send_user_service_message(
                update,
                ctx,
                msg.MAIN_MENU_RETURN,
                reply_markup=main_keyboard(),
                parse_mode=ParseMode.HTML,
            )
            return

        added, count, auto_marked = db.add_stale_report(
            server_key,
            org_key,
            update.effective_user.id,
            reason,
        )
        if not added:
            await update.message.reply_text(
                msg.HINT_REPORTED_ALREADY,
                reply_markup=ready_context_keyboard(org_key),
            )
            return

        user = update.effective_user
        admin_message = (
            msg.ADMIN_REPORT_THRESHOLD
            if auto_marked
            else msg.ADMIN_REPORT_NOTIFICATION
        )
        await ctx.bot.send_message(
            chat_id=ADMIN_ID,
            text=admin_message.format(
                server=server_label,
                organization=org_label,
                count=count,
                reason=reason,
                name=user_display_name(user),
                username=user.username or "нет",
                user_id=user.id,
            ),
            parse_mode=ParseMode.HTML,
        )
        await update.message.reply_text(
            msg.HINT_REPORTED_THRESHOLD if auto_marked else msg.HINT_REPORTED,
            reply_markup=ready_context_keyboard(org_key),
        )
        return

    review_order_id = ctx.user_data.get("awaiting_review_order_id")
    if review_order_id:
        saved = db.complete_order_review(review_order_id, update.message.text)
        ctx.user_data.pop("awaiting_review_order_id", None)
        if saved:
            await update.message.reply_text(
                msg.USER_REVIEW_SAVED,
                reply_markup=main_keyboard(),
            )
        else:
            await update.message.reply_text(
                "Не удалось сохранить отзыв. Попробуйте ещё раз.",
                reply_markup=main_keyboard(),
            )
        return

    private_review_request_id = ctx.user_data.get("awaiting_private_review_request_id")
    if private_review_request_id:
        saved = db.complete_private_review(private_review_request_id, update.message.text)
        ctx.user_data.pop("awaiting_private_review_request_id", None)
        if saved:
            await update.message.reply_text(
                msg.PRIVATE_REVIEW_SAVED,
                reply_markup=main_keyboard(),
            )
        else:
            await update.message.reply_text(
                "Не удалось сохранить отзыв. Попробуйте ещё раз.",
                reply_markup=main_keyboard(),
            )
        return

    if ctx.user_data.get("awaiting_ai_question"):
        ctx.user_data.pop("awaiting_ai_question", None)
        await send_user_service_message(
            update,
            ctx,
            msg.MAIN_MENU_RETURN,
            reply_markup=main_keyboard(is_admin_in_user_mode(ctx, update.effective_user.id)),
            parse_mode=ParseMode.HTML,
        )
        return

    if ctx.user_data.pop("awaiting_admin_message", False):
        if is_release_timing_question(update.message.text):
            await send_user_service_message(
                update,
                ctx,
                "Скоро. Как только подсказки будут готовы, это сразу появится в боте.",
                reply_markup=main_keyboard(),
            )
            return

        user = update.effective_user
        await ctx.bot.send_message(
            chat_id=ADMIN_ID,
            text=msg.ADMIN_CONTACT_MESSAGE.format(
                name=user_display_name(user),
                user_id=user.id,
                username=user.username or "нет",
                message=update.message.text_html or update.message.text,
            ),
            parse_mode=ParseMode.HTML,
        )
        await send_user_service_message(
            update,
            ctx,
            msg.CONTACT_ADMIN_SENT,
            reply_markup=main_keyboard(),
            parse_mode=ParseMode.HTML,
        )
        return

    handled_custom_order = await handle_custom_order_text(update, ctx)
    if handled_custom_order:
        return

    await send_user_service_message(
        update,
        ctx,
        msg.UNKNOWN_TEXT,
        reply_markup=main_keyboard(),
    )


def main() -> None:
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    db.init_db()
    logger.info("Database initialized.")

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))

    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_HOW_IT_WORKS]), handle_how_it_works)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_SECTION_READY]), handle_ready_section)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_SECTION_FAVORITES]), handle_favorites_section)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_SECTION_CUSTOM]), handle_custom_hint_btn)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_FAVORITES_OPEN]), handle_favorites_open)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_FAVORITES_NOTIFY]), handle_favorites_notify)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_CUSTOM_HINT]), handle_custom_order_start)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_SECTION_PRIVATE]), handle_private_section)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_CUSTOM_REVIEWS]), handle_reviews_btn)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_SERVER_YELLOW]), handle_server_yellow)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_PRIVATE_HOW]), handle_private_how)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_PRIVATE_WHAT]), handle_private_what)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_PRIVATE_DEMO]), handle_private_demo)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_PRIVATE_SEND]), handle_private_send)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_PRIVATE_STATUS]), handle_private_status)
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_SERVER_OTHER]), handle_server_other)
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_MVD_BG_TRANSPARENT, msg.BTN_MVD_BG_BLACK]),
            handle_mvd_background_choice,
        )
    )
    app.add_handler(
        MessageHandler(filters.Text([msg.BTN_BACK]), handle_back)
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_CONTACT_ADMIN]),
            handle_contact_admin_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_BROADCAST]),
            handle_admin_broadcast_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_APP]),
            handle_admin_app_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_PRIVATE_MIGRATION]),
            handle_admin_private_migration_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_BLACKLIST_ADD]),
            handle_admin_blacklist_add_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_BLACKLIST_REMOVE]),
            handle_admin_blacklist_remove_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_BLACKLIST_LIST]),
            handle_admin_blacklist_list_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_SWITCH_USER]),
            handle_switch_to_user_menu,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_SWITCH_ADMIN]),
            handle_switch_to_admin_menu,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_REPORT_STALE]),
            handle_report_stale,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_UPDATE]),
            handle_admin_update_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_SET_STATUS]),
            handle_admin_set_status_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_LIST]),
            handle_admin_list_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_STATS]),
            handle_admin_stats_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_CUSTOM_ORDERS]),
            handle_admin_custom_orders_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_REVIEWS]),
            handle_reviews_btn,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_HELP]),
            cmd_help,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ADMIN_CANCEL]),
            handle_admin_cancel,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Text([msg.BTN_ORG_OTHER]),
            handle_org_other,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.Regex(r"^(?:🟢 |🟡 |🔴 )?(?:ФСБ|ППС/ДПС|ВЧ|ПР|ФСИН)$"),
            handle_org_button,
        )
    )

    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(
        MessageHandler(filters.PHOTO | filters.Document.ALL, handle_media)
    )
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_unknown_text)
    )

    logger.info("Hints bot started.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
