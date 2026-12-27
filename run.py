"""Start JobRadar: local web dashboard on http://127.0.0.1:8765 (this computer only)."""
import json
import socket
import sys
import threading
import urllib.request
import webbrowser

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required.")

import uvicorn  # noqa: E402

from app.core.config import APP_NAME, HOST, PORT  # noqa: E402


def free_port(start: int) -> int:
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((HOST, port)) != 0:
                return port
    raise SystemExit("No free port found")


def already_running(port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{HOST}:{port}/api/ping", timeout=2) as resp:
            return json.load(resp).get("app") == APP_NAME
    except (OSError, ValueError, AttributeError):
        return False


def main() -> None:
    if already_running(PORT):
        # Two copies would fight over the same database and browser profile.
        print(f"\n  {APP_NAME} is already running. Opening it in your browser.\n", flush=True)
        if "--no-browser" not in sys.argv:
            webbrowser.open(f"http://{HOST}:{PORT}")
        return
    port = free_port(PORT)
    url = f"http://{HOST}:{port}"
    print(f"\n  {APP_NAME} is running at {url}\n  Close this window or press Ctrl+C to stop everything.\n",
          flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("app.main:app", host=HOST, port=port, log_level="warning")


if __name__ == "__main__":
    main()
