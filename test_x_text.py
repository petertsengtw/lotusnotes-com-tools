"""x_text.py 的單元測試：venv32\\Scripts\\python.exe -m unittest test_x_text -v
加權字數的期望值依 X 官方 twitter-text v3 規則（英數 1、中日韓 2、emoji 整個 2、網址 23）"""
import unittest
import x_text


class WeightedLength(unittest.TestCase):
    def test_ascii(self):
        self.assertEqual(x_text.weighted_length("a" * 280), 280)
        self.assertEqual(x_text.weighted_length("Hello, world!"), 13)

    def test_cjk_counts_two(self):
        self.assertEqual(x_text.weighted_length("中" * 140), 280)
        self.assertEqual(x_text.weighted_length("花蓮慈濟醫院"), 12)
        self.assertEqual(x_text.weighted_length("あア한"), 6)

    def test_mixed(self):
        self.assertEqual(x_text.weighted_length("Tzu Chi 慈濟"), 8 + 4)

    def test_typographic_punctuation_counts_one(self):
        # 彎引號、破折號在 U+2010–U+201F，算 1；省略號 U+2026 不在輕量區段，算 2
        self.assertEqual(x_text.weighted_length("‘a’ “b” – —"), 11)
        self.assertEqual(x_text.weighted_length("…"), 2)

    def test_latin_accents_count_one(self):
        self.assertEqual(x_text.weighted_length("café naïve"), 10)

    def test_nfc_normalization(self):
        # e + 結合重音 正規化後是一個 é
        self.assertEqual(x_text.weighted_length("café"), 4)

    def test_emoji(self):
        self.assertEqual(x_text.weighted_length("😀"), 2)
        self.assertEqual(x_text.weighted_length("👍🏽"), 2)              # 膚色
        self.assertEqual(x_text.weighted_length("👨‍👩‍👧‍👦"), 2)           # ZWJ 家庭
        self.assertEqual(x_text.weighted_length("🇹🇼"), 2)              # 國旗
        self.assertEqual(x_text.weighted_length("❤️"), 2)               # 變體選擇符
        self.assertEqual(x_text.weighted_length("1️⃣"), 2)              # 鍵帽
        self.assertEqual(x_text.weighted_length("Hi 😀!"), 6)

    def test_url_counts_23(self):
        self.assertEqual(x_text.weighted_length("Visit https://example.com/a/very/long/path?x=1"), 6 + 23)
        self.assertEqual(x_text.weighted_length("tzuchi.com.tw"), 23)


class FindUrls(unittest.TestCase):
    def urls(self, text):
        return [u for _, _, u in x_text.find_urls(text)]

    def test_detects(self):
        self.assertEqual(self.urls("see https://hlm.tzuchi.com.tw/news."), ["https://hlm.tzuchi.com.tw/news"])
        self.assertEqual(self.urls("go to www.tzuchi.org.tw today"), ["www.tzuchi.org.tw"])
        self.assertEqual(self.urls("Details at hlm.tzuchi.com.tw."), ["hlm.tzuchi.com.tw"])
        self.assertEqual(self.urls("(example.com)"), ["example.com"])
        self.assertEqual(self.urls("HTTP://EXAMPLE.ORG"), ["HTTP://EXAMPLE.ORG"])
        self.assertEqual(self.urls("tzuchi.com.tw/path/123"), ["tzuchi.com.tw/path/123"])

    def test_not_urls(self):
        for text in ["Dr. Lin said so.", "e.g. this", "the U.S. and Japan", "at 9 a.m. today",
                     "No.1 hospital", "version 2.5", "ward 3.B", "Hualien Tzu Chi Hospital.Lin",
                     "contact info@tzuchi.com.tw", "St. Mary's"]:
            self.assertEqual(self.urls(text), [], text)


class Budget(unittest.TestCase):
    def test_body_budget(self):
        self.assertEqual(x_text.body_budget(), 270)
        self.assertEqual(x_text.body_budget(["TzuChi"]), 270 - 8)

    def test_compose(self):
        self.assertEqual(x_text.compose_post(" Body. ", ["TzuChi", "#Hualien"]), "Body. #TzuChi #Hualien")
        self.assertEqual(x_text.compose_post("Body.", []), "Body.")

    def test_check_post(self):
        self.assertEqual(x_text.check_post("Fine post."), [])
        self.assertTrue(any("超過字數" in p for p in x_text.check_post("a" * 281)))
        self.assertTrue(any("含網址" in p for p in x_text.check_post("see tzuchi.com.tw")))
        self.assertTrue(x_text.check_post("   "))


if __name__ == "__main__":
    unittest.main()
