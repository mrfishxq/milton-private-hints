import sys

from private_installer_app import (
    InstallerApp,
    acquire_single_instance_mutex,
    release_single_instance_mutex,
)


def main() -> None:
    mutex = acquire_single_instance_mutex()
    if mutex is None:
        return
    try:
        InstallerApp(mode="user", background="--background" in sys.argv).mainloop()
    finally:
        release_single_instance_mutex(mutex)


if __name__ == "__main__":
    main()
