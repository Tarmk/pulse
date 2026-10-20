"""Command line: run the server, manage hosts and their tokens, set the dashboard password, run the demo."""

from __future__ import annotations

import argparse
import getpass
import sys
import threading
from pathlib import Path

from . import __version__, config


def _store(args):
    from .store import Store

    return Store(config.load(args.config).db)


def cmd_serve(args) -> int:
    import uvicorn

    from .app import create_app

    s = config.load(args.config)
    if args.host:
        s.host = args.host
    if args.port:
        s.port = args.port
    if not s.public and not s.password_hash:
        print(
            "warning: no password set and public=false, so nobody can open the dashboard yet.\n"
            "         run `pulse password` and put the hash in your config (or PULSE_PASSWORD_HASH).",
            file=sys.stderr,
        )
    uvicorn.run(
        create_app(s),
        host=s.host,
        port=s.port,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        log_level="info",
    )
    return 0


def cmd_host(args) -> int:
    store = _store(args)
    if args.action == "list":
        hosts = store.hosts()
        if not hosts:
            print("no hosts yet: `pulse host add NAME`")
        for h in hosts:
            seen = "never" if h["last_seen_ts"] is None else f"last seen {h['last_seen_ts']}"
            print(f"{h['name']:<24} {seen}")
        return 0
    if not args.name:
        print("host name required", file=sys.stderr)
        return 2
    if args.action == "add":
        try:
            token = store.add_host(args.name)
        except Exception:
            print(
                f"host {args.name!r} already exists (use `pulse host rotate {args.name}` for a new token)",
                file=sys.stderr,
            )
            return 1
        print(f"Added {args.name}. Its token is shown once, so copy it now:\n\n  {token}\n")
        print("On that server, put it in /etc/pulse/agent.token (chmod 600) and point the agent at it:\n")
        print(
            f'  server = "https://pulse.example.com"\n  name = "{args.name}"\n'
            '  token_file = "/etc/pulse/agent.token"\n  units = ["nginx.service"]'
        )
        return 0
    if args.action == "rotate":
        token = store.rotate_token(args.name)
        if not token:
            print(f"no host named {args.name!r}", file=sys.stderr)
            return 1
        print(f"New token for {args.name} (the old one stops working now):\n\n  {token}")
        return 0
    if args.action == "remove":
        if not store.remove_host(args.name):
            print(f"no host named {args.name!r}", file=sys.stderr)
            return 1
        print(f"Removed {args.name} and its history.")
        return 0
    return 2


def cmd_password(_args) -> int:
    from .auth import hash_password

    pw = getpass.getpass("New dashboard password: ")
    if len(pw) < 10:
        print("use at least 10 characters", file=sys.stderr)
        return 1
    if getpass.getpass("Again: ") != pw:
        print("passwords don't match", file=sys.stderr)
        return 1
    print("\nPut this in your config under [server] as password_hash (or in PULSE_PASSWORD_HASH):\n")
    print(f"  {hash_password(pw)}")
    return 0


def cmd_demo(args) -> int:
    from . import demo
    from .app import WEB

    if args.export:
        demo.export_static(Path(args.export), WEB)
        return 0
    import uvicorn

    from .app import create_app

    store, _engine, settings, sim, _rec = demo.build()
    stop = threading.Event()
    threading.Thread(target=demo.run_live, args=(store, None, sim, stop), daemon=True).start()
    app = create_app(settings, store)
    print(f"demo running at http://{args.host}:{args.port}  (simulated data, nothing leaves this machine)")
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        stop.set()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pulse", description="Small, self-hosted server monitoring.")
    p.add_argument("--config", "-c", help="path to pulse.toml (or set PULSE_CONFIG)")
    p.add_argument("--version", action="version", version=f"pulse {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the server")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.set_defaults(fn=cmd_serve)

    h = sub.add_parser("host", help="add, list, rotate or remove monitored hosts")
    h.add_argument("action", choices=["add", "list", "rotate", "remove"])
    h.add_argument("name", nargs="?")
    h.set_defaults(fn=cmd_host)

    pw = sub.add_parser("password", help="hash a dashboard password")
    pw.set_defaults(fn=cmd_password)

    d = sub.add_parser("demo", help="run with a simulated fleet, or export the static demo")
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--port", type=int, default=8080)
    d.add_argument("--export", metavar="DIR", help="write a static demo site to DIR instead of serving")
    d.set_defaults(fn=cmd_demo)

    args = p.parse_args(argv)
    return args.fn(args)
