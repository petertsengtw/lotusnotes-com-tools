"""
英文 X 貼文：Firestore 存取與 LINE webhook 事件處理（sdd7.md §4.5～§4.7）。

狀態怎麼變由 x_review.py（純函式）決定；這裡負責：
- FirestoreStore：在 transaction 裡讀出 xPosts 文件、套用變更、寫回（同一篇同時被按兩次也只會成功一次）
- handle_event：處理通知 bot 收到的按鈕（postback）與文字指令，只接受指定審核者
- put_draft／list_posts 等：給 admin 端點（本機 x_draft.py）用

store 介面（測試時換成記憶體版）：all() / get(id) / create(id, doc) / mutate(id, fn) / delete(id)
"""
from __future__ import annotations

import os
import secrets

import x_line
import x_publisher
import x_review
from x_review import ReviewError

COLLECTION = "xPosts"


class FirestoreStore:
    def __init__(self, db):
        self.db = db
        self.col = db.collection(COLLECTION)

    def all(self) -> list[dict]:
        return [s.to_dict() for s in self.col.stream()]

    def get(self, joomla_id) -> dict | None:
        snap = self.col.document(str(joomla_id)).get()
        return snap.to_dict() if snap.exists else None

    def create(self, joomla_id, doc: dict) -> bool:
        """已存在就不覆蓋，回傳 False"""
        from google.api_core.exceptions import AlreadyExists
        try:
            self.col.document(str(joomla_id)).create(doc)
            return True
        except AlreadyExists:
            return False

    def mutate(self, joomla_id, fn) -> dict:
        from google.cloud import firestore as gcf
        ref = self.col.document(str(joomla_id))

        @gcf.transactional
        def run(tx):
            snap = ref.get(transaction=tx)
            if not snap.exists:
                raise ReviewError("找不到這篇草稿")
            doc = fn(snap.to_dict())
            tx.set(ref, doc)
            return doc

        return run(self.db.transaction())

    def delete(self, joomla_id) -> None:
        self.col.document(str(joomla_id)).delete()

    def note_webhook(self, info: dict) -> None:
        """webhook 診斷紀錄（不含訊息內容與使用者 ID），admin_list_x_posts 會一併回傳"""
        self.db.collection("xMeta").document("webhook").set(info)

    def webhook_info(self) -> dict:
        snap = self.db.collection("xMeta").document("webhook").get()
        return snap.to_dict() if snap.exists else {}


def max_posts_per_day() -> int:
    return int(os.environ.get("X_MAX_POSTS_PER_DAY", "5"))


# ── admin：本機 x_draft.py 呼叫 ─────────────────────────
def put_draft(store, payload: dict, now: float, push=x_line.push) -> dict:
    """新草稿，或「重寫」要求的新版本。
    payload: joomlaId, title, publishUp, imageUrl, sensitiveFlags, uncertainTerms,
             version{text, hashtags, altText}（或 generationFailed＋failReason）, rewrite(bool)"""
    jid = int(payload["joomlaId"])
    existing = store.get(jid)
    if existing is None:
        doc = x_review.new_doc(payload, x_review.next_short_no(store.all()), now)
        if not store.create(jid, doc):
            return {"ok": True, "result": "exists"}
        _push_doc(doc, push)
        return {"ok": True, "result": "created", "shortNo": doc["shortNo"], "status": doc["status"]}

    if not payload.get("rewrite") or existing.get("status") != "rewrite_requested":
        return {"ok": True, "result": "exists", "status": existing.get("status")}

    def apply(doc):
        if doc.get("status") != "rewrite_requested":
            raise ReviewError("狀態已改變")
        doc["sensitiveFlags"] = list(payload.get("sensitiveFlags") or [])
        doc["uncertainTerms"] = list(payload.get("uncertainTerms") or [])
        if payload.get("generationFailed"):
            doc.update(status="generation_failed", failReason=payload.get("failReason", ""))
            x_review._log(doc, now, "generation_failed", "x_draft", payload.get("failReason", ""))
            return doc
        v = payload["version"]
        return x_review.add_version(doc, v["text"], v.get("hashtags"), v.get("altText", ""), "claude", now,
                                    "x_draft", existing.get("rewriteInstruction", ""))

    doc = store.mutate(jid, apply)
    _push_doc(doc, push)
    return {"ok": True, "result": "rewritten", "shortNo": doc["shortNo"], "status": doc["status"]}


def _push_doc(doc: dict, push) -> None:
    if doc["status"] == "generation_failed":
        push([x_review.text_message(
            f"英文 X 貼文 #{doc['shortNo']} 產生失敗：{doc.get('title', '')}\n{doc.get('failReason', '')}\n"
            f"可回「重寫 {doc['shortNo']}」再試一次，或「退件 {doc['shortNo']}：原因」")])
    else:
        push([x_review.review_message(doc)])


def list_posts(store, now: float, push=x_line.push) -> list[dict]:
    """全部草稿（本機查詢、重寫佇列）；順便把超過 7 天沒處理的改成過期並提醒一次"""
    docs = store.all()
    for d in docs:
        if x_review.is_stale(d, now):
            expire_post(store, d["joomlaId"], now, "超過 7 天沒有處理", push)
    return store.all()


def expire_post(store, joomla_id, now: float, reason: str, push=x_line.push) -> dict:
    before = store.get(joomla_id)
    if before is None:
        return {"ok": False, "error": "not_found"}
    doc = store.mutate(joomla_id, lambda d: x_review.expire(d, now, "admin", reason))
    if before.get("status") != doc["status"]:
        push([x_review.text_message(f"英文 X 貼文 #{before.get('shortNo')} 已過期（{reason}）：{doc.get('title', '')}\n"
                                    f"不會再發佈。要重新產生，請在本機執行 x_draft.py --ids {joomla_id} --force")])
    return {"ok": True, "status": doc["status"]}


def repush(store, joomla_id, push=x_line.push) -> dict:
    doc = store.get(joomla_id)
    if doc is None:
        return {"ok": False, "error": "not_found"}
    if doc.get("status") not in x_review.ACTIVE:
        return {"ok": False, "error": f"status_{doc.get('status')}"}
    _push_doc(doc, push)
    return {"ok": True}


def delete_post(store, joomla_id) -> dict:
    """只能刪測試資料：真的發到 X 的紀錄不能刪（避免同一篇再發一次）"""
    doc = store.get(joomla_id)
    if doc is None:
        return {"ok": False, "error": "not_found"}
    if doc.get("status") in ("posted", "posting") and not doc.get("testPost"):
        return {"ok": False, "error": "real_post_cannot_be_deleted"}
    store.delete(joomla_id)
    return {"ok": True}


# ── LINE webhook ──────────────────────────────────────
def handle_event(store, event: dict, now: float, send=x_line.reply_or_push, publish=x_publisher.post,
                 reviewer: str | None = None) -> None:
    """只處理指定審核者的 postback 與文字訊息；其他人、其他事件一律不回應"""
    reviewer = reviewer if reviewer is not None else x_line.reviewer_id()
    user = (event.get("source") or {}).get("userId")
    _note(store, now, event, reviewer_set=bool(reviewer), user_matched=bool(reviewer) and user == reviewer)
    if not reviewer or user != reviewer:
        return
    token = event.get("replyToken", "")
    reply = lambda *msgs: send(token, [m if isinstance(m, dict) else x_review.text_message(m) for m in msgs])
    try:
        if event.get("type") == "postback":
            pb = x_review.decode_postback((event.get("postback") or {}).get("data", ""))
            if pb:
                _handle_postback(store, pb, now, user, reply, publish)
        elif event.get("type") == "message" and (event.get("message") or {}).get("type") == "text":
            cmd = x_review.parse_command(event["message"].get("text", ""))
            if cmd:
                _handle_command(store, cmd, now, user, reply)
    except ReviewError as e:
        reply(str(e))
    except Exception as e:
        _note(store, now, event, reviewer_set=True, user_matched=True, error=f"{type(e).__name__}: {e}"[:300])
        raise


def _note(store, now: float, event: dict, **info) -> None:
    """記下最後一個 webhook 事件的診斷資訊；記錄失敗不影響處理"""
    if not hasattr(store, "note_webhook"):
        return
    try:
        store.note_webhook({"at": now, "type": event.get("type", ""),
                            "postbackAction": (x_review.decode_postback((event.get("postback") or {}).get("data", ""))
                                               or {}).get("action", ""), **info})
    except Exception as e:
        print(f"x_posts._note failed: {e}")


def _fresh(store, joomla_id, now: float) -> dict:
    """取出文件；超過 7 天沒處理的先改成過期"""
    doc = store.get(joomla_id)
    if doc is None:
        raise ReviewError("找不到這篇草稿")
    if x_review.is_stale(doc, now):
        store.mutate(joomla_id, lambda d: x_review.expire(d, now, "x_line_webhook", "超過 7 天沒有處理"))
        raise ReviewError(f"#{doc.get('shortNo')} 已超過 7 天，草稿過期，不能發佈")
    return doc


def _handle_postback(store, pb: dict, now: float, user: str, reply, publish) -> None:
    jid, v, code = pb["id"], pb["v"], pb["code"]
    doc = _fresh(store, jid, now)
    no = doc.get("shortNo")

    if pb["action"] == "publish":
        new_code = secrets.token_urlsafe(9)
        doc = store.mutate(jid, lambda d: x_review.start_publish(d, v, new_code, now, user))
        reply(x_review.confirm_message(doc, new_code))

    elif pb["action"] == "cancel":
        store.mutate(jid, lambda d: x_review.cancel(d, v, code, now, user))
        reply(f"已取消，#{no} 仍在待審，要發佈請再按一次【發佈】")

    elif pb["action"] == "reject":
        if doc.get("status") in ("posted", "posting"):
            raise ReviewError(f"#{no} 已發佈或發佈中，不能退件")
        reply(f"請回覆「退件 {no}：原因」，例如「退件 {no}：涉及病人隱私」")

    elif pb["action"] == "confirm":
        today = x_review.today(now)
        posted_today = sum(1 for d in store.all()
                           if d.get("status") == "posting" or (d.get("status") == "posted" and d.get("postedDate") == today))
        if posted_today >= max_posts_per_day():
            raise ReviewError(f"今天已發佈 {posted_today} 篇，達到上限 {max_posts_per_day()} 篇，草稿保留，明天再發")
        doc = store.mutate(jid, lambda d: x_review.confirm_publish(d, v, code, now, user))
        version = x_review.current(doc)
        image_url = "" if doc["confirm"].get("noImage") else doc.get("imageUrl", "")
        try:
            result = publish(x_review.full_text(version), image_url, version.get("altText", ""))
        except Exception as e:          # 不確定有沒有發出去：記成失敗，請人到 X 確認，不自動重試
            result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        doc = store.mutate(jid, lambda d: x_review.finish_post(d, result, now, user))
        if result.get("ok") and result.get("test"):
            reply(f"✅（測試模式，沒有真的發到 X）#{no} 已模擬發佈，假貼文 ID {result.get('tweetId')}")
        elif result.get("ok"):
            note = f"\n（附圖的替代文字沒有設定成功：{result['altFailed']}）" if result.get("altFailed") else ""
            reply(f"✅ #{no} 已發佈到 X\n{result.get('tweetUrl', '')}{note}")
        elif result.get("imageFailed"):
            # 還沒發文；產生「不附圖發佈」的新確認碼，由審核者決定（不自動降級）
            new_code = secrets.token_urlsafe(9)
            doc = store.mutate(jid, lambda d: x_review.start_publish(d, d["currentVersion"], new_code, now, user,
                                                                     no_image=True))
            reply(f"⚠️ #{no} 還沒發佈：{result.get('error', '')}", x_review.confirm_message(doc, new_code))
        else:
            reply(f"❌ #{no} 發佈失敗：{result.get('error', '')}\n請先到 X 確認是否其實已經發出；"
                  f"確定沒有再按原訊息的【發佈】重試（一樣要再確認一次）")


def _resolve_short_no(store, no: int | None, now: float, publishable_only: bool = False) -> dict:
    docs = [d for d in store.all() if d.get("status") in x_review.ACTIVE]
    if no is None:
        cands = [d for d in docs if d.get("status") in x_review.PUBLISHABLE] if publishable_only else docs
        if len(cands) == 1:
            return _fresh(store, cands[0]["joomlaId"], now)
        if not cands:
            raise ReviewError("目前沒有待審的英文 X 貼文")
        raise ReviewError("目前有多篇待審，請加上編號，例如「OK " + str(cands[0]["shortNo"]) + "」；回「清單」可以看全部")
    for d in docs:
        if d.get("shortNo") == no:
            return _fresh(store, d["joomlaId"], now)
    raise ReviewError(f"找不到待審中的 #{no}，回「清單」可以看目前的編號")


def _handle_command(store, cmd, now: float, user: str, reply) -> None:
    action, no, rest = cmd
    if action == "list":
        reply(x_review.list_text(store.all()))
        return
    doc = _resolve_short_no(store, no, now, publishable_only=(action == "ok"))
    jid, no = doc["joomlaId"], doc["shortNo"]

    if action == "ok":                  # 等同按【發佈】，仍要再按【確定發佈】
        new_code = secrets.token_urlsafe(9)
        doc = store.mutate(jid, lambda d: x_review.start_publish(d, d["currentVersion"], new_code, now, user))
        reply(x_review.confirm_message(doc, new_code))
    elif action == "edit":
        if not rest:
            raise ReviewError(f"請回覆「修改 {no}：新的英文全文」")
        doc = store.mutate(jid, lambda d: x_review.edit(d, rest, now, user))
        reply(f"已存成 #{no} v{doc['currentVersion']}，舊版本的按鈕已失效", x_review.review_message(doc))
    elif action == "rewrite":
        store.mutate(jid, lambda d: x_review.request_rewrite(d, rest, now, user))
        reply(f"#{no} 已排入重寫" + (f"（指示：{rest}）" if rest else "") +
              "。下次本機排程會重寫，或在本機 menu.py 執行「英文 X 貼文：產生草稿」立即處理")
    elif action == "reject":
        store.mutate(jid, lambda d: x_review.reject(d, rest, now, user))
        reply(f"#{no} 已退件（{rest}），之後不會再出現")
