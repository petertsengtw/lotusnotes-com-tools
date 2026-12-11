"""
桌面捷徑的進入點（sdd8.md §3）：用 pythonw 執行，不會出現終端機視窗。
工具網頁伺服器沒在跑就在背景啟動，然後開啟瀏覽器；已經在跑就只開瀏覽器。

伺服器的輸出／錯誤寫到 webui/server.log，開不起來時看這個檔案。
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser

WEBUI_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(WEBUI_DIR)
PORT = int(os.getenv("WEBUI_PORT", "8765"))
URL = f"http://127.0.0.1:{PORT}/"
LOG_PATH = os.path.join(WEBUI_DIR, "server.log")

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def server_running() -> bool:
    try:
        with urllib.request.urlopen(URL + "api/ping", timeout=1) as resp:
            return json.loads(resp.read().decode("utf-8")).get("app") == "autowork-webui"
    except (OSError, ValueError):
        return False


def pythonw_exe() -> str:
    venv_pythonw = os.path.join(ROOT, "venv32", "Scripts", "pythonw.exe")
    return venv_pythonw if os.path.exists(venv_pythonw) else sys.executable


def start_server():
    log = open(LOG_PATH, "a", encoding="utf-8")
    log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 啟動 =====\n")
    log.flush()
    subprocess.Popen(
        [pythonw_exe(), os.path.join(WEBUI_DIR, "server.py")],
        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1"),
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
        close_fds=True,
    )


def main():
    if not server_running():
        start_server()
        for _ in range(40):
            time.sleep(0.25)
            if server_running():
                break
    webbrowser.open(URL)


if __name__ == "__main__":
    main()
