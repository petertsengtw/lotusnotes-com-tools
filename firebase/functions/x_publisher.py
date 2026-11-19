"""
發文到 X（sdd7.md §4.6）。只在 x_line_webhook 的【確定發佈】這一步被呼叫。

X_POST_MODE（firebase/functions/.env）：
  test（預設）：不連 X、不需要憑證，回傳 TEST- 開頭的假貼文 ID，用來測試 LINE 審核流程
  live         ：用 OAuth 1.0a 使用者情境（醫院帳號在 X 開發者後台產生的四組金鑰）真的發文

憑證（Cloud Functions secret）：X_API_KEY、X_API_SECRET（App 的 Consumer Keys）、
X_ACCESS_TOKEN、X_ACCESS_TOKEN_SECRET（醫院帳號的 Access Token，需用 Read and write 權限產生）

流程：取得摘要圖片（優先用本機預先存到雲端的那份；雲端主機連不上官網）
→ 上傳到 X（v2 media/upload）→ 設 alt text（v2 media/metadata）
→ 發文（v2 POST /2/tweets）。圖片讀取或上傳失敗時**不發文**，回傳 image_failed，
由審核者決定要不要改成不附圖發佈（不自動降級）。alt text 設定失敗不擋發文，只在回覆中註明。
"""
from __future__ import annotations

import os
import time

import requests

UPLOAD_URL = "https://api.x.com/2/media/upload"
METADATA_URL = "https://api.x.com/2/media/metadata"
TWEET_URL = "https://api.x.com/2/tweets"
ME_URL = "https://api.x.com/2/users/me"
MAX_IMAGE_BYTES = 5 * 1024 * 1024          # X 圖片上限 5 MB
TIMEOUT = 30


def mode() -> str:
    return os.environ.get("X_POST_MODE", "test").strip()


def _auth():
    from requests_oauthlib import OAuth1
    keys = [os.environ.get(k, "").strip() for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")]
    if not all(keys):
        raise RuntimeError("X 憑證沒有設定齊全（X_API_KEY／X_API_SECRET／X_ACCESS_TOKEN／X_ACCESS_TOKEN_SECRET）")
    return OAuth1(*keys)


def _error(resp) -> str:
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}: {resp.text[:200]}"
    detail = data.get("detail") or data.get("title") or ""
    if not detail and data.get("errors"):
        detail = "; ".join(str(e.get("message") or e.get("detail") or e) for e in data["errors"])
    return f"HTTP {resp.status_code}: {detail or str(data)[:200]}"


def whoami(http=requests) -> dict:
    """憑證屬於哪個 X 帳號（發文前確認不是發錯帳號）"""
    resp = http.get(ME_URL, auth=_auth(), timeout=TIMEOUT)
    if resp.status_code != 200:
        return {"ok": False, "error": _error(resp)}
    d = resp.json().get("data") or {}
    return {"ok": True, "id": d.get("id"), "username": d.get("username"), "name": d.get("name")}


def _upload_image(auth, image_url: str, http, image_bytes: bytes | None = None) -> str:
    content = image_bytes
    if content is None:
        img = http.get(image_url, timeout=TIMEOUT)
        if img.status_code != 200:
            raise RuntimeError(f"讀取官網圖片失敗 HTTP {img.status_code}")
        content = img.content
    if len(content) > MAX_IMAGE_BYTES:
        raise RuntimeError(f"圖片 {len(content) // 1024} KB 超過 X 上限 5 MB")
    resp = http.post(UPLOAD_URL, auth=auth, files={"media": content},
                     data={"media_category": "tweet_image"}, timeout=TIMEOUT)
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"上傳圖片到 X 失敗 {_error(resp)}")
    media_id = (resp.json().get("data") or {}).get("id")
    if not media_id:
        raise RuntimeError("上傳圖片到 X 沒有回傳 media_id")
    return media_id


def post(text: str, image_url: str = "", alt_text: str = "", http=requests, image_bytes: bytes | None = None) -> dict:
    """image_bytes：雲端預存的圖片，有的話就不連官網。
    回傳 {"ok", "tweetId", "tweetUrl", "test", "error", "imageFailed", "altFailed"}"""
    if mode() == "test":
        print(f"x_publisher TEST post ({len(text)} chars, image={'yes' if image_url else 'no'}): {text[:80]}")
        return {"ok": True, "tweetId": f"TEST-{int(time.time())}", "tweetUrl": "", "test": True}
    if mode() != "live":
        return {"ok": False, "error": f"X_POST_MODE={mode()} 不是 test 或 live"}

    try:
        auth = _auth()
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}

    body = {"text": text}
    alt_failed = ""
    if image_url:
        try:
            media_id = _upload_image(auth, image_url, http, image_bytes)
        except Exception as e:
            # 還沒發文，不會有重複發文的問題；交給審核者決定要不要不附圖發佈
            return {"ok": False, "imageFailed": True, "error": str(e)[:300]}
        if alt_text:
            try:
                r = http.post(METADATA_URL, auth=auth, timeout=TIMEOUT,
                              json={"id": media_id, "metadata": {"alt_text": {"text": alt_text[:1000]}}})
                if r.status_code not in (200, 201):
                    alt_failed = _error(r)
            except requests.RequestException as e:
                alt_failed = str(e)[:200]
        body["media"] = {"media_ids": [media_id]}

    try:
        resp = http.post(TWEET_URL, auth=auth, json=body, timeout=TIMEOUT)
    except requests.RequestException as e:
        # 逾時等情況不確定是否已發出：記成失敗、請人到 X 確認，不自動重試
        return {"ok": False, "error": f"連線錯誤（不確定是否已發出）：{e}"[:300]}
    if resp.status_code not in (200, 201):
        return {"ok": False, "error": _error(resp)}
    tweet_id = (resp.json().get("data") or {}).get("id", "")
    return {"ok": True, "tweetId": tweet_id, "tweetUrl": f"https://x.com/i/web/status/{tweet_id}",
            "test": False, "altFailed": alt_failed}
