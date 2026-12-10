"""Entry point of the installed (PyInstaller-frozen) build of 圖文拆剪師.

Differences from start_app.py (source checkout launcher):
- No virtual environment: every dependency is bundled next to the .exe.
- workspace/ lives in a user-writable folder (%LOCALAPPDATA%\\SlideCutStudio), never in Program Files.
- uvicorn runs in-process.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

APP_FOLDER_NAME = "SlideCutStudio"


def _data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    d = Path(base) / APP_FOLDER_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    data_dir = _data_dir()
    # Must be set BEFORE importing app.main (it builds the app at import time).
    os.environ.setdefault("NBPPT_DATA_DIR", str(data_dir))
    os.environ["PYTHONUTF8"] = "1"

    import argparse

    parser = argparse.ArgumentParser(description="啟動 圖文拆剪師：簡報 × PDF 秒改工坊")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    from start_app import (  # shared helpers (proxy-safe health check, port picking)
        is_our_server_running,
        is_port_free,
        open_browser_when_ready,
        pick_available_port,
    )

    host = "127.0.0.1"
    from app import __version__

    print("=" * 64)
    print(f"  圖文拆剪師：簡報 × PDF 秒改工坊  v{__version__}")
    print("=" * 64)
    print(f"工作資料夾：{data_dir / 'workspace'}")

    if is_our_server_running(host, args.port):
        url = f"http://localhost:{args.port}"
        print(f"[已在背景運行] {url}")
        if not args.no_browser:
            webbrowser.open(url)
            time.sleep(1.5)
        return 0

    port = args.port
    if not is_port_free(host, port):
        port = pick_available_port(host, port + 1)
        print(f"[連接埠調整] 8000 已被佔用，改用 {port}")

    url = f"http://localhost:{port}"
    if not args.no_browser:
        threading.Thread(
            target=open_browser_when_ready,
            args=(url, f"http://127.0.0.1:{port}/api/health", 60.0),
            daemon=True,
        ).start()

    print(f"[伺服器啟動中] 瀏覽器網址：{url}")
    print("               使用期間請保持此視窗開啟；要結束程式請直接關閉此視窗。")

    import uvicorn

    from app.main import app

    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
