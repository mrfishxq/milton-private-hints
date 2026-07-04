# Milton Private Hints

Milton Private Hints is a Telegram bot and Windows desktop application for managing access to private game hint overlays.

The project includes:

- a Telegram bot for user interaction and admin workflows;
- a small HTTP API for Windows app activation and private hint updates;
- a Windows user application with access-key activation, update checks, tray mode, and protected local hint handling;
- a Windows admin application for managing private hint files and access keys.

## Features

- Telegram-based admin approval flow.
- Manual access-key generation for specific Telegram usernames.
- Device-bound activation for the Windows app.
- Key blocking/unblocking with reasons.
- Private hint updates through the API.
- Automatic app update notifications through the bot.
- Windows tray/background mode.
- Optional soft file-lock protection for the decrypted hint PNG.
- Separate transparent and black-background hint variants.

## What Is Not Included

This public repository does not include real production data:

- Telegram bot tokens;
- OpenAI API keys;
- admin/API tokens;
- user databases;
- access keys;
- device fingerprints;
- private hint PNG files;
- compiled EXE installers;
- server `.env` files;
- logs containing user data.

Create your own local `.env` file from `telegram-bot/.env.example` before running the project.

## Installation

```bash
cd telegram-bot
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

On Windows PowerShell:

```powershell
cd telegram-bot
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Then edit `.env` and fill in your real values.

## Configuration

Main environment variables:

- `BOT_TOKEN` - Telegram bot token from BotFather.
- `ADMIN_ID` - Telegram user ID of the main admin.
- `PRIVATE_CHANNEL_ID` - optional private channel/group ID.
- `REQUIRED_CHANNEL_USERNAME` - public channel username used for subscription checks.
- `REQUIRED_CHANNEL_URL` - public channel URL.
- `OPENAI_API_KEY` - optional OpenAI API key for AI helper features.
- `INSTALLER_ADMIN_TOKEN` - admin token for private installer API endpoints.
- `APP_DOWNLOAD_URL` - public app download/release URL.
- `INSTALLER_API_URL` - API base URL used by the Windows client.

See `telegram-bot/.env.example` for the full list.

## Run The Bot

```bash
cd telegram-bot
source venv/bin/activate
python bot.py
```

## Run The Private Installer API

```bash
cd telegram-bot
source venv/bin/activate
python private_installer_api.py
```

## Build The Windows Apps

Build the user app:

```powershell
cd telegram-bot
.\build_private_installer.bat
```

Build both user and admin apps:

```powershell
cd telegram-bot
.\build_private_apps.bat
```

Compiled EXE files should normally be published through GitHub Releases or another trusted release channel, not committed to the source repository.

## Releases And Downloads

Set `APP_DOWNLOAD_URL` to your official release/download URL. For public releases, prefer HTTPS and a stable domain or trusted file host.

## Code Signing

This project is intended to use the SignPath Foundation for code signing when eligible.

For fewer antivirus/SmartScreen warnings, use a real code-signing certificate, stable EXE metadata, HTTPS downloads, and submit false-positive reports to security vendors when needed. Do not implement antivirus bypass or hiding behavior.

## Privacy

See [PRIVACY.md](PRIVACY.md).

## License

See [LICENSE](LICENSE).
