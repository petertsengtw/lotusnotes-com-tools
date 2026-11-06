"""
新聞稿／日誌兩種內容的設定：Notes View、本機輸出資料夾、Joomla 分類、圖片資料夾、別名開頭、標題整理規則
兩者都在 mddpdoc.nsf、同一種表單（公傳室文件），擷取與上傳流程共用，只差在這些設定
query_news.py、upload_joomla.py、news_daily.py 用 --kind news|diary 選擇
"""
import os
import re

# 人工上稿不放進內文的行：標題（另外比對）、Notes 表頭的「紀錄:」、文末的撰文者／報導；
# 日誌另有呈閱用的「恭請／敬呈 上人慈閱」「公共傳播室謹誌」與「2026/09/11花蓮慈濟醫院日誌」（其後的摘要段落要保留）
# 2026-11-03 從 15 篇日誌整理出的寫法：恭請／恭呈／敬呈（中間全形或半形空白不一）、
# 公共傳播室謹誌／花蓮慈院公共傳播室　謹誌。upload_joomla.py 與 x_draft.py 共用
SKIP_LINE = re.compile(r'^(紀錄[:：]|撰文者?[:：]|報\s*導[:：]'
                       r'|(恭請|恭呈|敬呈)\s*上人慈閱$|\S*公共傳播室\s*謹誌$|\d{4}/\d{1,2}/\d{1,2}\s*花蓮慈濟醫院日誌$)')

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
