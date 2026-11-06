"""
X（Twitter）貼文的字數與網址檢查（sdd7.md §4.4），這台電腦與雲端共用同一份規則

加權字數依 X 官方 twitter-text v3 設定：
  - 先做 Unicode NFC 正規化
  - 下列區段的字元算 1：U+0000–U+10FF（英文、數字、標點、拉丁字母等）、
    U+2000–U+200D、U+2010–U+201F（彎引號、破折號）、U+2032–U+2037；其他字元（中日韓文字等）算 2
  - emoji 不論由幾個字碼組成（膚色、ZWJ 家庭組合、國旗），整個算 2
  - 網址不論長短一律算 23（本功能不附網址，偵測到就不能發佈）
上限 280（X_MAX_WEIGHTED_LENGTH）。

網址偵測比照 X 的自動連結：有 http(s)://、www. 開頭，或「名稱.已知頂級網域」（例如 tzuchi.com.tw）都算；
寧可多抓（多抓只是要人改字，漏抓會發出含連結的貼文）
"""
import os
import re
import unicodedata

MAX_WEIGHTED_LENGTH = int(os.getenv("X_MAX_WEIGHTED_LENGTH", "280"))
SAFETY_MARGIN = 10              # 預算多留的餘裕，避免與 X 實際計算有出入時剛好超過
URL_WEIGHT = 23

_LIGHT_RANGES = [(0x0000, 0x10FF), (0x2000, 0x200D), (0x2010, 0x201F), (0x2032, 0x2037)]

# emoji 序列：一個 emoji 主體，後面可接變體選擇符、膚色、或用 ZWJ 串接更多 emoji；國旗是兩個區域指示符
_EMOJI_BASE = r'[\U0001F000-\U0001FAFF☀-➿⬀-⯿⌀-⏿←-⇿〰〽㊗㊙©®‼⁉™ℹ]'
_EMOJI_MOD = r'[︎️\U0001F3FB-\U0001F3FF⃣]*'
_EMOJI_RE = re.compile(
    r'[\U0001F1E6-\U0001F1FF]{2}'                               # 國旗
    r'|[0-9#*]️?⃣'                                    # 鍵帽 1️⃣
    rf'|{_EMOJI_BASE}{_EMOJI_MOD}(?:‍{_EMOJI_BASE}{_EMOJI_MOD})*'
)

# 常見頂級網域（含台灣常用的二層網域會被 com/org/gov/edu + tw 自然涵蓋）
_TLDS = ("com|net|org|edu|gov|mil|int|info|biz|name|pro|io|co|me|tv|ly|ai|app|dev|xyz|site|online|"
         "news|link|page|blog|shop|store|health|care|hospital|medical|clinic|"
         "tw|jp|cn|hk|mo|kr|sg|my|th|vn|ph|id|in|au|nz|uk|us|ca|de|fr|it|es|nl|ch|se|no|fi|dk|ru|br|mx")
_URL_RE = re.compile(
    r'(?i)'
    r'(?:https?://[^\s]+)'                                       # 有協定：直到空白都算
    r'|(?:(?<![\w@.\-])www\.[^\s]+)'                             # www. 開頭
    r'|(?:(?<![\w@.\-/])(?:[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?\.)+'  # 沒協定的網域：名稱.頂級網域
    rf'(?:{_TLDS})(?![a-z0-9\-])(?::\d+)?(?:/[^\s]*)?)'
)
_TRAILING_PUNCT = '.,;:!?)]}\'"’”'


def find_urls(text):
    """回傳正文中會被 X 當成連結的片段 [(開始, 結束, 文字)]；結尾的句號、括號等不算進網址"""
    text = unicodedata.normalize("NFC", text)
    found = []
    for m in _URL_RE.finditer(text):
        s, e = m.start(), m.end()
        while e > s and text[e - 1] in _TRAILING_PUNCT:
            e -= 1
        if e > s:
            found.append((s, e, text[s:e]))
    return found


def _char_weight(ch):
    cp = ord(ch)
    return 1 if any(lo <= cp <= hi for lo, hi in _LIGHT_RANGES) else 2


def weighted_length(text):
    """X 的加權字數（網址每個算 23）"""
    text = unicodedata.normalize("NFC", text)
    total, pos = 0, 0
    for s, e, _ in find_urls(text):
        total += _plain_weight(text[pos:s]) + URL_WEIGHT
        pos = e
    return total + _plain_weight(text[pos:])


def _plain_weight(text):
    total, pos = 0, 0
    for m in _EMOJI_RE.finditer(text):
        total += sum(_char_weight(c) for c in text[pos:m.start()]) + 2
        pos = m.end()
    return total + sum(_char_weight(c) for c in text[pos:])


def compose_post(body, hashtags=()):
    """組成要發出的全文：正文＋空一格的 hashtag（hashtag 不含 #）"""
    tags = " ".join("#" + t.lstrip("#").strip() for t in hashtags if t.strip())
    return f"{body.strip()} {tags}" if tags else body.strip()


def body_budget(hashtags=()):
    """正文可用的加權字數：上限 − 餘裕 − 每個 hashtag（含前面的空白）"""
    tag_cost = sum(weighted_length("#" + t.lstrip("#")) + 1 for t in hashtags if t.strip())
    return MAX_WEIGHTED_LENGTH - SAFETY_MARGIN - tag_cost


def check_post(full_text):
    """發佈前檢查：回傳問題清單（空清單＝可以發佈）"""
    problems = []
    n = weighted_length(full_text)
    if n > MAX_WEIGHTED_LENGTH:
        problems.append(f"超過字數：{n}/{MAX_WEIGHTED_LENGTH}")
    for _, _, url in find_urls(full_text):
        problems.append(f"含網址：{url}")
    if not full_text.strip():
        problems.append("內容是空的")
    return problems
