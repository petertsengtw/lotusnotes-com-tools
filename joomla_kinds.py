"""
新聞稿／日誌兩種內容的設定：Notes View、本機輸出資料夾、Joomla 分類、圖片資料夾、別名開頭、標題整理規則
兩者都在 mddpdoc.nsf、同一種表單（公傳室文件），擷取與上傳流程共用，只差在這些設定
query_news.py、upload_joomla.py、news_daily.py 用 --kind news|diary 選擇
"""
import os

KINDS = {
    "news": {
        "label":    "新聞稿",
        "view":     "新聞稿",
        "output":   "output",
        "category": ("JOOMLA_CATEGORY_ID", "8"),
        "media":    ("JOOMLA_MEDIA_FOLDER", "images/01news"),
        "alias":    "news",
        # 去掉開頭的日期編號「17/」與結尾的作者「(曾定嘉)」，比照人工上稿
        "title_strip": [r'^\d+/', r'\s*[(（][^()（）]*[)）]$'],
    },
    "diary": {
        "label":    "日誌",
        "view":     "醫院日誌",
        "output":   "output_diary",
        "category": ("JOOMLA_DIARY_CATEGORY_ID", "23"),
        "media":    ("JOOMLA_DIARY_MEDIA_FOLDER", "images/02diary"),
        "alias":    "log",
        # 去掉開頭的「2026/10/19花蓮慈濟醫院日誌——」（破折號有 —— 與 ── 兩種寫法），比照人工上稿
        "title_strip": [r'^\d{4}/\d{1,2}/\d{1,2}\s*花蓮慈濟醫院日誌\s*[—─\-]+\s*'],
    },
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def get(kind):
    """回傳該類型的設定，路徑與 .env 值都已展開"""
    k = dict(KINDS[kind])
    k["kind"]         = kind
    k["output_dir"]   = os.path.join(BASE_DIR, k["output"])
    k["checklist"]    = os.path.join(k["output_dir"], "checklist.json")
    k["summary"]      = os.path.join(k["output_dir"], "last_upload.json")
    k["category_id"]  = int(os.getenv(*k["category"]))
    k["media_folder"] = os.getenv(*k["media"]).strip("/")
    return k
