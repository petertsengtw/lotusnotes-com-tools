"""x_draft.py 改寫規則的單元測試：用假的模型回應，不連網、不花 token"""
import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

import requests

import x_draft

USAGE = {"usd": 0, "input": 1, "output": 1, "cache_write": 0, "cache_read": 0, "model": "m", "stop_reason": "end_turn"}
CAND = {"joomla_id": 4792, "publish_up": "2026-11-11", "entry": {"folder": "x"}, "attrs": {"title": "標題"}}


TODAY = datetime(2026, 12, 11, 10, 0)


def reply(text, attributions=()):
    draft = SimpleNamespace(post_text=text, hashtags=[], image_alt_text="", uncertain_terms=[],
                            attributions=list(attributions), sensitive_flags=[])
    return draft, dict(USAGE)


def run_generate(*texts, body="", **kwargs):
    claude = mock.Mock(side_effect=[t if isinstance(t, tuple) else reply(t) for t in texts])
    kwargs.setdefault("today", TODAY)
    with mock.patch.object(x_draft, "call_model", claude), mock.patch.object(x_draft, "load_json", return_value=[]), \
            mock.patch.object(x_draft, "layout_to_text", return_value=body), mock.patch.object(x_draft, "log"):
        return x_draft.generate(None, "system", CAND, **kwargs), claude


def prompt_of(claude, call=0):
    return claude.call_args_list[call].args[2][-1]["text"]


class StartsWithHospital(unittest.TestCase):
    def test_detects_hospital_openings(self):
        for text in ("Hualien Tzu Chi Hospital hosted a forum.", "Hualien Tzu Chi Hospital's team won.",
                     "The Hualien Tzu Chi team won.", "hualien tzu chi hospital hosted.", "Tzu Chi Hospital hosted."):
            self.assertTrue(x_draft.starts_with_hospital(text), text)

    def test_allows_other_openings(self):
        for text in ("Our team won an award.", "Frailty improved at Hualien Tzu Chi Hospital.", "Hualien County launched a plan."):
            self.assertFalse(x_draft.starts_with_hospital(text), text)


class Generate(unittest.TestCase):
    def test_good_opening_is_not_retried(self):
        result, claude = run_generate("Frailty improved in over 90% of older adults in our program.")
        self.assertEqual(claude.call_count, 1)
        self.assertEqual(result["status"], "draft_ok")

    def test_hospital_opening_is_retried_once(self):
        result, claude = run_generate("Hualien Tzu Chi Hospital hosted a forum.", "Our team hosted a forum.")
        self.assertEqual(claude.call_count, 2)
        self.assertIn("begins with the hospital's name", prompt_of(claude, 1))
        self.assertEqual(result["post_text"], "Our team hosted a forum.")
        self.assertEqual(result["sensitive_flags"], [])

    def test_second_hospital_opening_flags_reviewer_without_blocking(self):
        result, claude = run_generate("Hualien Tzu Chi Hospital hosted a forum.", "Hualien Tzu Chi Hospital held a forum.")
        self.assertEqual(claude.call_count, 2)
        self.assertEqual(result["status"], "draft_ok")
        self.assertTrue(any("院名" in flag for flag in result["sensitive_flags"]))

    def test_recent_openings_are_sent_to_claude(self):
        _, claude = run_generate("Our team hosted a forum.", recent=["A sinus infection spread to an 8-year-old"])
        self.assertIn("- A sinus infection spread to an 8-year-old...", prompt_of(claude))

    def test_chinese_characters_are_retried(self):
        result, model = run_generate("Head Nurse Hsiao Chi-yu(蕭琦諭) won an award.", "Head Nurse Hsiao Chi-yu won an award.")
        self.assertEqual(model.call_count, 2)
        self.assertIn("Chinese characters (蕭琦諭)", prompt_of(model, 1))
        self.assertEqual(result["status"], "draft_ok")

    def test_chinese_characters_left_after_retry_need_edit(self):
        result, _ = run_generate("Award for 蕭琦諭.", "Award for 蕭琦諭.")
        self.assertEqual(result["status"], "needs_edit")
        self.assertIn("正文含中文 蕭琦諭", result["problems"])

    def test_prompt_asks_for_chinese_review_notes(self):
        _, model = run_generate("Our team hosted a forum.")
        self.assertIn("Traditional Chinese", prompt_of(model))

    def test_prompt_gives_posting_date(self):
        _, model = run_generate("Our team hosted a forum.")
        self.assertIn("Posting date on X: 2026-12-11", prompt_of(model))

    def test_dates_are_normalized_without_retry(self):
        result, model = run_generate("Our team will hold a forum on December 20th.")
        self.assertEqual(model.call_count, 1)
        self.assertEqual(result["post_text"], "Our team will hold a forum on Dec. 20.")

    def test_stale_tense_is_retried(self):
        result, model = run_generate("Dr. Lin Chih-pin presents the plan Dec 3.",
                                     "Dr. Lin Chih-pin presented the plan Dec. 3.")
        self.assertEqual(model.call_count, 2)
        self.assertIn("not in the past tense", prompt_of(model, 1))
        self.assertEqual(result["status"], "draft_ok")
        self.assertEqual(result["sensitive_flags"], [])

    def test_stale_tense_left_after_retry_is_flagged(self):
        result, _ = run_generate("Dr. Lin Chih-pin presents the plan Dec. 3.", "Dr. Lin Chih-pin presents it Dec. 3.")
        self.assertEqual(result["status"], "needs_edit")
        self.assertTrue(any(f.startswith("請修改：日期已過") for f in result["sensitive_flags"]))

    def test_attribution_flags_reach_reviewer(self):
        attribution = x_draft.Attribution(speaker_in_post="Hou Hui-chuan", source_name="侯惠娟",
                                          source_sentence="醫療照護也不只停留在門診看病、拿藥、回家")
        result, _ = run_generate(reply('Case manager Hou Hui-chuan said care goes beyond the clinic.', [attribution]),
                                 body=BODY_4808)
        self.assertIn("請確認是誰說的", result["sensitive_flags"][0])
        self.assertEqual(result["attributions"][0]["source_name"], "侯惠娟")

    def test_no_draft_reports_model(self):
        model = mock.Mock(return_value=(None, dict(USAGE, stop_reason="length")))
        with mock.patch.object(x_draft, "call_model", model), mock.patch.object(x_draft, "load_json", return_value=[]):
            result = x_draft.generate(None, "system", CAND)
        self.assertEqual(result["status"], "generation_failed")
        self.assertIn("length", result["reason"])


BODY_4808 = ("個案管理師侯惠娟精心策畫病友會，邀請病友與家屬一同參加。\n\n"
             "胸腔內科主任林智斌指出，肺阻塞需要長期照護，醫療照護也不只停留在門診看病、拿藥、回家，還要陪伴家庭。")


def att(name, sentence):
    return x_draft.Attribution(speaker_in_post="X", source_name=name, source_sentence=sentence)


class QualityChecks(unittest.TestCase):
    def test_normalize_dates(self):
        for raw, ap in (("Dec 3", "Dec. 3"), ("December 3rd", "Dec. 3"), ("Dec. 3", "Dec. 3"), ("Sep 22", "Sept. 22"),
                        ("November 25", "Nov. 25"), ("June 5", "June 5"), ("March 1st", "March 1")):
            self.assertEqual(x_draft.normalize_dates(f"On {raw}, we met."), f"On {ap}, we met.")
        self.assertEqual(x_draft.normalize_dates("in December 2026"), "in December 2026")

    def test_stale_tense(self):
        self.assertTrue(x_draft.stale_tense("Dr. Lin presents the plan Dec. 3.", TODAY))
        self.assertTrue(x_draft.stale_tense("She will share it at the Expo on Dec. 4. Thanks.", TODAY))
        self.assertFalse(x_draft.stale_tense("Dr. Lin presented the plan Dec. 3.", TODAY))
        self.assertFalse(x_draft.stale_tense("We will hold a forum on Dec. 20.", TODAY))
        self.assertFalse(x_draft.stale_tense("Recruitment will begin in 2027. We met on Dec. 3.", TODAY))
        self.assertTrue(x_draft.stale_tense("Dr. Lin presents the plan Dec. 3.", datetime(2027, 1, 5)))

    def test_name_problems(self):
        apostrophes, bare = x_draft.name_problems("Vice Superintendent Li Ch'i-ch'eng accepted Alzheimer's award. "
                                                  "Dr. Lin presents it. We've won.")
        self.assertEqual(apostrophes, ["Ch'i", "ch'eng"])
        self.assertEqual(bare, ["Dr. Lin"])
        for ok in ("Dr. Lin Chih-pin spoke. Dr. Lin added more.", "Dr. Shinn-Zong Lin spoke.", "Dr. Ching-Ann Liu spoke."):
            self.assertEqual(x_draft.name_problems(ok), ([], []), ok)

    def test_attribution_flags(self):
        right, wrong, made_up = x_draft.attribution_flags([
            att("林智斌", "醫療照護也不只停留在門診看病、拿藥、回家"),
            att("侯惠娟", "醫療照護也不只停留在門診看病、拿藥、回家"),
            att("侯惠娟", "我們也要讓家屬更有力量")], BODY_4808)
        self.assertTrue(right.startswith("引言核對：X ← 原文林智斌：「醫療照護"))
        self.assertNotIn("（", right)
        self.assertIn("沒有出現侯惠娟", wrong)
        self.assertIn("原文找不到這句", made_up)


def local_response(content, finish="stop", status=200):
    data = {"model": "qwen", "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "choices": [{"finish_reason": finish, "message": {"content": content}}]}
    return SimpleNamespace(status_code=status, json=lambda: data, text=json.dumps(data))


DRAFT_JSON = json.dumps({"post_text": "Our team hosted a forum.", "hashtags": [], "image_alt_text": "",
                         "uncertain_terms": [], "sensitive_flags": ["請確認數字"]})
CONTENT = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}},
           {"type": "text", "text": "release"}]


class CallLocal(unittest.TestCase):
    def call(self, response=None, error=None):
        http = mock.Mock()
        if error:
            http.post.side_effect = error
        else:
            http.post.return_value = response
        with mock.patch.object(x_draft, "local_api_key", return_value="k"):
            return x_draft.call_local("system", CONTENT, http=http), http

    def test_parses_draft_and_sends_schema_and_image(self):
        (draft, usage), http = self.call(local_response(DRAFT_JSON))
        self.assertEqual(draft.post_text, "Our team hosted a forum.")
        self.assertEqual(usage["usd"], 0.0)
        body = http.post.call_args.kwargs["json"]
        self.assertEqual(body["response_format"]["json_schema"]["name"], "PostDraft")
        self.assertIn("attributions", body["response_format"]["json_schema"]["schema"]["required"])
        self.assertEqual(body["messages"][1]["content"][0]["image_url"]["url"], "data:image/jpeg;base64,QUJD")
        self.assertEqual(http.post.call_args.kwargs["headers"]["Authorization"], "Bearer k")

    def test_truncated_output_returns_none(self):
        (draft, usage), _ = self.call(local_response("{", finish="length"))
        self.assertIsNone(draft)
        self.assertEqual(usage["stop_reason"], "length")

    def test_invalid_json_returns_none(self):
        (draft, usage), _ = self.call(local_response("not json"))
        self.assertIsNone(draft)
        self.assertEqual(usage["stop_reason"], "invalid_json")

    def test_server_down_explains_hermes(self):
        with self.assertRaisesRegex(RuntimeError, "Hermes"):
            self.call(error=requests.ConnectionError("refused"))

    def test_http_error_is_raised(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            self.call(local_response("", status=503))


class CallModel(unittest.TestCase):
    def test_dispatches_by_setting(self):
        with mock.patch.object(x_draft, "call_local", return_value="local") as local, \
                mock.patch.object(x_draft, "call_claude", return_value="claude") as claude:
            with mock.patch.object(x_draft, "LLM", "local"):
                self.assertEqual(x_draft.call_model(None, "s", []), "local")
            with mock.patch.object(x_draft, "LLM", "claude"):
                self.assertEqual(x_draft.call_model(None, "s", []), "claude")
        local.assert_called_once_with("s", [])
        claude.assert_called_once_with(None, "s", [])


class RecentOpenings(unittest.TestCase):
    def test_newest_first_with_limit_and_exclusion(self):
        drafts = {str(i): {"post_text": f"Post number {i} has many more words than eight in total",
                           "created_at": f"2026-11-1{i}"} for i in range(1, 8)}
        result = x_draft.recent_openings(drafts, exclude_id=7, limit=2)
        self.assertEqual(result, ["Post number 6 has many more words than", "Post number 5 has many more words than"])

    def test_skips_failed_drafts_without_text(self):
        self.assertEqual(x_draft.recent_openings({"1": {"status": "generation_failed"}}), [])


class SystemPrompt(unittest.TestCase):
    def test_voice_rules_present_and_format_works(self):
        prompt = x_draft.SYSTEM_PROMPT.format(glossary="- 花蓮慈濟醫院 → Hualien Tzu Chi Hospital")
        self.assertIn('"our team"', prompt)
        self.assertIn("Never begin the post with the hospital's name", prompt)
        self.assertNotIn("Third person", prompt)


if __name__ == "__main__":
    unittest.main()
