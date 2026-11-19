"""英文 X 貼文 LINE 審核流程（x_review.py、x_posts.py）的測試，用記憶體版 store 取代 Firestore"""
import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import x_posts
import x_review
import x_text

REVIEWER = "Ureviewer"
T0 = 1_800_000_000.0


class MemoryStore:
    def __init__(self):
        self.docs = {}
        self.candidate_doc = {}
        self.images = {}

    def put_image(self, jid, doc):
        self.images[str(jid)] = doc

    def image(self, jid):
        return (self.images.get(str(jid)) or {}).get("data")

    def candidates(self):
        return copy.deepcopy(self.candidate_doc)

    def mutate_candidates(self, fn):
        self.candidate_doc = copy.deepcopy(fn(copy.deepcopy(self.candidate_doc)))
        return copy.deepcopy(self.candidate_doc)

    def all(self):
        return [copy.deepcopy(d) for d in self.docs.values()]

    def get(self, jid):
        d = self.docs.get(str(jid))
        return copy.deepcopy(d) if d else None

    def create(self, jid, doc):
        if str(jid) in self.docs:
            return False
        self.docs[str(jid)] = copy.deepcopy(doc)
        return True

    def mutate(self, jid, fn):
        if str(jid) not in self.docs:
            raise x_review.ReviewError("找不到這篇草稿")
        doc = fn(copy.deepcopy(self.docs[str(jid)]))   # fn 拋例外時不寫回，等同 transaction rollback
        self.docs[str(jid)] = copy.deepcopy(doc)
        return copy.deepcopy(doc)

    def delete(self, jid):
        self.docs.pop(str(jid), None)


class Harness:
    def __init__(self):
        self.store = MemoryStore()
        self.pushed, self.replies, self.posts = [], [], []
        self.publish_result = None

    def push(self, messages):
        self.pushed.append(messages)
        return True

    def send(self, token, messages):
        self.replies.append(messages)
        return True

    def publish(self, text, image_url, alt):
        self.posts.append(text)
        return self.publish_result or {"ok": True, "tweetId": "TEST-1", "tweetUrl": "", "test": True}

    def put(self, jid=4740, text="Hualien Tzu Chi Hospital hosted a forum.", now=T0, **extra):
        payload = {"joomlaId": jid, "title": f"標題{jid}", "imageUrl": "https://x/img.jpg",
                   "sensitiveFlags": [], "uncertainTerms": [],
                   "version": {"text": text, "hashtags": [], "altText": "A photo."}, **extra}
        return x_posts.put_draft(self.store, payload, now, push=self.push)

    def event(self, ev, now=T0, user=REVIEWER):
        ev = {"replyToken": "r", "source": {"userId": user}, **ev}
        x_posts.handle_event(self.store, ev, now, send=self.send, publish=self.publish, reviewer=REVIEWER)
        return self.replies[-1] if self.replies else None

    def postback(self, data, now=T0, user=REVIEWER):
        return self.event({"type": "postback", "postback": {"data": data}}, now, user)

    def text(self, text, now=T0, user=REVIEWER):
        return self.event({"type": "message", "message": {"type": "text", "text": text}}, now, user)

    def last_text(self):
        return self.replies[-1][-1].get("text", "")

    def press_publish(self, jid=4740, v=1, now=T0):
        msgs = self.postback(x_review.encode_postback("publish", jid, v), now)
        if msgs[0]["type"] != "template":
            return None
        return x_review.decode_postback(msgs[0]["template"]["actions"][0]["data"])["code"]


def doc_of(h, jid=4740):
    return h.store.get(jid)


# ── 建立草稿與推播 ─────────────────────────────────────
def test_put_creates_and_pushes_review_message():
    h = Harness()
    r = h.put()
    assert r["result"] == "created" and r["shortNo"] == 1
    msg = h.pushed[0][0]
    assert msg["type"] == "flex"
    labels = [b["action"]["label"] for b in msg["contents"]["footer"]["contents"]]
    assert labels == ["發佈", "修改", "退件"]


def test_put_twice_does_not_duplicate():
    h = Harness()
    h.put()
    assert h.put()["result"] == "exists"
    assert len(h.pushed) == 1


def test_short_numbers_unique_and_reused():
    h = Harness()
    h.put(1)
    h.put(2)
    assert doc_of(h, 2)["shortNo"] == 2
    h.text("退件 1：測試")
    h.put(3)
    assert doc_of(h, 3)["shortNo"] == 1      # 1 號已結案，可以重用


def test_over_length_draft_has_no_publish_button_and_cannot_publish():
    h = Harness()
    h.put(text="a" * 300)
    labels = [b["action"]["label"] for b in h.pushed[0][0]["contents"]["footer"]["contents"]]
    assert labels == ["修改", "退件"]
    msgs = h.postback(x_review.encode_postback("publish", 4740, 1))
    assert "不能發佈" in msgs[0]["text"]


# ── 【修改】按鈕 ───────────────────────────────────────
def edit_action(message):
    return next(b["action"] for b in message["contents"]["footer"]["contents"] if b["action"]["label"] == "修改")


def test_edit_button_prefills_current_text():
    h = Harness()
    h.put()
    action = edit_action(h.pushed[0][0])
    assert action["inputOption"] == "openKeyboard"
    assert action["fillInText"] == "修改 1：Hualien Tzu Chi Hospital hosted a forum."
    assert x_review.decode_postback(action["data"])["action"] == "edit"


def test_edit_button_never_exceeds_line_limit():
    h = Harness()
    h.put(text="a" * 400)
    assert edit_action(h.pushed[0][0])["fillInText"] == "修改 1："


def test_longest_valid_post_is_fully_prefilled():
    h = Harness()
    text = "a" * x_text.MAX_WEIGHTED_LENGTH
    h.put(text=text)
    assert edit_action(h.pushed[0][0])["fillInText"] == f"修改 1：{text}"


def test_edit_button_replies_copyable_text_and_changes_nothing():
    h = Harness()
    h.put()
    before = doc_of(h)
    msgs = h.postback(x_review.encode_postback("edit", 4740, 1))
    assert msgs[1]["text"] == "修改 1：Hualien Tzu Chi Hospital hosted a forum."
    assert doc_of(h) == before and h.posts == []


def test_prefilled_text_can_be_sent_back_as_new_version():
    h = Harness()
    h.put()
    fill = edit_action(h.pushed[0][0])["fillInText"]
    h.text(fill.replace("a forum", "an international forum"))
    d = doc_of(h)
    assert d["currentVersion"] == 2 and "international forum" in x_review.current(d)["text"]
    assert h.posts == []


def test_edit_button_on_old_version_is_rejected():
    h = Harness()
    h.put()
    h.text("修改 1：A corrected post.")
    msgs = h.postback(x_review.encode_postback("edit", 4740, 1))
    assert "不是最新版本" in msgs[0]["text"]


def test_edit_button_after_rejection_is_refused():
    h = Harness()
    h.put()
    h.text("退件 1：測試")
    msgs = h.postback(x_review.encode_postback("edit", 4740, 1))
    assert "不能修改" in msgs[0]["text"]


def test_edit_button_ignored_for_non_reviewer():
    h = Harness()
    h.put()
    h.postback(x_review.encode_postback("edit", 4740, 1), user="Ustranger")
    assert h.replies == []


def test_url_in_draft_blocks_publish():
    h = Harness()
    h.put(text="More at hlm.tzuchi.com.tw today.")
    assert h.press_publish() is None
    assert "含網址" in h.last_text()


# ── 發佈兩步驟 ─────────────────────────────────────────
def test_publish_requires_confirm():
    h = Harness()
    h.put()
    code = h.press_publish()
    assert code and h.posts == []                      # 只按【發佈】不會發文
    assert doc_of(h)["status"] == "pending"
    h.postback(x_review.encode_postback("confirm", 4740, 1, code), now=T0 + 60)
    assert h.posts == ["Hualien Tzu Chi Hospital hosted a forum."]
    d = doc_of(h)
    assert d["status"] == "posted" and d["testPost"] and d["tweetId"] == "TEST-1"
    assert "測試模式" in h.last_text()


def test_double_confirm_posts_once():
    h = Harness()
    h.put()
    code = h.press_publish()
    data = x_review.encode_postback("confirm", 4740, 1, code)
    h.postback(data)
    h.postback(data)
    assert len(h.posts) == 1
    assert "已經發佈" in h.last_text()


def test_confirm_code_expires_after_10_minutes():
    h = Harness()
    h.put()
    code = h.press_publish()
    h.postback(x_review.encode_postback("confirm", 4740, 1, code), now=T0 + 601)
    assert h.posts == [] and "失效" in h.last_text()


def test_wrong_or_old_code_rejected():
    h = Harness()
    h.put()
    old = h.press_publish()
    new = h.press_publish()
    h.postback(x_review.encode_postback("confirm", 4740, 1, old))
    assert h.posts == [] and "失效" in h.last_text()
    h.postback(x_review.encode_postback("confirm", 4740, 1, "forged"))
    assert h.posts == []
    h.postback(x_review.encode_postback("confirm", 4740, 1, new))
    assert len(h.posts) == 1


def test_cancel_invalidates_code():
    h = Harness()
    h.put()
    code = h.press_publish()
    h.postback(x_review.encode_postback("cancel", 4740, 1, code))
    assert "已取消" in h.last_text()
    h.postback(x_review.encode_postback("confirm", 4740, 1, code))
    assert h.posts == []


def test_non_reviewer_is_ignored():
    h = Harness()
    h.put()
    assert h.postback(x_review.encode_postback("publish", 4740, 1), user="Ustranger") is None
    assert h.text("清單", user="Ustranger") is None
    assert h.replies == [] and doc_of(h)["confirm"] is None


def test_post_failure_records_and_allows_confirmed_retry():
    h = Harness()
    h.put()
    h.publish_result = {"ok": False, "error": "timeout"}
    code = h.press_publish()
    h.postback(x_review.encode_postback("confirm", 4740, 1, code))
    assert doc_of(h)["status"] == "post_failed" and "到 X 確認" in h.last_text()
    h.publish_result = None
    code = h.press_publish()
    h.postback(x_review.encode_postback("confirm", 4740, 1, code))
    assert doc_of(h)["status"] == "posted" and len(h.posts) == 2


def test_publisher_exception_marks_failed():
    h = Harness()
    h.put()

    def boom(*a):
        raise RuntimeError("network")
    h.publish = boom
    code = h.press_publish()
    h.postback(x_review.encode_postback("confirm", 4740, 1, code))
    assert doc_of(h)["status"] == "post_failed"


def test_daily_limit(monkeypatch):
    monkeypatch.setenv("X_MAX_POSTS_PER_DAY", "1")
    h = Harness()
    h.put(1)
    h.put(2)
    h.postback(x_review.encode_postback("confirm", 1, 1, h.press_publish(1)))
    code = h.press_publish(2)
    h.postback(x_review.encode_postback("confirm", 2, 1, code))
    assert len(h.posts) == 1 and "上限" in h.last_text()
    assert doc_of(h, 2)["status"] == "pending"


def test_draft_expires_after_7_days():
    h = Harness()
    h.put()
    later = T0 + 7 * 86400 + 1
    h.postback(x_review.encode_postback("publish", 4740, 1), now=later)
    assert "過期" in h.last_text() and doc_of(h)["status"] == "expired"


def test_list_posts_expires_stale_and_notifies():
    h = Harness()
    h.put()
    x_posts.list_posts(h.store, T0 + 8 * 86400, push=h.push)
    assert doc_of(h)["status"] == "expired"
    assert "已過期" in h.pushed[-1][0]["text"]


# ── 文字指令 ───────────────────────────────────────────
def test_ok_single_pending_starts_publish():
    h = Harness()
    h.put()
    msgs = h.text("OK")
    assert msgs[0]["type"] == "template" and h.posts == []


def test_ok_needs_number_when_several():
    h = Harness()
    h.put(1)
    h.put(2)
    h.text("ok")
    assert "請加上編號" in h.last_text()
    assert h.text("ＯＫ　２")[0]["type"] == "template"        # 全形也可以


def test_edit_creates_new_version_and_old_buttons_die():
    h = Harness()
    h.put()
    old_code = h.press_publish()
    h.text("修改 1：A new English text for the post.")
    d = doc_of(h)
    assert d["currentVersion"] == 2 and x_review.current(d)["source"] == "line"
    assert h.replies[-1][1]["type"] == "flex"
    h.postback(x_review.encode_postback("confirm", 4740, 1, old_code))
    assert h.posts == [] and "不是最新版本" in h.last_text()
    h.postback(x_review.encode_postback("publish", 4740, 1))
    assert "不是最新版本" in h.last_text()
    code = h.press_publish(v=2)
    h.postback(x_review.encode_postback("confirm", 4740, 2, code))
    assert h.posts == ["A new English text for the post."]


def test_edit_rejects_url_and_over_length():
    h = Harness()
    h.put()
    h.text("修改 1：See www.example.com")
    assert "含網址" in h.last_text() and doc_of(h)["currentVersion"] == 1
    h.text("修改 1：" + "a" * 281)
    assert "超過字數" in h.last_text() and doc_of(h)["currentVersion"] == 1


def test_edit_keeps_text_as_is():
    h = Harness()
    h.put()
    h.text("修改 1：Line one: “quoted” ＡＢ")
    assert x_review.current(doc_of(h))["text"] == "Line one: “quoted” ＡＢ"


def test_reject_needs_reason():
    h = Harness()
    h.put()
    h.postback(x_review.encode_postback("reject", 4740, 1))
    assert "退件 1：原因" in h.last_text() and doc_of(h)["status"] == "pending"
    h.text("退件 1")
    assert doc_of(h)["status"] == "pending"
    h.text("退件 1：涉及病人隱私")
    d = doc_of(h)
    assert d["status"] == "rejected" and d["rejectReason"] == "涉及病人隱私"
    h.text("OK 1")
    assert "找不到" in h.last_text()


def test_rewrite_flow():
    h = Harness()
    h.put()
    h.text("重寫 1：強調國際合作")
    d = doc_of(h)
    assert d["status"] == "rewrite_requested" and d["rewriteInstruction"] == "強調國際合作"
    r = h.put(text="Rewritten text.", rewrite=True, now=T0 + 100)
    assert r["result"] == "rewritten"
    d = doc_of(h)
    assert d["status"] == "pending" and d["currentVersion"] == 2 and "rewriteInstruction" not in d
    assert h.pushed[-1][0]["type"] == "flex"


def test_rewrite_put_ignored_when_not_requested():
    h = Harness()
    h.put()
    assert h.put(text="x", rewrite=True)["result"] == "exists"
    assert doc_of(h)["currentVersion"] == 1


def test_generation_failed_then_rewrite():
    h = Harness()
    h.put(generationFailed=True, failReason="Claude 拒答", version=None)
    assert doc_of(h)["status"] == "generation_failed" and "產生失敗" in h.pushed[0][0]["text"]
    h.text("重寫 1")
    assert doc_of(h)["status"] == "rewrite_requested"


def test_list_command():
    h = Harness()
    h.put(1)
    h.put(2)
    h.text("清單")
    assert "#1" in h.last_text() and "#2" in h.last_text()


def test_history_records_actions():
    h = Harness()
    h.put()
    code = h.press_publish()
    h.postback(x_review.encode_postback("confirm", 4740, 1, code))
    actions = [e["action"] for e in doc_of(h)["history"]]
    assert actions == ["new_version", "start_publish", "confirm_publish", "posted"]
    assert all(e["by"] for e in doc_of(h)["history"])


def test_delete_only_test_posts():
    h = Harness()
    h.put()
    h.postback(x_review.encode_postback("confirm", 4740, 1, h.press_publish()))
    assert x_posts.delete_post(h.store, 4740)["ok"]
    h.put()
    h.store.mutate(4740, lambda d: {**d, "status": "posted", "testPost": False})
    assert not x_posts.delete_post(h.store, 4740)["ok"]


# ── 純函式 ─────────────────────────────────────────────
@pytest.mark.parametrize("text,expected", [
    ("OK", ("ok", None, "")), ("ok 3", ("ok", 3, "")), ("ＯＫ３", ("ok", 3, "")),
    ("修改 2：New text", ("edit", 2, "New text")), ("修改2:New: text", ("edit", 2, "New: text")),
    ("修改 2", ("edit", 2, "")), ("重寫 2：強調國際", ("rewrite", 2, "強調國際")), ("重寫 2", ("rewrite", 2, "")),
    ("退件 2：隱私", ("reject", 2, "隱私")), ("清單", ("list", None, "")),
    ("你好", None), ("OKAY", None), ("清單 2", None), ("", None),
])
def test_parse_command(text, expected):
    assert x_review.parse_command(text) == expected


def test_postback_roundtrip_and_garbage():
    data = x_review.encode_postback("confirm", 4740, 3, "abc")
    assert x_review.decode_postback(data) == {"action": "confirm", "id": 4740, "v": 3, "code": "abc"}
    assert x_review.decode_postback("x=delete&id=1&v=1") is None
    assert x_review.decode_postback("x=publish&id=abc&v=1") is None
    assert x_review.decode_postback("") is None


def test_x_text_copy_matches_local():
    """雲端與本機用同一份 x_text.py（sdd7 §4.4）"""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    root = os.path.dirname(os.path.dirname(here))
    with open(os.path.join(here, "x_text.py"), "rb") as a, open(os.path.join(root, "x_text.py"), "rb") as b:
        assert a.read().replace(b"\r\n", b"\n") == b.read().replace(b"\r\n", b"\n")


def test_reviewer_secret_with_trailing_newline(monkeypatch):
    """secret 互動輸入時結尾可能帶換行，比對使用者 ID 時要忽略"""
    monkeypatch.setenv("ADMIN_NOTIFY_LINE_USER_ID", REVIEWER + "\r\n")
    h = Harness()
    h.put()
    ev = {"replyToken": "r", "source": {"userId": REVIEWER}, "type": "message",
          "message": {"type": "text", "text": "清單"}}
    x_posts.handle_event(h.store, ev, T0, send=h.send, publish=h.publish)
    assert "#1" in h.last_text()
