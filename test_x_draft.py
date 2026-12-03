"""x_draft.py 改寫規則的單元測試：用假的模型回應，不連網、不花 token"""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

import x_draft

USAGE = {"usd": 0, "input": 1, "output": 1, "cache_write": 0, "cache_read": 0, "model": "m", "stop_reason": "end_turn"}
CAND = {"joomla_id": 4792, "publish_up": "2026-11-11", "entry": {"folder": "x"}, "attrs": {"title": "標題"}}


def reply(text):
    draft = SimpleNamespace(post_text=text, hashtags=[], image_alt_text="", uncertain_terms=[], sensitive_flags=[])
    return draft, dict(USAGE)


def run_generate(*texts, **kwargs):
    claude = mock.Mock(side_effect=[reply(t) for t in texts])
    with mock.patch.object(x_draft, "call_model", claude), mock.patch.object(x_draft, "load_json", return_value=[]), \
            mock.patch.object(x_draft, "log"):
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

    def test_no_draft_reports_model(self):
        model = mock.Mock(return_value=(None, dict(USAGE, stop_reason="length")))
        with mock.patch.object(x_draft, "call_model", model), mock.patch.object(x_draft, "load_json", return_value=[]):
            result = x_draft.generate(None, "system", CAND)
        self.assertEqual(result["status"], "generation_failed")
        self.assertIn("length", result["reason"])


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
