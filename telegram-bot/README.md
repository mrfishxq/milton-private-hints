# Milton Private Hints

Source code for the Milton Private Hints Telegram bot, private installer API, and Windows desktop applications.

For full public documentation, see the repository-level `README.md`.

## Quick Start

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python bot.py
```

Run the API:

```bash
python private_installer_api.py
```

Build the Windows user app:

```powershell
.\build_private_installer.bat
```

Real tokens, databases, private hint files, logs, and compiled installers are intentionally not included in the public repository.
