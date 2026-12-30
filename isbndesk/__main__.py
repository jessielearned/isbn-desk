import argparse
import threading
import webbrowser

from waitress import serve

from . import config
from .app import create_app


def main():
    p = argparse.ArgumentParser(prog="isbn-desk", description="ISBN lookups and bulk book listings")
    p.add_argument("--port", type=int, default=5057)
    p.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    args = p.parse_args()
    url = f"http://localhost:{args.port}"
    print(f"ISBN Desk is running at {url}\nData folder: {config.data_dir()}\nPress Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(1, webbrowser.open, [url]).start()
    serve(create_app(), host="127.0.0.1", port=args.port, threads=8)


if __name__ == "__main__":
    main()
