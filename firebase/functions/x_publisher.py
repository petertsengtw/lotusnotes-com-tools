"""
發文到 X（sdd7.md §4.6）。

第二階段：只有測試模式——不連 X、不需要 X 憑證，直接回傳一個 TEST- 開頭的假貼文 ID，
用來把 LINE 審核流程完整跑過一次。第三階段才會在這裡加上真正的 X API 呼叫。
"""
from __future__ import annotations

import os
import time


def mode() -> str:
    return os.environ.get("X_POST_MODE", "test")


def post(text: str, image_url: str = "", alt_text: str = "") -> dict:
    """回傳 {"ok": bool, "tweetId", "tweetUrl", "test": bool, "error"}"""
    if mode() != "test":
        return {"ok": False, "error": "尚未實作正式發文（sdd7 第三階段），請把 X_POST_MODE 設回 test"}
    print(f"x_publisher TEST post ({len(text)} chars, image={'yes' if image_url else 'no'}): {text[:80]}")
    return {"ok": True, "tweetId": f"TEST-{int(time.time())}", "tweetUrl": "", "test": True}
