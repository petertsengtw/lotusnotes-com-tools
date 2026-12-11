"""
工具網頁「特約商店申請後台」的後端（sdd8.md 第二階段）。

沿用 store/apply_review.py 呼叫的同一組 Cloud Functions admin 端點，不改後端；
這裡只把互動式 input() 流程換成回傳結構化結果，讓網頁依申請狀態顯示能做的動作。
產生同意書 PDF 仍跑 store/generate_contracts.py（要開 Word、SSH 上傳，時間較長），
由 server.py 當成一般工具執行並即時顯示輸出。

狀態流程（sdd5.md §4.8、§4.7.2）：
  pending ─核准→ approved ─產生同意書→ contract_ready ─收到店家回信→ completed
          └婉拒→ rejected                               （舊件 merchant_signed → completed）
  未結案的任何狀態都可以「結案（放棄）」→ abandoned
"""
import glob
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE_DIR = os.path.join(ROOT, "store")
if STORE_DIR not in sys.path:
    sys.path.insert(0, STORE_DIR)

_review = None


class AppError(Exception):
    """要直接顯示給使用者看的錯誤。"""


def review_module():
    """延遲載入 apply_review：它在 import 時就檢查 .env，缺設定會 SystemExit，
    不能讓整個工具網頁因此起不來。"""
    global _review
    if _review is None:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(ROOT, ".env"))
        try:
            import apply_review
        except SystemExit as e:
            raise AppError(str(e))
        _review = apply_review
    return _review


STATUS_LABELS = {
    "pending": "待審核",
    "approved": "已核准，待產生同意書",
    "contract_ready": "同意書已產生，等店家回信",
    "merchant_signed": "店家已回傳（舊件），待核對",
    "completed": "已完成",
    "rejected": "已婉拒",
    "abandoned": "已結案（放棄）",
}
# 「需要我處理」：還沒結案的狀態
OPEN_STATUSES = ("pending", "approved", "contract_ready", "merchant_signed")
COMPLETABLE_STATUSES = ("contract_ready", "merchant_signed")

PROGRESS_FIELDS = (
    ("submittedAt", "送出申請"),
    ("reviewedAt", "審核"),
    ("contractGeneratedAt", "產生同意書"),
    ("merchantSignedAt", "店家回傳用印（網頁／LINE）"),
    ("completedAt", "結案"),
)

LOCAL_COPY_DIR = os.path.join(STORE_DIR, "output", "同意書")


def _request(method: str, endpoint: str, **kwargs) -> dict:
    import requests
    review = review_module()
    try:
        resp = requests.request(method, f"{review.FUNCTIONS_BASE_URL}/{endpoint}", headers=review.HEADERS,
                                timeout=30, verify=False, **kwargs)
    except requests.RequestException as e:
        raise AppError(f"連不到 Cloud Functions：{e}")
    try:
        data = resp.json()
    except ValueError:
        data = {"ok": False, "error": resp.text[:300]}
    if resp.status_code != 200 or not data.get("ok", False):
        raise AppError(f"後端回應錯誤（HTTP {resp.status_code}）：{data.get('error') or data}")
    return data


def local_copy_path(application_id: str):
    """generate_contracts.py 另存給 Email 寄送用的同意書 PDF（檔名開頭是申請編號）。"""
    matches = sorted(glob.glob(os.path.join(LOCAL_COPY_DIR, glob.escape(application_id) + "_*.pdf")))
    return matches[-1] if matches else None


def _decorate(app: dict) -> dict:
    review = review_module()
    app = dict(app)
    status = app.get("status", "")
    app["statusLabel"] = STATUS_LABELS.get(status, status)
    app["isOpen"] = status in OPEN_STATUSES
    app["validityLabel"] = review.describe_validity(app) if app.get("contractSource") == "hospital_template" \
        else "店家制式範本（改同意書前的舊選項）"
    app["progress"] = [{"label": label, "at": review.to_taipei(app[key])}
                       for key, label in PROGRESS_FIELDS if app.get(key)]
    app["submittedLabel"] = review.to_taipei(app["submittedAt"]) if app.get("submittedAt") else ""
    app["hasLocalCopy"] = bool(local_copy_path(app.get("applicationId", "")))
    app.pop("submittedIp", None)  # 網頁上用不到
    return app


def list_applications() -> list:
    data = _request("GET", "admin_list_applications")
    apps = [_decorate(a) for a in data.get("applications", [])]
    apps.sort(key=lambda a: a.get("applicationId", ""), reverse=True)  # 新的在上面
    return apps


def get_application(application_id: str) -> dict:
    for app in _request("GET", "admin_list_applications").get("applications", []):
        if app.get("applicationId") == application_id:
            return app
    raise AppError(f"找不到申請編號 {application_id}")


def tax_id_report(application_id: str) -> str:
    from tax_id_lookup import describe
    return describe(get_application(application_id).get("taxId", ""))


def review(application_id: str, decision: str, note: str) -> dict:
    if decision not in ("approved", "rejected"):
        raise AppError("審核結果只能是核准或婉拒")
    note = (note or "").strip()
    if decision == "rejected" and not note:
        raise AppError("婉拒請填寫理由")
    if get_application(application_id).get("status") != "pending":
        raise AppError("這筆申請已經不是待審核狀態，請重新整理清單")
    return _request("POST", "admin_review_application",
                    json={"applicationId": application_id, "decision": decision, "reviewNote": note})


def complete(application_id: str) -> dict:
    status = get_application(application_id).get("status")
    if status not in COMPLETABLE_STATUSES:
        raise AppError(f"目前狀態是「{STATUS_LABELS.get(status, status)}」，只有同意書已寄出或店家已回傳的申請才能標記完成")
    return _request("POST", "admin_update_status", json={"applicationId": application_id, "status": "completed"})


def abandon(application_id: str) -> dict:
    status = get_application(application_id).get("status")
    if status not in OPEN_STATUSES:
        raise AppError(f"目前狀態是「{STATUS_LABELS.get(status, status)}」，已經結案，不能再放棄")
    return _request("POST", "admin_update_status", json={"applicationId": application_id, "status": "abandoned"})


def open_local_copy(application_id: str):
    path = local_copy_path(application_id)
    if not path:
        raise AppError("這台電腦上找不到這筆申請的同意書 PDF（store/output/同意書/）")
    os.startfile(path)


def open_local_folder():
    os.makedirs(LOCAL_COPY_DIR, exist_ok=True)
    os.startfile(LOCAL_COPY_DIR)


def open_remote_file(application_id: str, kind: str):
    """下載店家上傳的檔案到暫存資料夾並用預設程式開啟。kind：own_template（舊件店家自有
    合約書）或 merchant_signed（舊件店家在網頁／LINE 回傳的用印檔）。"""
    import requests
    if kind not in ("own_template", "merchant_signed"):
        raise AppError("檔案種類不正確")
    review = review_module()
    try:
        resp = requests.get(f"{review.FUNCTIONS_BASE_URL}/download_file",
                            params={"applicationId": application_id, "kind": kind},
                            headers=review.HEADERS, timeout=60, verify=False)
    except requests.RequestException as e:
        raise AppError(f"下載失敗：{e}")
    if resp.status_code != 200:
        raise AppError(f"下載失敗（HTTP {resp.status_code}）：{resp.text[:200]}")
    ext = review.CONTENT_TYPE_EXT.get(resp.headers.get("Content-Type", ""), "")
    with tempfile.NamedTemporaryFile("wb", suffix=ext, delete=False) as tmp:
        tmp.write(resp.content)
    os.startfile(tmp.name)
