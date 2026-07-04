import ai_assistant
import database


def main() -> None:
    database.init_db()
    result = ai_assistant.sync_all_sources()
    print(f"synced={result['synced']}")
    if result["failed"]:
        print("failed:")
        for url in result["failed"]:
            print(url)


if __name__ == "__main__":
    main()
