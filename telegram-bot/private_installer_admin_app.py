import database as db
from private_installer_app import InstallerApp


def main() -> None:
    db.init_db()
    InstallerApp(mode="admin").mainloop()


if __name__ == "__main__":
    main()
