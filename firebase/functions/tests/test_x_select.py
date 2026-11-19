"""選文流程（x_select.py、x_posts 的選文指令）的測試"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import x_posts
import x_select
from test_x_posts import Harness, REVIEWER, T0


def items(*ids):
    return [{"joomlaId": i, "title": f"標題{i}", "publishUp": "2026-11-11"} for i in ids]


def offer(h, *ids, now=T0):
    return x_posts.offer_candidates(h.store, items(*ids), now, push=h.push)


def states(h):
    return {i["joomlaId"]: i["state"] for i in h.store.candidates()["items"]}


@pytest.mark.parametrize("text,expected", [
    ("選 1 3 5", ("pick", [1, 3, 5])),
    ("選1,3", ("pick", [1, 3])),
    ("選１、３", ("pick", [1, 3])),
    ("選：2，4", ("pick", [2, 4])),
    ("選 1-3 5", ("pick", [1, 2, 3, 5])),
    ("選 1～2", ("pick", [1, 2])),
    ("選 3 3", ("pick", [3])),
    ("全選", ("all", [])),
    ("略過", ("skip", [])),
    ("選文", ("show", [])),
    ("選", ("bad", [])),
    ("選 3-1", ("bad", [])),
])
def test_parse(text, expected):
    assert x_select.parse(text) == expected


@pytest.mark.parametrize("text", ["選擇困難", "OK 1", "修改 1：選 1", "清單", "你好"])
def test_other_text_is_not_a_selection(text):
    assert x_select.parse(text) is None


def test_offer_pushes_numbered_titles_without_generating():
    h = Harness()
    assert offer(h, 4790, 4791)["offered"] == 2
    text = h.pushed[0][0]["text"]
    assert "1. 標題4790（11/11）" in text and "2. 標題4791" in text
    assert x_posts.claim_candidates(h.store, T0)["claimed"] == []


def test_same_articles_are_not_offered_twice():
    h = Harness()
    offer(h, 4790)
    assert offer(h, 4790, now=T0 + 60)["offered"] == 0
    assert len(h.pushed) == 1


def test_unselected_articles_do_not_return_in_next_batch():
    h = Harness()
    offer(h, 4790, 4791)
    offer(h, 4792, now=T0 + 7 * 86400)
    assert list(states(h)) == [4792]
    assert h.store.candidates()["items"][0]["no"] == 1


def test_only_selected_articles_are_claimed():
    h = Harness()
    offer(h, 4790, 4791, 4792)
    h.text("選 1 3")
    assert "已選 2 篇" in h.last_text()
    claimed = x_posts.claim_candidates(h.store, T0)["claimed"]
    assert [i["joomlaId"] for i in claimed] == [4790, 4792]
    assert states(h)[4791] == "offered"


def test_claim_is_not_repeated_while_generating():
    h = Harness()
    offer(h, 4790)
    h.text("全選")
    assert len(x_posts.claim_candidates(h.store, T0)["claimed"]) == 1
    assert x_posts.claim_candidates(h.store, T0 + 60)["claimed"] == []


def test_interrupted_claim_can_be_retried():
    h = Harness()
    offer(h, 4790)
    h.text("全選")
    x_posts.claim_candidates(h.store, T0)
    later = T0 + x_select.CLAIM_SECONDS + 1
    assert len(x_posts.claim_candidates(h.store, later)["claimed"]) == 1


def test_wrong_number_changes_nothing():
    h = Harness()
    offer(h, 4790, 4791)
    h.text("選 1 9")
    assert "沒有編號 9" in h.last_text()
    assert set(states(h).values()) == {"offered"}


def test_skip_then_change_mind():
    h = Harness()
    offer(h, 4790, 4791)
    h.text("略過")
    assert set(states(h).values()) == {"skipped"}
    assert x_posts.claim_candidates(h.store, T0)["claimed"] == []
    h.text("選 2")
    assert states(h)[4791] == "selected"


def test_failure_notifies_and_can_be_selected_again():
    h = Harness()
    offer(h, 4790)
    h.text("選 1")
    x_posts.claim_candidates(h.store, T0)
    x_posts.finish_candidate(h.store, 4790, False, "credit balance is too low", T0, push=h.push)
    assert states(h)[4790] == "failed" and "回「選 1」" in h.pushed[-1][0]["text"]
    h.text("選 1")
    assert states(h)[4790] == "selected"


def test_failed_article_is_listed_again_in_next_batch():
    h = Harness()
    offer(h, 4790)
    h.text("選 1")
    x_posts.claim_candidates(h.store, T0)
    x_posts.finish_candidate(h.store, 4790, False, "x", T0, push=h.push)
    offer(h, 4791, now=T0 + 86400)
    assert states(h) == {4790: "offered", 4791: "offered"}


def test_selected_article_survives_new_batch():
    h = Harness()
    offer(h, 4790)
    h.text("選 1")
    offer(h, 4791, now=T0 + 60)
    assert states(h) == {4791: "offered", 4790: "selected"}


def test_done_article_cannot_be_selected_again():
    h = Harness()
    offer(h, 4790)
    h.text("選 1")
    x_posts.claim_candidates(h.store, T0)
    x_posts.finish_candidate(h.store, 4790, True, "", T0, push=h.push)
    h.text("選 1")
    assert "已經選過" in h.last_text() and states(h)[4790] == "done"


def test_non_reviewer_cannot_select():
    h = Harness()
    offer(h, 4790)
    h.text("全選", user="Ustranger")
    assert states(h)[4790] == "offered" and h.replies == []


def test_selection_without_batch():
    h = Harness()
    h.text("選 1")
    assert "沒有待選" in h.last_text()
