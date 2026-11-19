"""
英文 X 貼文的 LINE 審核邏輯（sdd7.md §4.5～§4.7）——純函式，不碰 Firestore、不連網路，方便測試。

xPosts 文件（文件 ID = 官網文章 ID）的狀態轉換都在這裡決定；x_posts.py 負責在 Firestore
transaction 裡讀出文件、呼叫這裡的函式、把結果寫回去。

發佈一定要兩步：start_publish（按【發佈】，產生一次性確認碼）→ confirm_publish（按【確定發佈】，
確認碼正確、未用過、未過期、版本是最新的，狀態才從 pending 改成 posting）。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode

import x_text

TZ = timezone(timedelta(hours=8))           # 台灣沒有日光節約，用固定時區即可
CONFIRM_SECONDS = 10 * 60                    # 【確定發佈】確認碼有效時間
DRAFT_DAYS = 7                               # 草稿多久沒處理就過期
FILL_IN_MAX = 300                            # LINE 按鈕預填輸入框（fillInText）的字數上限

# 有短編號、會出現在「清單」裡的狀態
ACTIVE = ("pending", "posting", "post_failed", "rewrite_requested", "generation_failed")
PUBLISHABLE = ("pending", "post_failed")     # 可以按【發佈】的狀態（發佈失敗要重試也要重新確認）

STATUS_LABEL = {
    "pending": "待審", "posting": "發佈中", "posted": "已發佈", "post_failed": "發佈失敗",
    "rejected": "已退件", "rewrite_requested": "等待重寫", "generation_failed": "產生失敗", "expired": "已過期",
}


class ReviewError(Exception):
    """不能執行這個動作，訊息直接回覆給審核者"""


# ── 時間 ──────────────────────────────────────────────
def fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%m/%d %H:%M")


def today(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d")


# ── 版本與全文 ─────────────────────────────────────────
def current(doc: dict) -> dict:
    return doc["versions"][doc["currentVersion"] - 1]


def full_text(version: dict) -> str:
    return x_text.compose_post(version["text"], version.get("hashtags") or [])


def make_version(number: int, text: str, hashtags, alt_text: str, source: str, now: float, note: str = "") -> dict:
    full = x_text.compose_post(text, hashtags or [])
    return {
        "v": number, "text": text.strip(), "hashtags": list(hashtags or []), "altText": alt_text or "",
        "weighted": x_text.weighted_length(full), "problems": x_text.check_post(full),
        "source": source, "createdAt": now, "note": note,
    }


def _log(doc: dict, now: float, action: str, by: str, note: str = "") -> None:
    doc.setdefault("history", []).append(
        {"at": now, "action": action, "by": by, "version": doc.get("currentVersion"), "note": note})
    doc["updatedAt"] = now


# ── 建立與新版本 ───────────────────────────────────────
def new_doc(payload: dict, short_no: int, now: float) -> dict:
    """本機 x_draft.py 送來的新草稿。payload 欄位見 x_posts.put_draft"""
    doc = {
        "joomlaId": int(payload["joomlaId"]), "title": payload.get("title", ""),
        "publishUp": payload.get("publishUp", ""), "imageUrl": payload.get("imageUrl", ""),
        "sensitiveFlags": list(payload.get("sensitiveFlags") or []),
        "uncertainTerms": list(payload.get("uncertainTerms") or []),
        "shortNo": short_no, "versions": [], "currentVersion": 0, "confirm": None,
        "createdAt": now, "history": [],
    }
    if payload.get("generationFailed"):
        doc.update(status="generation_failed", failReason=payload.get("failReason", ""),
                   expiresAt=now + DRAFT_DAYS * 86400)
        _log(doc, now, "generation_failed", "x_draft", payload.get("failReason", ""))
        return doc
    v = payload["version"]
    return add_version(doc, v["text"], v.get("hashtags"), v.get("altText", ""), "claude", now, "x_draft")


def add_version(doc: dict, text: str, hashtags, alt_text: str, source: str, now: float, by: str,
                note: str = "") -> dict:
    """新增一個版本（Claude 重寫或 LINE 修改），狀態回到待審，舊版本的按鈕全部失效"""
    version = make_version(len(doc["versions"]) + 1, text, hashtags, alt_text, source, now, note)
    doc["versions"].append(version)
    doc["currentVersion"] = version["v"]
    doc["status"] = "pending"
    doc["confirm"] = None
    doc["expiresAt"] = now + DRAFT_DAYS * 86400
    doc.pop("rewriteInstruction", None)
    _log(doc, now, "new_version", by, f"{source}；{'；'.join(version['problems'])}" if version["problems"] else source)
    return doc


def edit(doc: dict, text: str, now: float, by: str) -> dict:
    """LINE 上「修改 N：全文」。超過字數或含網址就不存，回覆原因"""
    if doc["status"] not in PUBLISHABLE:
        raise ReviewError(f"#{doc.get('shortNo')} 目前是「{STATUS_LABEL.get(doc['status'], doc['status'])}」，不能修改")
    text = text.strip()
    problems = x_text.check_post(text)
    if problems:
        raise ReviewError("沒有存成新版本：" + "；".join(problems))
    # LINE 上改的是完整貼文，hashtag 也寫在全文裡，所以這個版本不另外附 hashtag
    return add_version(doc, text, [], current(doc)["altText"] if doc["versions"] else "", "line", now, by)


# ── 發佈兩步驟 ─────────────────────────────────────────
def _check_publishable(doc: dict, version: int, now: float) -> None:
    no = doc.get("shortNo")
    if doc["status"] == "posted":
        raise ReviewError(f"#{no} 已經發佈過了")
    if doc["status"] == "posting":
        raise ReviewError(f"#{no} 正在發佈中，請稍候")
    if doc["status"] not in PUBLISHABLE:
        raise ReviewError(f"#{no} 目前是「{STATUS_LABEL.get(doc['status'], doc['status'])}」，不能發佈")
    if version != doc["currentVersion"]:
        raise ReviewError(f"這不是最新版本，請看 #{no} v{doc['currentVersion']}")
    if now > doc.get("expiresAt", 0):
        raise ReviewError(f"#{no} 已超過 {DRAFT_DAYS} 天，草稿過期")
    problems = x_text.check_post(full_text(current(doc)))   # 每次都重算，不信任存的結果
    if problems:
        raise ReviewError("不能發佈：" + "；".join(problems) + f"。請用「修改 {no}：全文」修正")


def start_publish(doc: dict, version: int, code: str, now: float, by: str, no_image: bool = False) -> dict:
    """按【發佈】：只產生一次性確認碼，不發文。no_image：圖片上傳失敗後，審核者選擇不附圖發佈
    （記在雲端的確認碼裡，不從按鈕資料判斷）"""
    _check_publishable(doc, version, now)
    doc["confirm"] = {"code": code, "version": version, "expiresAt": now + CONFIRM_SECONDS, "used": False,
                      "noImage": bool(no_image)}
    _log(doc, now, "start_publish", by, "不附圖" if no_image else "")
    return doc


def confirm_publish(doc: dict, version: int, code: str, now: float, by: str) -> dict:
    """按【確定發佈】：全部檢查通過才把狀態改成 posting（呼叫端接著發文）"""
    _check_publishable(doc, version, now)
    c = doc.get("confirm") or {}
    if not c or c.get("code") != code or c.get("version") != version:
        raise ReviewError(f"這個確認按鈕已失效，請重新按 #{doc.get('shortNo')} 的【發佈】")
    if c.get("used"):
        raise ReviewError(f"這個確認按鈕已經用過了")
    if now > c.get("expiresAt", 0):
        raise ReviewError(f"確認已超過 10 分鐘失效，請重新按 #{doc.get('shortNo')} 的【發佈】")
    c["used"] = True
    doc["status"] = "posting"
    _log(doc, now, "confirm_publish", by)
    return doc


def cancel(doc: dict, version: int, code: str, now: float, by: str) -> dict:
    c = doc.get("confirm") or {}
    if c.get("code") == code and not c.get("used"):
        doc["confirm"] = None
        _log(doc, now, "cancel", by)
    return doc


def finish_post(doc: dict, result: dict, now: float, by: str) -> dict:
    """發文結果寫回。result: {"ok": bool, "tweetId", "tweetUrl", "test": bool, "error"}"""
    if result.get("ok"):
        doc.update(status="posted", tweetId=result.get("tweetId", ""), tweetUrl=result.get("tweetUrl", ""),
                   postedAt=now, postedDate=today(now), postedBy=by, testPost=bool(result.get("test")),
                   altFailed=result.get("altFailed", ""))
        _log(doc, now, "posted", by, "測試模式" if result.get("test") else result.get("tweetId", ""))
    elif result.get("imageFailed"):
        # 圖片階段就失敗，還沒發文：回到待審，由審核者決定要不要不附圖發佈
        doc.update(status="pending", confirm=None, imageError=result.get("error", ""))
        _log(doc, now, "image_failed", by, result.get("error", ""))
    else:
        doc.update(status="post_failed", postError=result.get("error", ""))
        _log(doc, now, "post_failed", by, result.get("error", ""))
    return doc


# ── 退件、重寫、過期 ───────────────────────────────────
def reject(doc: dict, reason: str, now: float, by: str) -> dict:
    if doc["status"] in ("posted", "posting"):
        raise ReviewError(f"#{doc.get('shortNo')} 已發佈或發佈中，不能退件")
    if not reason.strip():
        raise ReviewError(f"請回覆「退件 {doc.get('shortNo')}：原因」")
    doc.update(status="rejected", rejectReason=reason.strip(), confirm=None)
    _log(doc, now, "rejected", by, reason.strip())
    return doc


def request_rewrite(doc: dict, instruction: str, now: float, by: str) -> dict:
    if doc["status"] not in ("pending", "post_failed", "generation_failed"):
        raise ReviewError(f"#{doc.get('shortNo')} 目前是「{STATUS_LABEL.get(doc['status'], doc['status'])}」，不能重寫")
    doc.update(status="rewrite_requested", rewriteInstruction=instruction.strip(), confirm=None)
    _log(doc, now, "rewrite_requested", by, instruction.strip())
    return doc


def is_stale(doc: dict, now: float) -> bool:
    return doc.get("status") in ("pending", "generation_failed") and now > doc.get("expiresAt", float("inf"))


def expire(doc: dict, now: float, by: str, reason: str = "") -> dict:
    if doc.get("status") in ("posted", "posting", "rejected", "expired"):
        return doc
    doc.update(status="expired", confirm=None, expireReason=reason)
    _log(doc, now, "expired", by, reason)
    return doc


def next_short_no(docs) -> int:
    """待審中的短編號不重複：取目前未結案文件沒用到的最小正整數"""
    used = {d.get("shortNo") for d in docs if d.get("status") in ACTIVE}
    n = 1
    while n in used:
        n += 1
    return n


# ── LINE 文字指令 ──────────────────────────────────────
_CMD = re.compile(r'^(OK|ok|Ok|oK|修改|重寫|退件|清單)\s*(\d+)?$')


def parse_command(text: str):
    """回傳 (動作, 短編號或 None, 冒號後的內容) 或 None（不是指令）
    動作：ok／edit／rewrite／reject／list。冒號全形半形都可以；修改的內容原樣保留"""
    text = (text or "").strip()
    m = re.search(r'[:：]', text)
    head, rest = (text[:m.start()], text[m.end():].strip()) if m else (text, "")
    head = unicodedata.normalize("NFKC", head).strip()
    cm = _CMD.match(head)
    if not cm:
        return None
    word, num = cm.group(1), cm.group(2)
    action = {"修改": "edit", "重寫": "rewrite", "退件": "reject", "清單": "list"}.get(word, "ok")
    if action == "list":
        return ("list", None, "") if not m and not num else None
    if action == "edit" and (not num or not rest):
        return ("edit", int(num) if num else None, "")
    return (action, int(num) if num else None, rest)


# ── postback 資料 ──────────────────────────────────────
def encode_postback(action: str, joomla_id: int, version: int, code: str = "") -> str:
    data = {"x": action, "id": joomla_id, "v": version}
    if code:
        data["c"] = code
    return urlencode(data)


def decode_postback(data: str):
    q = {k: v[0] for k, v in parse_qs(data or "").items()}
    if q.get("x") not in ("publish", "confirm", "cancel", "reject", "edit"):
        return None
    try:
        return {"action": q["x"], "id": int(q["id"]), "v": int(q["v"]), "code": q.get("c", "")}
    except (KeyError, ValueError):
        return None


# ── LINE 訊息 ──────────────────────────────────────────
def _txt(text, **kw):
    return {"type": "text", "text": text or " ", "wrap": True, **kw}


def edit_fill_text(no: int, full: str) -> str:
    """【修改】按鈕預填到輸入框的文字；超過 LINE 上限時只填指令開頭（超過的話整則訊息會被 LINE 拒收）"""
    fill = f"修改 {no}：{full}"
    return fill if len(fill.encode("utf-16-le")) // 2 <= FILL_IN_MAX else f"修改 {no}："


def review_message(doc: dict) -> dict:
    """待審草稿的 Flex 訊息：全文＋【發佈】【修改】【退件】；不合格（超過字數、含網址）不附【發佈】"""
    v, no = current(doc), doc["shortNo"]
    full = full_text(v)
    problems = x_text.check_post(full)
    body = [_txt(f"英文 X 貼文待審 #{no}", weight="bold", size="lg")]
    if doc.get("sensitiveFlags"):
        body.append(_txt("⚠️ " + "；".join(doc["sensitiveFlags"]), size="xs", color="#C0392B"))
    body.append(_txt(f"原文：{doc.get('title', '')}（官網 {doc['joomlaId']}）", size="sm", color="#555555"))
    if doc.get("uncertainTerms"):
        terms = "、".join(f"{t.get('source')} → {t.get('used')}" for t in doc["uncertainTerms"])
        body.append(_txt(f"不確定譯名：{terms}", size="xs", color="#B9770E"))
    body += [{"type": "separator", "margin": "md"}, _txt(full, size="md", margin="md"),
             {"type": "separator", "margin": "md"}]
    image = "有" if doc.get("imageUrl") else "無"
    body.append(_txt(f"字數 {x_text.weighted_length(full)}/{x_text.MAX_WEIGHTED_LENGTH}｜附圖：{image}",
                     size="xs", color="#555555", margin="md"))
    if doc.get("imageUrl") and v.get("altText"):
        body.append(_txt(f"alt text：{v['altText']}", size="xxs", color="#888888"))
    body.append(_txt(f"版本 v{v['v']}（{'Claude' if v['source'] == 'claude' else 'LINE 修改'}）｜"
                     f"{fmt_time(doc['expiresAt'])} 前有效", size="xs", color="#555555"))
    if problems:
        body.append(_txt("❌ " + "；".join(problems) + f"。請用「修改 {no}：全文」修正", size="sm", color="#C0392B"))
    buttons = []
    if not problems:
        buttons.append({"type": "button", "style": "primary", "height": "sm",
                        "action": {"type": "postback", "label": "發佈", "displayText": f"發佈 #{no}",
                                   "data": encode_postback("publish", doc["joomlaId"], v["v"])}})
    buttons.append({"type": "button", "style": "secondary", "height": "sm",
                    "action": {"type": "postback", "label": "修改", "displayText": f"修改 #{no}",
                               "data": encode_postback("edit", doc["joomlaId"], v["v"]),
                               "inputOption": "openKeyboard", "fillInText": edit_fill_text(no, full)}})
    buttons.append({"type": "button", "style": "secondary", "height": "sm",
                    "action": {"type": "postback", "label": "退件", "displayText": f"退件 #{no}",
                               "data": encode_postback("reject", doc["joomlaId"], v["v"])}})
    return {
        "type": "flex",
        "altText": f"英文 X 貼文待審 #{no}：{doc.get('title', '')}"[:400],
        "contents": {"type": "bubble",
                     "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
                     "footer": {"type": "box", "layout": "horizontal", "spacing": "sm", "contents": buttons}},
    }


def confirm_message(doc: dict, code: str) -> dict:
    no, v = doc["shortNo"], doc["currentVersion"]
    no_image = bool((doc.get("confirm") or {}).get("noImage"))
    if no_image:
        text = f"#{no} 圖片上傳失敗，要改成不附圖發佈嗎？發出後無法收回。（10 分鐘內有效）"
        label = "不附圖發佈"
    else:
        text = f"確定要把 #{no}（v{v}）發佈到醫院 X 帳號嗎？發出後無法收回。（10 分鐘內有效）"
        label = "確定發佈"
    return {
        "type": "template",
        "altText": text[:400],
        "template": {
            "type": "confirm",
            "text": text[:240],
            "actions": [
                {"type": "postback", "label": label, "displayText": f"{label} #{no}",
                 "data": encode_postback("confirm", doc["joomlaId"], v, code)},
                {"type": "postback", "label": "取消", "displayText": "取消",
                 "data": encode_postback("cancel", doc["joomlaId"], v, code)},
            ],
        },
    }


def text_message(text: str) -> dict:
    return {"type": "text", "text": text[:4900]}


def list_text(docs) -> str:
    active = sorted((d for d in docs if d.get("status") in ACTIVE), key=lambda d: d.get("shortNo", 0))
    if not active:
        return "目前沒有待審的英文 X 貼文"
    lines = ["英文 X 貼文（未結案）："]
    for d in active:
        lines.append(f"#{d['shortNo']} [{STATUS_LABEL.get(d['status'], d['status'])}] v{d.get('currentVersion', 0)} "
                     f"{d.get('title', '')}")
    lines.append("\n指令：OK N／修改 N：全文／重寫 N：指示／退件 N：原因")
    return "\n".join(lines)
