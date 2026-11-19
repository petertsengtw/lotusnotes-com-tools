"""x_publisher.py（發文到 X）的測試：用假的 HTTP 物件，不連 X"""
import base64
import os
import sys

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import x_posts
import x_publisher
import x_review
from test_x_posts import Harness


class Resp:
    def __init__(self, status, data=None, content=b""):
        self.status_code, self._data, self.content = status, data, content
        self.text = str(data)

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class FakeHttp:
    """依網址回傳設定好的回應，並記下每次呼叫"""
    def __init__(self, image=None, upload=None, metadata=None, tweet=None):
        self.calls = []
        self.image = image or Resp(200, content=b"\xff\xd8jpeg")
        self.upload = upload or Resp(200, {"data": {"id": "M1", "media_key": "3_M1"}})
        self.metadata = metadata or Resp(200, {})
        self.tweet = tweet or Resp(201, {"data": {"id": "T1", "text": "x"}})

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self.image

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        if isinstance(self.tweet, Exception) and url == x_publisher.TWEET_URL:
            raise self.tweet
        return {x_publisher.UPLOAD_URL: self.upload, x_publisher.METADATA_URL: self.metadata,
                x_publisher.TWEET_URL: self.tweet}[url]


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("X_POST_MODE", "live")
    for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"):
        monkeypatch.setenv(k, f"{k}-value\n")      # 結尾換行也要能用


def test_test_mode_never_calls_x(monkeypatch):
    monkeypatch.delenv("X_POST_MODE", raising=False)
    http = FakeHttp()
    r = x_publisher.post("Hello", "https://site/img.jpg", "alt", http=http)
    assert r["ok"] and r["test"] and r["tweetId"].startswith("TEST-")
    assert http.calls == []


def test_live_with_image_and_alt(live):
    http = FakeHttp()
    r = x_publisher.post("Hello", "https://site/img.jpg", "A photo.", http=http)
    assert r == {"ok": True, "tweetId": "T1", "tweetUrl": "https://x.com/i/web/status/T1", "test": False, "altFailed": ""}
    urls = [c[1] for c in http.calls]
    assert urls == ["https://site/img.jpg", x_publisher.UPLOAD_URL, x_publisher.METADATA_URL, x_publisher.TWEET_URL]
    assert x_publisher.UPLOAD_URL == "https://api.x.com/2/media/upload"
    upload = http.calls[1][2]
    assert upload["files"] == {"media": b"\xff\xd8jpeg"} and upload["data"] == {"media_category": "tweet_image"}
    assert upload["auth"] is not None
    assert http.calls[2][2]["json"] == {"id": "M1", "metadata": {"alt_text": {"text": "A photo."}}}
    assert http.calls[3][2]["json"] == {"text": "Hello", "media": {"media_ids": ["M1"]}}
    assert http.calls[3][2]["auth"] is not None


def test_stored_image_does_not_connect_to_website(live):
    http = FakeHttp(image=Resp(500, content=b""))
    r = x_publisher.post("Hello", "https://site/img.jpg", "A photo.", http=http, image_bytes=b"stored")
    assert r["ok"] and "GET" not in [c[0] for c in http.calls]
    upload = next(c for c in http.calls if c[1] == x_publisher.UPLOAD_URL)
    assert upload[2]["files"] == {"media": b"stored"}


def test_stored_image_too_large_does_not_post(live):
    http = FakeHttp()
    r = x_publisher.post("Hello", "https://site/img.jpg", "", http=http, image_bytes=b"x" * (5 * 1024 * 1024 + 1))
    assert r["imageFailed"] and x_publisher.TWEET_URL not in [c[1] for c in http.calls]


def test_live_without_image(live):
    http = FakeHttp()
    r = x_publisher.post("Hello", "", "", http=http)
    assert r["ok"] and [c[1] for c in http.calls] == [x_publisher.TWEET_URL]
    assert http.calls[0][2]["json"] == {"text": "Hello"}


def test_image_download_failure_does_not_post(live):
    http = FakeHttp(image=Resp(404, content=b""))
    r = x_publisher.post("Hello", "https://site/img.jpg", "alt", http=http)
    assert not r["ok"] and r["imageFailed"]
    assert x_publisher.TWEET_URL not in [c[1] for c in http.calls]


def test_image_too_large_does_not_post(live):
    http = FakeHttp(image=Resp(200, content=b"x" * (5 * 1024 * 1024 + 1)))
    r = x_publisher.post("Hello", "https://site/img.jpg", "", http=http)
    assert r["imageFailed"] and "5 MB" in r["error"]


def test_upload_failure_does_not_post(live):
    http = FakeHttp(upload=Resp(403, {"errors": [{"message": "forbidden"}]}))
    r = x_publisher.post("Hello", "https://site/img.jpg", "", http=http)
    assert r["imageFailed"] and "forbidden" in r["error"]
    assert x_publisher.TWEET_URL not in [c[1] for c in http.calls]


def test_upload_without_media_id_does_not_post(live):
    http = FakeHttp(upload=Resp(200, {"data": {}}))
    r = x_publisher.post("Hello", "https://site/img.jpg", "", http=http)
    assert r["imageFailed"] and "media_id" in r["error"]
    assert x_publisher.TWEET_URL not in [c[1] for c in http.calls]


def test_alt_text_failure_still_posts(live):
    http = FakeHttp(metadata=Resp(400, {"detail": "bad alt"}))
    r = x_publisher.post("Hello", "https://site/img.jpg", "alt", http=http)
    assert r["ok"] and "bad alt" in r["altFailed"]


def test_tweet_error_reported(live):
    http = FakeHttp(tweet=Resp(403, {"detail": "You are not allowed to create a Tweet with duplicate content."}))
    r = x_publisher.post("Hello", "", "", http=http)
    assert not r["ok"] and not r.get("imageFailed") and "duplicate" in r["error"]


def test_tweet_timeout_is_failure_not_retry(live):
    http = FakeHttp(tweet=requests.Timeout("timed out"))
    r = x_publisher.post("Hello", "", "", http=http)
    assert not r["ok"] and "不確定是否已發出" in r["error"]
    assert [c[1] for c in http.calls].count(x_publisher.TWEET_URL) == 1


def test_missing_credentials(monkeypatch):
    monkeypatch.setenv("X_POST_MODE", "live")
    for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"):
        monkeypatch.delenv(k, raising=False)
    r = x_publisher.post("Hello", "", "", http=FakeHttp())
    assert not r["ok"] and "憑證" in r["error"]


def test_unknown_mode(monkeypatch):
    monkeypatch.setenv("X_POST_MODE", "production")
    assert not x_publisher.post("Hello", http=FakeHttp())["ok"]


# ── 本機預存的圖片 ─────────────────────────────────────
def _capture_publish(h):
    calls = []

    def publish(text, image_url, alt, **kw):
        calls.append((image_url, kw.get("image_bytes")))
        return {"ok": True, "tweetId": "T9", "tweetUrl": "https://x.com/i/web/status/T9", "test": False}
    h.publish = publish
    return calls


def test_publish_uses_stored_image():
    h = Harness()
    h.put()
    x_posts.put_image(h.store, 4740, base64.b64encode(b"jpeg").decode(), "image/jpeg", 0)
    calls = _capture_publish(h)
    h.postback(x_review.encode_postback("confirm", 4740, 1, h.press_publish()))
    assert calls == [("https://x/img.jpg", b"jpeg")]


def test_publish_without_stored_image_falls_back_to_url():
    h = Harness()
    h.put()
    calls = _capture_publish(h)
    h.postback(x_review.encode_postback("confirm", 4740, 1, h.press_publish()))
    assert calls == [("https://x/img.jpg", None)]


def test_no_image_choice_ignores_stored_image():
    h = Harness()
    h.put()
    x_posts.put_image(h.store, 4740, base64.b64encode(b"jpeg").decode(), "image/jpeg", 0)
    h.publish = lambda text, image_url, alt, **kw: {"ok": False, "imageFailed": True, "error": "x"}
    msgs = h.postback(x_review.encode_postback("confirm", 4740, 1, h.press_publish()))
    code = x_review.decode_postback(msgs[1]["template"]["actions"][0]["data"])["code"]
    calls = _capture_publish(h)
    h.postback(x_review.encode_postback("confirm", 4740, 1, code))
    assert calls == [("", None)]


@pytest.mark.parametrize("data,ctype,error", [
    ("not base64!", "image/jpeg", "bad_image_data"),
    ("", "image/jpeg", "missing_image"),
    (base64.b64encode(b"x").decode(), "text/html", "bad_content_type"),
])
def test_put_image_rejects_bad_input(data, ctype, error):
    h = Harness()
    assert x_posts.put_image(h.store, 4740, data, ctype, 0) == {"ok": False, "error": error}
    assert h.store.images == {}


def test_put_image_rejects_oversized_image():
    h = Harness()
    data = base64.b64encode(b"x" * (x_posts.MAX_STORED_IMAGE + 1)).decode()
    assert x_posts.put_image(h.store, 4740, data, "image/jpeg", 0) == {"ok": False, "error": "image_too_large"}
    assert h.store.images == {}


# ── 圖片失敗 → 審核者選擇不附圖發佈 ─────────────────────
def test_image_failed_asks_then_posts_without_image():
    h = Harness()
    h.put()
    calls = []

    def publish(text, image_url, alt):
        calls.append(image_url)
        if image_url:
            return {"ok": False, "imageFailed": True, "error": "上傳圖片到 X 失敗"}
        return {"ok": True, "tweetId": "T9", "tweetUrl": "https://x.com/i/web/status/T9", "test": False}
    h.publish = publish

    h.postback(x_review.encode_postback("confirm", 4740, 1, h.press_publish()))
    msgs = h.replies[-1]
    assert "還沒發佈" in msgs[0]["text"]
    assert msgs[1]["template"]["actions"][0]["label"] == "不附圖發佈"
    d = h.store.get(4740)
    assert d["status"] == "pending" and d["confirm"]["noImage"]

    code = x_review.decode_postback(msgs[1]["template"]["actions"][0]["data"])["code"]
    h.postback(x_review.encode_postback("confirm", 4740, 1, code))
    assert calls == ["https://x/img.jpg", ""]
    d = h.store.get(4740)
    assert d["status"] == "posted" and d["tweetId"] == "T9" and not d["testPost"]
    assert "已發佈到 X" in h.last_text()


def test_normal_publish_after_image_failure_retries_with_image():
    """不按【不附圖發佈】、改按原卡片的【發佈】：新的確認碼不是不附圖，照常附圖"""
    h = Harness()
    h.put()
    h.publish_result = {"ok": False, "imageFailed": True, "error": "x"}
    h.postback(x_review.encode_postback("confirm", 4740, 1, h.press_publish()))
    code = h.press_publish()
    assert not h.store.get(4740)["confirm"]["noImage"]
