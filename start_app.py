"""Cross-laptop auto-bootstrapper & launcher for NotebookLM 簡報拆解與物件動畫微調工作台.

Always creates/uses the Python virtual environment on the local disk:
    %LOCALAPPDATA%\\nb_ppt_magic_venvs\\all_in_one
Never creates .venv inside Google Drive (G:\\) to prevent WinError 32 sync locks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
REQUIREMENTS_FILE = PROJECT_DIR / "requirements.txt"

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def get_local_venv_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "nb_ppt_magic_venvs" / "all_in_one"
    return Path.home() / ".nb_ppt_magic_venvs" / "all_in_one"


def get_venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_venv_and_deps(venv_dir: Path) -> Path:
    venv_python = get_venv_python(venv_dir)
    if not venv_python.exists():
        print("[初始化] 正在本機磁碟建立獨立 Python 環境（避開 Google Drive 同步鎖定）：")
        print(f"         {venv_dir}")
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)

    stamp_file = venv_dir / ".requirements.sha256"
    req_hash = _file_sha256(REQUIREMENTS_FILE) if REQUIREMENTS_FILE.exists() else ""
    current_hash = stamp_file.read_text(encoding="utf-8").strip() if stamp_file.exists() else ""

    if req_hash and current_hash != req_hash:
        print("[安裝套件] 偵測到首次執行或套件更新，正在安裝 requirements.txt ...")
        subprocess.run(
            [str(venv_python), "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)],
            check=True,
        )
        stamp_file.write_text(req_hash, encoding="utf-8")
        print("[安裝完成] 所有套件已準備就緒！")
    else:
        print(f"[環境就緒] 使用本機虛擬環境：{venv_dir}")

    return venv_python


_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def is_our_server_running(host: str, port: int) -> bool:
    """Return True if our server is already healthy on host:port."""
    health_url = f"http://{host}:{port}/api/health"
    try:
        with _NO_PROXY_OPENER.open(health_url, timeout=1.5) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                app_name = str(data.get("app", ""))
                return data.get("status") == "ok" and ("圖文拆剪師" in app_name or "NotebookLM" in app_name)
    except Exception:
        return False
    return False


def is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def pick_available_port(host: str, preferred_port: int) -> int:
    for p in range(preferred_port, preferred_port + 20):
        if is_port_free(host, p):
            return p
    return preferred_port


def open_browser_when_ready(url: str, health_url: str, timeout_sec: float = 25.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with _NO_PROXY_OPENER.open(health_url, timeout=1.5) as resp:
                if resp.status == 200:
                    print(f"[啟動成功] 正在自動開啟瀏覽器：{url}")
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.4)


def main() -> int:
    parser = argparse.ArgumentParser(description="啟動 圖文拆剪師：簡報 × PDF 秒改工坊")
    parser.add_argument("--host", default="127.0.0.1", help="伺服器綁定位址 (預設 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="伺服器連接埠 (預設 8000)")
    parser.add_argument("--no-browser", action="store_true", help="不自動開啟瀏覽器")
    args = parser.parse_args()

    print("=" * 64)
    print("  圖文拆剪師：簡報 × PDF 秒改工坊 (All-in-One)")
    print("=" * 64)
    print(f"專案目錄：{PROJECT_DIR}")

    # If the server is ALREADY running on the requested port, just open the browser right away!
    if is_our_server_running(args.host, args.port):
        url = f"http://localhost:{args.port}"
        print(f"[已在背景運行] 偵測到圖文拆剪師已在 {url} 啟動！")
        if not args.no_browser:
            print(f"[開啟瀏覽器] 正在為您開啟：{url}")
            webbrowser.open(url)
            time.sleep(2.0)
        return 0

    venv_dir = get_local_venv_dir()
    venv_python = ensure_venv_and_deps(venv_dir)

    port = args.port
    if not is_port_free(args.host, port):
        new_port = pick_available_port(args.host, port + 1)
        print(f"[連接埠調整] Port {port} 正被其他程式佔用，自動改用 Port {new_port}。")
        port = new_port

    url = f"http://localhost:{port}"
    health_url = f"http://127.0.0.1:{port}/api/health"

    if not args.no_browser:
        threading.Thread(
            target=open_browser_when_ready,
            args=(url, health_url),
            daemon=True,
        ).start()

    print(f"[伺服器啟動中] 請保持此視窗開啟，瀏覽器網址：{url}")
    print("               （若要關閉程式，請按 Ctrl+C 或直接關閉視窗）")

    cmd = [
        str(venv_python),
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        args.host,
        "--port",
        str(port),
    ]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(cmd, cwd=str(PROJECT_DIR), env=env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
