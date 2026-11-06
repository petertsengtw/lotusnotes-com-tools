"""
通知 bot（管理者自己的 LINE bot，ADMIN_NOTIFY_LINE_TOKEN）的回覆與推播，英文 X 貼文審核用（sdd7.md §4.5）。
不是店家用的「花蓮職工福利行政小組」官方帳號（那個在 line_messaging.py）。
失敗只記 log、回傳 False，不拋例外。
"""
from __future__ import annotations

import os

import requests

REPLY_URL = "https://api.line.me/v2/bot/message/reply"
PUSH_URL = "https://api.line.me/v2/bot/message/push"


def reviewer_id() -> str:
    # secret 用互動輸入設定時，值的結尾可能帶換行或空白；推播 API 會容忍，但比對使用者 ID 要完全相同
    return os.environ.get("ADMIN_NOTIFY_LINE_USER_ID", "").strip()


def _post(url: str, payload: dict) -> bool:
    token = os.environ.get("ADMIN_NOTIFY_LINE_TOKEN", "").strip()
    if not token:
        print("x_line: ADMIN_NOTIFY_LINE_TOKEN not set")
        return False
    try:
        resp = requests.post(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                             json=payload, timeout=10)
    except requests.RequestException as e:
        print(f"x_line: {url} failed: {e}")
        return False
    if resp.status_code != 200:
        print(f"x_line: {url} HTTP {resp.status_code}: {resp.text[:300]}")
        return False
    return True


def push(messages: list[dict]) -> bool:
    if not reviewer_id():
        print("x_line: ADMIN_NOTIFY_LINE_USER_ID not set")
        return False
    return _post(PUSH_URL, {"to": reviewer_id(), "messages": messages[:5]})


def reply_or_push(reply_token: str, messages: list[dict]) -> bool:
    """先用 reply（不計推播額度）；reply token 失效（例如處理太久）就改用 push"""
    if reply_token and _post(REPLY_URL, {"replyToken": reply_token, "messages": messages[:5]}):
        return True
    return push(messages)
