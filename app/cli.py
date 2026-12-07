import argparse
import json
from pathlib import Path

from app import __version__, domain
from app.store import Store


def main(argv=None):
    parser = argparse.ArgumentParser(description=domain.TITLE)
    parser.add_argument("--db", default=None, help="SQLite 路径")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run the built-in end-to-end demo")
    sub.add_parser("list", help="list saved records")
    sub.add_parser("health", help="print storage/schema health")
    serve = sub.add_parser("serve", help="start the local workbench")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    db = Path(args.db) if args.db else Path("data/context-budget.db")

    if args.command == "demo":
        print(json.dumps(domain.demo(), ensure_ascii=False, indent=2))
        return
    if args.command == "list":
        print(json.dumps(Store(db).list(domain.KIND), ensure_ascii=False, indent=2))
        return
    if args.command == "health":
        store = Store(db)
        print(
            json.dumps(
                {
                    "status": "ok",
                    "version": __version__,
                    "records": len(store.list(domain.KIND)),
                    "settings": store.public_settings(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    from app.server import serve

    serve(args.host, args.port, db)


if __name__ == "__main__":
    main()
