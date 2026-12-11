"""
工具網頁伺服器（sdd8.md 第一階段）：在瀏覽器點選執行 menu.py 裡的工具。
用法: 雙擊桌面捷徑（webui/launch.pyw 會在背景啟動這支），或手動
      venv32\\Scripts\\python.exe webui\\server.py

只用 Python 標準函式庫；只聽 127.0.0.1，其他電腦連不到。選單內容直接讀 menu.py
的 MENU，新增工具仍然只要改 menu.py。

一次只執行一項工具（多數工具會用到 Lotus Notes／Word COM，同時跑容易互相卡住）。
子行程的輸出以位元組區塊即時轉送（不等換行，腳本 input() 的提示才看得到），網頁
可以送一行文字給子行程回答問題，見 sdd8.md §3。
"""
import codecs
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import menu  # noqa: E402  menu.py 只在 __main__ 時才會跑互動選單
import store_apps  # noqa: E402  與本檔同資料夾

HOST = "127.0.0.1"
PORT = int(os.getenv("WEBUI_PORT", "8765"))
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}

# 跨站請求帶自訂標頭會觸發 CORS 預檢，這裡不回應預檢，瀏覽器就不會送出（sdd8.md §5）。
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "autowork-webui"
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}

APPLICATION_ID_RE = re.compile(r"^\d{8}-\d{2}$")
GENERATE_SCRIPT = "store/generate_contracts.py"

CREATE_NO_WINDOW = 0x08000000
HEARTBEAT_SECONDS = 15


def menu_payload() -> list:
    groups, index = [], 0
    for group_name, items, *rest in menu.MENU:
        options = rest[0] if rest else {}
        entries = []
        for item in items:
            entries.append({
                "id": index,
                "title": item["title"],
                "desc": item["desc"],
                "confirm": item.get("confirm", ""),
                "prompts": [label for label, _ in item.get("prompts", [])],
                "advanced": bool(item.get("advanced")),
            })
            index += 1
        groups.append({"name": group_name, "personal": bool(options.get("personal")),
                       "page": options.get("page", ""), "items": entries})
    return groups


def build_command(item: dict, values: list) -> list:
    """跟 menu.build_command 同一套規則，只是參數值由網頁表單送來。"""
    cmd = [menu.python_exe(), "-u", item["script"], *item.get("args", [])]
    prompts = item.get("prompts", [])
    if len(values) != len(prompts):
        raise ValueError("參數數量不符")
    for (label, prefix), value in zip(prompts, values):
        value = str(value).strip()
        if not value:
            raise ValueError(f"請填寫「{label}」")
        cmd += [prefix, value] if prefix else [value]
    return cmd


class Job:
    def __init__(self, item: dict, cmd: list):
        self.id = uuid.uuid4().hex[:12]
        self.title = item["title"]
        self.command = " ".join(cmd[2:])
        self.started_at = time.time()
        self.chunks: list[str] = []
        self.returncode = None
        self.stopped = False
        self.cond = threading.Condition()

        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen(
            cmd, cwd=ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
        threading.Thread(target=self._read_output, daemon=True).start()

    @property
    def done(self) -> bool:
        return self.returncode is not None

    def _append(self, text: str):
        if text:
            with self.cond:
                self.chunks.append(text)
                self.cond.notify_all()

    def _read_output(self):
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            data = self.proc.stdout.read1(4096)
            if not data:
                break
            self._append(decoder.decode(data))
        self._append(decoder.decode(b"", final=True))
        returncode = self.proc.wait()
        with self.cond:
            self.returncode = returncode
            self.cond.notify_all()

    def send_input(self, text: str):
        if self.done:
            raise RuntimeError("工具已經結束")
        self._append(text + "\n")  # 回顯在輸出區，跟在終端機打字一樣看得到自己輸入了什麼
        self.proc.stdin.write((text + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def stop(self):
        if self.done:
            return
        self.stopped = True
        # /T 連同子行程一起結束（例如套版時開的 Word）
        subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                       capture_output=True, creationflags=CREATE_NO_WINDOW)

    def info(self) -> dict:
        return {"id": self.id, "title": self.title, "command": self.command, "done": self.done,
                "returncode": self.returncode, "stopped": self.stopped}


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
current_job_id = None


def current_job():
    job = JOBS.get(current_job_id) if current_job_id else None
    return job if job and not job.done else None


def start_job(item: dict, cmd: list) -> Job:
    """一次只跑一項；有工具在跑時丟 RuntimeError（訊息給使用者看）。"""
    global current_job_id
    with JOBS_LOCK:
        running = current_job()
        if running:
            raise RuntimeError(f"「{running.title}」還在執行，請等它結束或先中止")
        job = Job(item, cmd)
        JOBS[job.id] = job
        current_job_id = job.id
    return job


class Handler(BaseHTTPRequestHandler):
    server_version = "autowork-webui"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args))

    # ---------- 共用 ----------
    def _send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message, status=HTTPStatus.BAD_REQUEST):
        self._send_json({"ok": False, "error": message}, status)

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def _post_ok(self) -> bool:
        if not self._host_ok() or self.headers.get(CSRF_HEADER) != CSRF_VALUE:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in ALLOWED_ORIGINS

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _job_from_path(self, parts):
        return JOBS.get(parts[2]) if len(parts) >= 4 and parts[0] == "api" and parts[1] == "jobs" else None

    # ---------- GET ----------
    def do_GET(self):
        if not self._host_ok():
            return self._error("forbidden", HTTPStatus.FORBIDDEN)
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]

        if not parts:
            return self._send_static("index.html")
        if parts[0] == "static" and len(parts) == 2:
            return self._send_static(parts[1])
        if url.path == "/api/ping":
            return self._send_json({"ok": True, "app": "autowork-webui"})
        if url.path == "/api/menu":
            return self._send_json({"ok": True, "groups": menu_payload()})
        if url.path == "/api/status":
            job = current_job()
            return self._send_json({"ok": True, "job": job.info() if job else None})

        if parts[:2] == ["api", "apps"]:
            return self._apps_get(parts[2:])

        job = self._job_from_path(parts)
        if job and parts[3] == "stream":
            start = int(parse_qs(url.query).get("from", ["0"])[0] or 0)
            return self._stream(job, start)
        self._error("not_found", HTTPStatus.NOT_FOUND)

    def _send_static(self, name: str):
        ext = os.path.splitext(name)[1]
        path = os.path.join(STATIC_DIR, name)
        if ext not in STATIC_TYPES or os.path.dirname(os.path.normpath(path)) != STATIC_DIR or not os.path.isfile(path):
            return self._error("not_found", HTTPStatus.NOT_FOUND)
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", STATIC_TYPES[ext])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _stream(self, job: Job, start: int):
        """Server-Sent Events：先送 start 之後已有的輸出，再持續送新的，結束時送 end。"""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        sent = max(0, start)
        try:
            while True:
                with job.cond:
                    if sent >= len(job.chunks) and not job.done:
                        job.cond.wait(timeout=HEARTBEAT_SECONDS)
                    new = job.chunks[sent:]
                    finished = job.done
                for chunk in new:
                    self._event("out", {"text": chunk})
                sent += len(new)
                if finished and sent >= len(job.chunks):
                    self._event("end", job.info())
                    return
                if not new:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return  # 瀏覽器關掉或重新整理，工具本身繼續跑

    def _event(self, name: str, payload: dict):
        data = json.dumps(payload, ensure_ascii=False)
        self.wfile.write(f"event: {name}\ndata: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    # ---------- POST ----------
    def do_POST(self):
        if not self._post_ok():
            return self._error("forbidden", HTTPStatus.FORBIDDEN)
        try:
            body = self._read_json()
        except (ValueError, UnicodeDecodeError):
            return self._error("JSON 格式錯誤")
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]

        if url.path == "/api/run":
            try:
                item = menu.ITEMS[int(body.get("id"))]
            except (TypeError, ValueError, IndexError):
                return self._error("找不到這項工具")
            if not os.path.exists(os.path.join(ROOT, item["script"])):
                return self._error(f"找不到腳本：{item['script']}")
            try:
                cmd = build_command(item, body.get("values") or [])
            except ValueError as e:
                return self._error(str(e))
            try:
                job = start_job(item, cmd)
            except RuntimeError as e:
                return self._error(str(e), HTTPStatus.CONFLICT)
            return self._send_json({"ok": True, "job": job.info()})

        if parts[:2] == ["api", "apps"]:
            return self._apps_post(parts[2:], body)

        if url.path == "/api/shutdown":
            job = current_job()
            if job:
                return self._error(f"「{job.title}」還在執行，請先中止再關閉", HTTPStatus.CONFLICT)
            self._send_json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        job = self._job_from_path(parts)
        if not job:
            return self._error("not_found", HTTPStatus.NOT_FOUND)
        if parts[3] == "input":
            try:
                job.send_input(str(body.get("text", "")))
            except (RuntimeError, OSError) as e:
                return self._error(str(e), HTTPStatus.CONFLICT)
            return self._send_json({"ok": True})
        if parts[3] == "stop":
            job.stop()
            return self._send_json({"ok": True})
        self._error("not_found", HTTPStatus.NOT_FOUND)


def _apps_call(handler, func, *args):
    """呼叫 store_apps，把 AppError 轉成給使用者看的錯誤訊息。"""
    try:
        return func(*args), None
    except store_apps.AppError as e:
        return None, str(e)
    except Exception as e:  # noqa: BLE001  網路、COM 等非預期錯誤也要回給網頁，不能讓頁面卡住
        handler.log_message("store_apps error: %r", e)
        return None, f"發生錯誤：{e}"


def _apps_get(self, rest):
    """GET /api/apps、/api/apps/<申請編號>/taxid（sdd8.md 第二階段）。"""
    if not rest:
        apps, err = _apps_call(self, store_apps.list_applications)
        if err:
            return self._error(err, HTTPStatus.BAD_GATEWAY)
        return self._send_json({"ok": True, "applications": apps})
    if len(rest) == 2 and APPLICATION_ID_RE.match(rest[0]) and rest[1] == "taxid":
        report, err = _apps_call(self, store_apps.tax_id_report, rest[0])
        if err:
            return self._error(err, HTTPStatus.BAD_GATEWAY)
        return self._send_json({"ok": True, "report": report})
    self._error("not_found", HTTPStatus.NOT_FOUND)


def _apps_post(self, rest, body):
    if rest == ["generate"]:
        if not os.path.exists(os.path.join(ROOT, GENERATE_SCRIPT)):
            return self._error(f"找不到腳本：{GENERATE_SCRIPT}")
        item = {"title": "產生同意書 PDF"}
        try:
            job = start_job(item, [menu.python_exe(), "-u", GENERATE_SCRIPT])
        except RuntimeError as e:
            return self._error(str(e), HTTPStatus.CONFLICT)
        return self._send_json({"ok": True, "job": job.info()})
    if rest == ["open-folder"]:
        _, err = _apps_call(self, store_apps.open_local_folder)
        return self._error(err) if err else self._send_json({"ok": True})

    if len(rest) != 2 or not APPLICATION_ID_RE.match(rest[0]):
        return self._error("not_found", HTTPStatus.NOT_FOUND)
    app_id, action = rest
    if action == "review":
        result, err = _apps_call(self, store_apps.review, app_id, str(body.get("decision", "")), str(body.get("note", "")))
    elif action == "complete":
        result, err = _apps_call(self, store_apps.complete, app_id)
    elif action == "abandon":
        result, err = _apps_call(self, store_apps.abandon, app_id)
    elif action == "open":
        what = str(body.get("what", ""))
        if what == "local":
            result, err = _apps_call(self, store_apps.open_local_copy, app_id)
        else:
            result, err = _apps_call(self, store_apps.open_remote_file, app_id, what)
    else:
        return self._error("not_found", HTTPStatus.NOT_FOUND)
    if err:
        return self._error(err)
    return self._send_json({"ok": True, "result": result})


Handler._apps_get = _apps_get
Handler._apps_post = _apps_post


class Server(ThreadingHTTPServer):
    daemon_threads = True


def main():
    server = Server((HOST, PORT), Handler)
    print(f"工具網頁：http://{HOST}:{PORT}/（按 Ctrl+C 結束）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
