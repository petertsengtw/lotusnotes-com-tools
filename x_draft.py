"""
新聞稿 → 英文 X 貼文草稿（sdd7.md）

挑出官網「已發佈」（state=1）、發佈日在最近 N 天內、雲端還沒有草稿的新聞稿，
先用 LINE 列出中文標題讓審核者選文，只有選中的文章才改寫成英文貼文，檢查 X 加權字數、網址與中文字後：
  - 送到雲端（admin_put_x_draft），雲端存進 Firestore 並用通知 bot 推播 LINE 審核訊息
  - 本機留一份 output_x/drafts.json 與給人看的 output_x/review_時間.md
每次執行也會：處理 LINE 上「重寫 N」的要求；把官網已下架文章的草稿設為過期；
結果寫到 output_x/last_run.json（news_daily.py 的週報通知用）。

本程式沒有任何發文到 X 的功能，也不持有 X 憑證——發文只能在 LINE 上按【發佈】【確定發佈】。

改寫模型（.env 的 X_DRAFT_LLM）：claude（預設，Claude API，需要 ANTHROPIC_API_KEY）或
local（這台電腦 Hermes 的 llama-server，OpenAI 相容 API，不需費用；Hermes 要開著）。
local 的其他設定：X_LOCAL_LLM_URL、X_LOCAL_LLM_MODEL、X_LOCAL_LLM_KEY_FILE、X_LOCAL_LLM_THINKING（預設 1）。

用法：
  venv32\\Scripts\\python.exe x_draft.py                  列出最近 14 天的新文章，用 LINE 推播標題讓審核者選文
  venv32\\Scripts\\python.exe x_draft.py --selected       改寫 LINE 上選中的文章與「重寫」要求（排程每 10 分鐘執行）
  venv32\\Scripts\\python.exe x_draft.py --ids 4740 4741  不經選文，直接改寫指定的官網文章（仍須已發佈）
  venv32\\Scripts\\python.exe x_draft.py --dry-run        只列出會處理哪些文章，不呼叫 Claude、不送雲端
  venv32\\Scripts\\python.exe x_draft.py --local-only     只在本機產生草稿，不送雲端
  venv32\\Scripts\\python.exe x_draft.py --status         列出雲端所有草稿與狀態
  venv32\\Scripts\\python.exe x_draft.py --sync-images    把待審草稿的摘要圖片補存到雲端（不呼叫 Claude）
  --repush ID  重新推播某篇的審核訊息；--delete-test ID  刪除雲端的測試資料（真的發到 X 的不能刪）
  --days N  回溯天數；--limit N  本次最多幾篇；--force  本機已有草稿也重新呼叫 Claude
"""
import os, io, sys, json, re, time, base64, argparse, urllib3
from datetime import datetime, timedelta

import requests
import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel, Field

import joomla_kinds
import x_text

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
load_dotenv()

KIND        = joomla_kinds.get("news")
BASE_DIR    = joomla_kinds.BASE_DIR
OUT_DIR     = os.path.join(BASE_DIR, "output_x")
DRAFTS      = os.path.join(OUT_DIR, "drafts.json")
LOG_FILE    = os.path.join(OUT_DIR, "x_daily.log")
LAST_RUN    = os.path.join(OUT_DIR, "last_run.json")
CLOUD_URL   = (os.getenv("STORE_AUTH_FUNCTIONS_BASE_URL") or "").rstrip("/")
CLOUD_HEADERS = {"X-Admin-Secret": os.getenv("ADMIN_SHARED_SECRET", "")}
ACTIVE      = ("pending", "posting", "post_failed", "rewrite_requested", "generation_failed")   # 同 x_review.ACTIVE
GLOSSARY    = os.path.join(BASE_DIR, "x_glossary.json")

LLM         = os.getenv("X_DRAFT_LLM", "claude").strip().lower()   # claude｜local（本機 Hermes 的 llama-server）
MODEL       = "claude-opus-5-5"
EFFORT      = "medium"
PRICE_IN, PRICE_OUT = 4.00, 20.00          # 美元／每百萬 token（Opus 5.5）；快取讀取 0.1 倍、寫入 1.25 倍
LOCAL_URL   = os.getenv("X_LOCAL_LLM_URL", "http://127.0.0.1:18434/v1").rstrip("/")
LOCAL_MODEL = os.getenv("X_LOCAL_LLM_MODEL", "Qwen3.6-35B-A3B-UD-Q4_K_M")
LOCAL_KEY_FILE = os.getenv("X_LOCAL_LLM_KEY_FILE") or os.path.join(
    os.getenv("LOCALAPPDATA", ""), "hermes", "runtimes", "llamacpp", ".api_key")
LOCAL_THINKING = os.getenv("X_LOCAL_LLM_THINKING", "1") == "1"   # 關閉較快，但實測 alt text 會寫錯人
LOCAL_TIMEOUT = 30 * 60
CJK = re.compile(r"[　-〿㐀-鿿豈-﫿＀-￯]+")
USE_HASHTAGS = os.getenv("X_USE_HASHTAGS", "0") == "1"   # hashtag 政策未定（sdd7 §9），先不附，只記錄建議
LOOKBACK_DAYS = int(os.getenv("X_DRAFT_LOOKBACK_DAYS", "14"))
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_STORED_IMAGE = 950_000                 # 同 x_posts.MAX_STORED_IMAGE（Firestore 單一文件上限 1 MiB）
HOSPITAL_OPENING = re.compile(r"^\W*(?:the\s+)?(?:hualien\s+tzu\s+chi|tzu\s+chi\s+hospital)\b", re.IGNORECASE)
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}

JOOMLA_URL = os.getenv("JOOMLA_URL", "").rstrip("/")
API_BASE   = f"{JOOMLA_URL}/api/index.php/v1"
HEADERS    = {"X-Joomla-Token": os.getenv("JOOMLA_TOKEN", ""), "Accept": "application/vnd.api+json"}

NOW = lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ── Claude 回傳格式 ─────────────────────────────────────
class UncertainTerm(BaseModel):
    source: str = Field(description="原文中的寫法（中文）")
    used: str = Field(description="貼文中用的英文")
    reason: str = Field(description="為什麼不確定（繁體中文）")


class Attribution(BaseModel):
    speaker_in_post: str = Field(description="The person as named in post_text (English)")
    source_name: str = Field(description="That person's Chinese name exactly as written in the release, name only, no title")
    source_sentence: str = Field(description="The Chinese sentence from the release that this quote or statement comes from, copied exactly")


class PostDraft(BaseModel):
    post_text: str = Field(description="English post body. No URLs, no hashtags, no @mentions.")
    hashtags: list[str] = Field(description="0-2 suggested hashtags without the # sign")
    image_alt_text: str = Field(description="English alt text for the attached photo, or empty string if there is no photo")
    uncertain_terms: list[UncertainTerm] = Field(description="Names or terms whose English rendering is not in the glossary or is uncertain")
    attributions: list[Attribution] = Field(default_factory=list, description="Every quote or 'X said / emphasized / noted' statement in post_text, with its source; empty if none")
    sensitive_flags: list[str] = Field(description="Points the human reviewer should check, written in Traditional Chinese; empty if none")


SYSTEM_PROMPT = """You write English posts for the official X (Twitter) account of Hualien Tzu Chi Hospital in Hualien, Taiwan. Each post is based on one Chinese news release that has already been published on the hospital's website. A staff member reviews every draft before anything is posted, so your job is to give them an accurate, ready-to-post draft and to point out anything they should double-check.

Audience: international readers — overseas medical partners, foreign patients and residents in Taiwan, and the global Tzu Chi community. Most of them cannot read the Chinese original, so the post must make sense entirely on its own.

Accuracy comes first. This is a hospital speaking in public, and medical errors or exaggeration would harm patients and the hospital's credibility.
- Use only facts stated in the release. Do not add numbers, dates, outcomes, comparisons ("first in Taiwan", "most advanced") or medical claims that the release does not state. If the release says something is a first or a record, you may say so, attributed as the release does.
- Keep medical statements as cautious as the original. Do not turn "may help" into "cures" or present a single case as a general result.
- Research results from cells, animals or the lab must say so ("in lab tests", "in animal studies"); early or planned trials must not read as proven treatments.
- Patient privacy: never add details that could identify a patient. Keep patients as anonymous as the release keeps them, or more so (e.g. "an 8-year-old girl" is fine if the release says it; do not add names, villages or schools).
- Quotes and attributions: attribute every statement to the person the release attributes it to. Check who says each sentence in the release; a case manager who organized an event is not the doctor who made a remark at it. Never invent a quote: use quotation marks only for words the release puts in that person's mouth, translated faithfully. List every quote or "X said / noted / emphasized" statement in attributions.

Tense: the release was written before or on its publication date, but the post goes out later, on the posting date given in each request. Anything that happened on or before the posting date is in the past tense ("presented", "shared", "accepted"), even if the release describes it as upcoming. Use the future only for things still ahead of the posting date.

Names:
- Use the glossary below for every name it covers, exactly as written there, except the hospital's own name, which follows the voice rules under Style. For any person, department, organization or program not in the glossary, use a reasonable rendering and list it in uncertain_terms.
- If the release gives a person's own English name, use it exactly. Otherwise write Taiwanese names surname first, then the given name hyphenated, in Wade-Giles-style romanization with no apostrophes or accents (e.g. 陳偉德 → Chen Wei-te, 李啟誠 → Li Chi-cheng, never Li Ch'i-ch'eng), and list them in uncertain_terms.
- The first time a person appears, give their title and full name ("Dr. Lin Chih-pin, director of chest medicine"); never just "Dr. Lin" or a bare title like "Our breast medicine center director". Use the release's actual title: do not shorten "胸腔內科主任" to "Staff director".
- Explain awards and programs in plain English (what it is and who gives it) rather than translating Chinese names word for word.

Style:
- News tone, plain and warm, in the hospital's own voice. No hype words, no exclamation-mark chains, no emoji.
- The post appears under the hospital's own account, so readers already see its name. Refer to the hospital in the first person plural: "our team", "our geriatrics team", "our physicians", "our Superintendent". Use "our" only for the hospital's own people and work; name partners and other organizations normally.
- Never begin the post with the hospital's name. Avoid "Hualien Tzu Chi Hospital" altogether unless a sentence would be unclear without it, and then use it at most once, later in the post.
- Open with the news itself: the result, a striking fact, the people who benefit, or a question. Do not begin every post with "Our team"; vary how posts start.
- Lead with what happened and why it matters to people; skip ceremony details and long title lists unless they are the news.
- Make clear who took part and what the event was (e.g. "patients with COPD" at "our COPD support group"); a reader who sees only the post must understand it.
- Write natural English, not word-for-word translation: avoid phrases like "remote health equity", "fear of medical visits" or "benefit info". Do not give abstract things human actions ("breathing exercises found a joyful rhythm"); say what the people did.
- Dates in AP style: Jan. 5, Feb. 5, Aug. 5, Sept. 5, Oct. 5, Nov. 5, Dec. 5; March, April, May, June and July spelled out. No ordinals ("Dec. 3", not "Dec. 3rd"). Units as symbols after a number: 20 mL, 5 kg, 3 cm.
- Avoid stacking ordinals or numbers in a way that can be misread ("won the 11th award for the third time"); split them.
- Usually 2–3 sentences. Shorter is better than crowded.
- Never include a URL, web address, domain name (anything like example.com), @mention, or phrases that depend on a link such as "read more", "link below" or "see our website". Hashtags go only in the hashtags field, never in post_text.

Length: X counts length by weight — English letters, digits, spaces and ordinary punctuation count 1 each, curly quotes and dashes count 1, but the ellipsis character "…" and any Chinese characters count 2. post_text must not exceed the budget given in each request. Stay comfortably under it.

Other fields:
- hashtags: up to 2 short, widely used tags (no #), or none.
- image_alt_text: describe the attached photo factually for a screen-reader user, using the caption in the release when it identifies people or the event; one or two sentences. Empty string if no photo is attached.
- attributions: one entry per quote or attributed statement in post_text, with the Chinese name and the exact Chinese sentence from the release. Empty list if the post quotes no one.
- sensitive_flags: in Traditional Chinese, list anything the reviewer should look at closely — minors or identifiable patients, descriptions of treatment effects, drugs or devices, lab or early-stage research, statistics you condensed, political or religious content, or anything you were unsure how to translate. Empty list if nothing stands out.

Posts the reviewers liked (style only; never copy their facts):
- A silent morning radio, an uncollected newspaper, an older adult living alone collapsed by the sofa. In our "I Am a Patient" medical theater, fifth-year medical students play neighbors who must spot the warning signs and recognize acute hypoglycemia in time.
- Our neurosurgeons used AI-guided robotic navigation to treat a 77-year-old woman with a brain hemorrhage, removing a 20 mL clot while sparing healthy tissue. She is recovering well and can now stand and walk with support.
- Earthquakes, a train disaster, a pandemic: Head Nurse Hsiao Chi-yu has met them all in our emergency department and turned the lessons into stronger systems. She is now one of Taiwan's 64th Ten Outstanding Young Persons.

Glossary (Chinese → required English):
{glossary}"""


def log(msg):
    line = f"[{NOW()}] {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def glossary_text():
    terms = load_json(GLOSSARY, {"terms": []})["terms"]
    lines = []
    for t in terms:
        note = f"（{t['note']}）" if t.get("note") else ""
        lines.append(f"- {' / '.join(t['zh'])} → {t['en']}{note}")
    return "\n".join(lines) or "(empty)"


def fetch_article(joomla_id):
    r = requests.get(f"{API_BASE}/content/articles/{joomla_id}", headers=HEADERS, timeout=30, verify=False)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()["data"]["attributes"]


def intro_image_url(attrs):
    """官網文章的摘要圖片完整網址（之後雲端發文時要從官網讀圖），沒有就回傳空字串"""
    images = attrs.get("images") or {}
    if isinstance(images, str):
        images = json.loads(images or "{}")
    path = (images.get("image_intro") or "").split("#")[0]   # Joomla 會在後面加 #joomlaImage://...
    if not path:
        return ""
    return path if path.startswith("http") else f"{JOOMLA_URL}/{path.lstrip('/')}"


def layout_to_text(blocks, title):
    """layout.json → 給 Claude 的純文字：套用與上傳官網相同的略過規則；照片位置標成 [Photo]，下一段通常是圖說"""
    out = []
    norm_title = re.sub(r'\s+', '', title)
    for b in blocks:
        if b["type"] == "images":
            out.append("[Photo]")
            continue
        for line in b["text"].split("\n"):
            line = line.strip()
            if not line:
                if out and out[-1] != "":
                    out.append("")
            elif joomla_kinds.SKIP_LINE.match(line) or re.sub(r'\s+', '', line) == norm_title:
                continue
            else:
                out.append(line)
    return "\n".join(out).strip()


def first_image(folder, blocks):
    """文章的第一張照片（跟官網摘要圖片是同一張），回傳 (路徑, media type) 或 None"""
    for b in blocks:
        if b["type"] != "images":
            continue
        for name in b["files"]:
            path = os.path.join(folder, name)
            ext = os.path.splitext(name)[1].lower()
            if ext in IMAGE_TYPES and os.path.exists(path) and os.path.getsize(path) <= MAX_IMAGE_BYTES:
                return path, IMAGE_TYPES[ext]
    return None


def find_candidates(args, cloud_ids=None):
    """cloud_ids：雲端已有紀錄的官網文章 ID（任何狀態都算，同一篇只會有一份）；
    --local-only 時是 None，改用本機 drafts.json 判斷"""
    checklist = load_json(KIND["checklist"], {})
    drafts = load_json(DRAFTS, {}) if cloud_ids is None else {}
    since = (datetime.now() - timedelta(days=args.days)).strftime("%Y-%m-%d")
    wanted = {int(i) for i in args.ids} if args.ids else None
    picked, skipped = [], []
    for unid, e in checklist.items():
        if not e.get("joomla_id"):
            continue
        jid = int(e["joomla_id"])
        if wanted is not None and jid not in wanted:
            continue
        if e.get("joomla_skip") or e.get("joomla_review"):
            skipped.append((jid, "標記為不上官網或待確認"))
            continue
        if cloud_ids is not None and jid in cloud_ids:
            if wanted is not None:
                skipped.append((jid, "雲端已有草稿（測試資料可用 --delete-test 刪除）"))
            continue
        if str(jid) in drafts and not args.force:
            skipped.append((jid, "已有草稿"))
            continue
        attrs = fetch_article(jid)
        if attrs is None:
            skipped.append((jid, "官網找不到這篇"))
            continue
        if attrs.get("state") != 1:
            skipped.append((jid, f"官網未發佈（state={attrs.get('state')}）"))
            continue
        publish_up = (attrs.get("publish_up") or "")[:10]
        if wanted is None and publish_up < since:
            continue                        # 超過回溯範圍，不列出
        picked.append({"unid": unid, "entry": e, "joomla_id": jid, "attrs": attrs, "publish_up": publish_up})
    picked.sort(key=lambda c: c["publish_up"], reverse=True)
    return picked[:args.limit], skipped


def call_claude(client, system, user_content):
    resp = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        thinking={"type": "adaptive"},
        output_config={"effort": EFFORT},
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user_content}],
        output_format=PostDraft,
    )
    u = resp.usage
    usage = {
        "input": u.input_tokens, "output": u.output_tokens,
        "cache_write": u.cache_creation_input_tokens or 0, "cache_read": u.cache_read_input_tokens or 0,
        "model": resp.model, "stop_reason": resp.stop_reason,
    }
    usage["usd"] = round((usage["input"] + usage["cache_write"] * 1.25 + usage["cache_read"] * 0.1) * PRICE_IN / 1e6
                         + usage["output"] * PRICE_OUT / 1e6, 4)
    if resp.stop_reason == "refusal":
        return None, usage
    return resp.parsed_output, usage


def model_label():
    return f"本機 {LOCAL_MODEL}" if LLM == "local" else f"Claude {MODEL}"


def local_api_key():
    key = os.getenv("X_LOCAL_LLM_API_KEY", "").strip()
    if key:
        return key
    try:
        with open(LOCAL_KEY_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        raise RuntimeError(f"讀不到本機模型的金鑰檔 {LOCAL_KEY_FILE}，請確認 Hermes 已安裝並啟動過本機模型")


def to_openai_content(user_content):
    """Anthropic 格式的內容（圖片＋文字）→ OpenAI 相容格式"""
    parts = []
    for c in user_content:
        if c["type"] == "image":
            src = c["source"]
            parts.append({"type": "image_url", "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}})
        else:
            parts.append({"type": "text", "text": c["text"]})
    return parts


def draft_schema():
    """給本機模型的 schema：每個欄位都必填（attributions 在程式裡有預設值，但模型一定要回）"""
    schema = PostDraft.model_json_schema()
    schema["required"] = list(schema["properties"])
    return schema


def call_local(system, user_content, http=requests):
    """本機 Hermes 的 llama-server（OpenAI 相容 API），用 JSON schema 限制輸出格式；回傳格式同 call_claude"""
    body = {
        "model": LOCAL_MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": to_openai_content(user_content)}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "PostDraft", "strict": True, "schema": draft_schema()}},
        "max_tokens": 16000,
        "chat_template_kwargs": {"enable_thinking": LOCAL_THINKING},
    }
    if not LOCAL_THINKING:                   # Qwen 官方建議的非思考模式參數
        body.update(temperature=0.7, top_p=0.8, top_k=20, presence_penalty=1.5)
    started = time.time()
    try:
        resp = http.post(f"{LOCAL_URL}/chat/completions", json=body, timeout=LOCAL_TIMEOUT,
                         headers={"Authorization": f"Bearer {local_api_key()}"})
    except requests.ConnectionError:
        raise RuntimeError(f"連不到本機模型（{LOCAL_URL}），請確認 Hermes 已開啟")
    if resp.status_code != 200:
        raise RuntimeError(f"本機模型回應 HTTP {resp.status_code}：{resp.text[:200]}")
    data = resp.json()
    choice = data["choices"][0]
    u = data.get("usage") or {}
    usage = {"input": u.get("prompt_tokens", 0), "output": u.get("completion_tokens", 0), "cache_write": 0,
             "cache_read": 0, "model": data.get("model") or LOCAL_MODEL, "stop_reason": choice.get("finish_reason"),
             "usd": 0.0, "seconds": round(time.time() - started, 1)}
    if choice.get("finish_reason") != "stop":
        return None, usage                  # 例如 length：思考太久，輸出被截斷
    try:
        return PostDraft.model_validate_json(choice["message"].get("content") or ""), usage
    except ValueError:
        usage["stop_reason"] = "invalid_json"
        return None, usage


def call_model(client, system, user_content):
    if LLM == "local":
        return call_local(system, user_content)
    return call_claude(client, system, user_content)


def starts_with_hospital(text):
    """貼文是否以院名開頭（帳號名稱已經顯示院名，開頭再寫一次既重複又佔字數）"""
    return bool(HOSPITAL_OPENING.match(text or ""))


AP_MONTH = {1: "Jan.", 2: "Feb.", 3: "March", 4: "April", 5: "May", 6: "June", 7: "July", 8: "Aug.",
            9: "Sept.", 10: "Oct.", 11: "Nov.", 12: "Dec."}
_MONTH_NAMES = [("January", 1), ("February", 2), ("March", 3), ("April", 4), ("May", 5), ("June", 6), ("July", 7),
                ("August", 8), ("September", 9), ("October", 10), ("November", 11), ("December", 12),
                ("Jan", 1), ("Feb", 2), ("Mar", 3), ("Apr", 4), ("Jun", 6), ("Jul", 7), ("Aug", 8), ("Sept", 9),
                ("Sep", 9), ("Oct", 10), ("Nov", 11), ("Dec", 12)]
_MONTH_NUM = dict(_MONTH_NAMES)
DATE_RE = re.compile(r"\b(" + "|".join(name for name, _ in _MONTH_NAMES) + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b")
_ABBREV = re.compile(r"\b(Dr|Mr|Mrs|Ms|Prof|St|No|vs|Jan|Feb|Aug|Sept|Oct|Nov|Dec)\.")
PRESENT_OR_FUTURE = re.compile(
    r"\bwill\b|\b(?:is|are) (?:set|scheduled|going) to\b|\b(?:presents|shares|hosts|holds|announces|receives|accepts|"
    r"explains|introduces|demonstrates|launches|unveils|showcases|opens|wins|signs)\b", re.I)
APOSTROPHE_NAME = re.compile(r"\b[A-Za-z]+['’]([a-z]+)\b")
_CONTRACTIONS = {"s", "t", "ve", "re", "ll", "d", "m"}
BARE_DOCTOR = re.compile(r"\bDr\. ([A-Z][a-z]+)\b(?![-\s]+[A-Z])")


def normalize_dates(text):
    """日期統一成 AP 格式：Dec 3／December 3rd → Dec. 3（不靠模型，程式直接改）"""
    def ap(m):
        day = int(m.group(2))
        return f"{AP_MONTH[_MONTH_NUM[m.group(1)]]} {day}" if 1 <= day <= 31 else m.group(0)
    return DATE_RE.sub(ap, text or "")


def sentences(text):
    protected = _ABBREV.sub(lambda m: m.group(1) + "\0", text)
    return [s.replace("\0", ".") for s in re.split(r"(?<=[.!?])\s+", protected) if s.strip()]


def stale_tense(text, today):
    """日期已經過了，句子卻還用現在式或未來式（例：12/11 發文寫 "presents the plan Dec. 3"）"""
    bad = []
    for sentence in sentences(text):
        for m in DATE_RE.finditer(sentence):
            month, day = _MONTH_NUM[m.group(1)], int(m.group(2))
            try:
                when = datetime(today.year, month, day)
            except ValueError:
                continue
            if when > today + timedelta(days=31):          # 一月寫「Dec. 3」是去年的事
                when = when.replace(year=today.year - 1)
            if today - timedelta(days=180) <= when < today.replace(hour=0, minute=0, second=0, microsecond=0) \
                    and PRESENT_OR_FUTURE.search(sentence):
                bad.append(sentence)
                break
    return bad


def name_problems(text):
    """人名寫法：威妥瑪撇號（Li Ch'i-ch'eng）、只寫「Dr. 姓」沒有全名"""
    apostrophes = sorted({m.group(0) for m in APOSTROPHE_NAME.finditer(text) if m.group(1) not in _CONTRACTIONS})
    bare = sorted({m.group(0) for m in BARE_DOCTOR.finditer(text)
                   if len(re.findall(rf"\b{m.group(1)}\b", text)) == 1})
    return apostrophes, bare


def quality_problems(text, today):
    """（中文問題描述, 給模型的英文修正說明）；重試一次後仍有，就提醒審核者"""
    out = []
    for sentence in stale_tense(text, today):
        out.append((f"日期已過卻用現在式／未來式：{sentence}",
                    f"the sentence \"{sentence}\" describes a date before the posting date but is not in the past tense"))
    apostrophes, bare = name_problems(text)
    if apostrophes:
        out.append((f"人名含撇號 {'、'.join(apostrophes)}",
                    f"the names {', '.join(apostrophes)} use apostrophes; write Taiwanese names without apostrophes "
                    "(e.g. Li Chi-cheng)"))
    if bare:
        out.append((f"只寫 {'、'.join(bare)}，沒有全名",
                    f"{', '.join(bare)} appears without a full name; give the title and full name on first mention"))
    return out


def _squash(text):
    return re.sub(r"[\s，。、；：「」『』（）,.;:()\"'“”‘’!?！？]", "", text or "")


def attribution_flags(attributions, body):
    """引言核對：把「貼文說是誰說的」和原文句子並列給審核者，並檢查句子在原文找不找得到、說話者是否在同一段"""
    from difflib import SequenceMatcher
    lines = [line for line in body.split("\n") if line.strip()]
    flags = []
    for a in attributions:
        sentence, name = a.source_sentence.strip(), a.source_name.strip()
        flag = f"引言核對：{a.speaker_in_post} ← 原文{name or '（沒寫）'}：「{sentence[:60]}{'…' if len(sentence) > 60 else ''}」"
        target = _squash(sentence)
        best = max(lines, default="", key=lambda line: SequenceMatcher(None, _squash(line), target)
                   .find_longest_match(0, len(_squash(line)), 0, len(target)).size)
        squashed = _squash(best)
        found = target and SequenceMatcher(None, squashed, target).find_longest_match(
            0, len(squashed), 0, len(target)).size >= max(6, len(target) * 0.6)
        if not found:
            flag += "（原文找不到這句，可能是改寫時自己加的）"
        elif not name or name not in best:
            flag += f"（這句所在的段落沒有出現{name or '說話者'}，請確認是誰說的）"
        flags.append(flag)
    return flags


def recent_openings(drafts, exclude_id=None, limit=5):
    """最近幾篇草稿的開頭，提供給 Claude 避免連續用類似的寫法"""
    rows = [d for key, d in drafts.items() if d.get("post_text") and str(key) != str(exclude_id)]
    rows.sort(key=lambda d: d.get("created_at", ""), reverse=True)
    return [" ".join(d["post_text"].split()[:8]) for d in rows[:limit]]


def generate(client, system, cand, rewrite=None, recent=(), today=None):
    """產生一篇草稿；正文超過預算、含網址、含中文、以院名開頭、時態或人名寫法有問題時帶著原因重試一次
    rewrite：LINE 上「重寫 N：指示」→ {"previous": 目前版本全文, "instruction": 指示}
    recent：最近幾篇的開頭，要求這篇換一種寫法"""
    e, attrs = cand["entry"], cand["attrs"]
    folder = os.path.join(KIND["output_dir"], e["folder"])
    blocks = load_json(os.path.join(folder, "layout.json"), None)
    if blocks is None:
        raise RuntimeError("找不到 layout.json，請先重新擷取這篇（query_news.py）")
    title = attrs["title"].strip()
    body = layout_to_text(blocks, title)
    image = first_image(folder, blocks)
    hashtags_for_budget = []                 # 預算以「不附 hashtag」計算；之後若決定附 hashtag，會在組全文時扣掉
    budget = x_text.body_budget(hashtags_for_budget)

    today = today or datetime.now()
    base_text = (f"Title: {title}\nPublished on the website: {cand['publish_up']}\n"
                 f"Posting date on X: {today:%Y-%m-%d} (events before this date are in the past tense)\n\n{body}\n\n"
                 f"Budget for post_text: {budget} weighted characters. "
                 + ("The first photo of the article is attached; write image_alt_text for it."
                    if image else "No photo is attached; leave image_alt_text empty.")
                 + "\nWrite post_text and image_alt_text in English only, with no Chinese characters. "
                   "Write sensitive_flags and each uncertain_terms reason in Traditional Chinese (繁體中文).")
    if recent:
        base_text += ("\n\nRecent posts on this account opened like this. Use a clearly different opening:\n"
                      + "\n".join(f"- {line}..." for line in recent))
    if rewrite:
        base_text += (f"\n\nThe reviewer asked for a rewrite of the current draft:\n{rewrite['previous']}\n\n"
                      "Reviewer's instruction (in Chinese; follow it as long as it does not conflict with the "
                      f"accuracy rules): {rewrite['instruction'] or '（沒有指示，請換一種寫法）'}")
    content = []
    if image:
        with open(image[0], "rb") as f:
            content.append({"type": "image", "source": {"type": "base64", "media_type": image[1],
                                                       "data": base64.standard_b64encode(f.read()).decode()}})
    content.append({"type": "text", "text": base_text})

    usages, draft, problems = [], None, []
    for attempt in (1, 2):
        draft, usage = call_model(client, system, content)
        usages.append(usage)
        if draft is None:
            return {"status": "generation_failed",
                    "reason": f"{model_label()} 沒有產生草稿（stop_reason={usage['stop_reason']}）",
                    "usage": usages, "title": title, "has_image": bool(image)}
        draft.post_text = normalize_dates(draft.post_text)
        draft.image_alt_text = normalize_dates(draft.image_alt_text)
        n = x_text.weighted_length(draft.post_text)
        urls = [u for _, _, u in x_text.find_urls(draft.post_text)]
        chinese = CJK.findall(draft.post_text)
        quality = quality_problems(draft.post_text, today)
        problems = (([f"正文 {n} 超過預算 {budget}"] if n > budget else []) + [f"含網址 {u}" for u in urls]
                    + ([f"正文含中文 {'、'.join(chinese)}"] if chinese else []) + [zh for zh, _ in quality])
        opens_with_name = starts_with_hospital(draft.post_text)
        if not problems and not opens_with_name:
            break
        if attempt == 1:
            reasons = problems + (["以院名開頭"] if opens_with_name else [])
            log(f"  {cand['joomla_id']} 第 1 次不合格（{'；'.join(reasons)}），重試")
            fix = (f"\n\nYour previous draft was:\n{draft.post_text}\n\nIt is not acceptable: "
                   + ("; ".join(([f"its weighted length is {n}, it must be at most {budget}"] if n > budget else [])
                                + [f"it contains a link-like text '{u}'" for u in urls]
                                + ([f"it contains Chinese characters ({', '.join(chinese)}); use English or "
                                    "romanization only"] if chinese else [])
                                + [en for _, en in quality]
                                + (["it begins with the hospital's name; open with the news itself and say "
                                    "'our team' if the hospital must be mentioned"] if opens_with_name else [])))
                   + ". Write a new draft that fixes this.")
            content = content[:-1] + [{"type": "text", "text": base_text + fix}]

    # 開頭、時態、人名是寫作問題，不擋發佈，提醒審核者在 LINE 上修改
    flags = (list(draft.sensitive_flags) + attribution_flags(getattr(draft, "attributions", []) or [], body)
             + (["開頭仍是院名，建議用【修改】調整"] if opens_with_name else [])
             + [f"請修改：{zh}" for zh, _ in quality])
    hashtags = [h.lstrip("#").strip() for h in draft.hashtags if h.strip()][:2]
    full = x_text.compose_post(draft.post_text, hashtags if USE_HASHTAGS else [])
    final_problems = x_text.check_post(full)
    status = "draft_ok" if not problems and not final_problems else "needs_edit"
    return {
        "status": status,
        "problems": problems + [p for p in final_problems if p not in problems],
        "title": title,
        "has_image": bool(image),
        "post_text": draft.post_text,
        "full_text": full,
        "weighted": x_text.weighted_length(full),
        "hashtags_suggested": hashtags,
        "image_alt_text": draft.image_alt_text if image else "",
        "uncertain_terms": [t.model_dump() for t in draft.uncertain_terms],
        "attributions": [a.model_dump() for a in getattr(draft, "attributions", []) or []],
        "sensitive_flags": flags,
        "usage": usages,
    }


def write_review(results):
    path = os.path.join(OUT_DIR, f"review_{datetime.now():%Y%m%d_%H%M%S}.md")
    total = sum(u["usd"] for r in results for u in r["result"].get("usage", []))
    lines = [f"# 英文 X 貼文草稿（{NOW()}）", "",
             (f"模型 {model_label()}（思考模式{'開' if LOCAL_THINKING else '關'}）｜共 {len(results)} 篇｜不需費用｜"
              if LLM == "local" else
              f"模型 {MODEL}（effort {EFFORT}）｜共 {len(results)} 篇｜Claude 費用約 US${total:.3f}｜")
             +
             f"hashtag {'附上' if USE_HASHTAGS else '不附（只列建議）'}｜上限 {x_text.MAX_WEIGHTED_LENGTH}", ""]
    for i, r in enumerate(results, 1):
        d, c = r["result"], r["cand"]
        lines += [f"## {i}. {d['title']}", "",
                  f"官網 {c['joomla_id']}｜發佈 {c['publish_up']}｜狀態 **{d['status']}**", ""]
        if d["status"] == "generation_failed":
            lines += [f"> {d['reason']}", ""]
            continue
        if d["sensitive_flags"]:
            lines += ["⚠️ " + "；".join(d["sensitive_flags"]), ""]
        if d["problems"]:
            lines += ["❌ " + "；".join(d["problems"]), ""]
        lines += ["```text", d["full_text"], "```", "",
                  f"字數 {d['weighted']}/{x_text.MAX_WEIGHTED_LENGTH}"
                  + (f"｜建議 hashtag：{' '.join('#' + h for h in d['hashtags_suggested'])}" if d["hashtags_suggested"] else ""), ""]
        if d["has_image"]:
            lines += [f"附圖 alt text：{d['image_alt_text']}", ""]
        if d["uncertain_terms"]:
            lines += ["不確定譯名："] + [f"- {t['source']} → {t['used']}（{t['reason']}）" for t in d["uncertain_terms"]] + [""]
        u = d["usage"][-1]
        lines += [f"<sub>token：輸入 {u['input']}、快取寫入 {u['cache_write']}、快取讀取 {u['cache_read']}、輸出 {u['output']}"
                  f"｜嘗試 {len(d['usage'])} 次｜約 US${sum(x['usd'] for x in d['usage']):.4f}｜{u['model']}</sub>", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path




# ── 雲端（Cloud Functions admin 端點）────────────────────
def cloud_list(with_webhook=False):
    r = requests.get(f"{CLOUD_URL}/admin_list_x_posts", headers=CLOUD_HEADERS, timeout=60, verify=False)
    r.raise_for_status()
    data = r.json()
    return (data["posts"], data.get("webhook") or {}) if with_webhook else data["posts"]


def cloud_state():
    """雲端現況：草稿（posts）、選文清單（candidates）"""
    r = requests.get(f"{CLOUD_URL}/admin_list_x_posts", headers=CLOUD_HEADERS, timeout=60, verify=False)
    r.raise_for_status()
    return r.json()


def cloud_state_with_portal():
    """每 10 分鐘的排程可能遇到院內 Portal 認證過期：連不上就登入一次再試"""
    try:
        return cloud_state()
    except (requests.RequestException, ValueError):
        from auto_checkin import portal_login
        portal_login()
        return cloud_state()


def cloud_candidates(payload):
    return cloud_call(payload, "admin_x_candidates")


def cloud_call(payload, endpoint="admin_put_x_draft"):
    r = requests.post(f"{CLOUD_URL}/{endpoint}", headers=CLOUD_HEADERS, json=payload, timeout=60, verify=False)
    try:
        data = r.json()
    except ValueError:
        data = {"ok": False, "error": f"HTTP {r.status_code}"}
    if r.status_code != 200 or not data.get("ok"):
        raise RuntimeError(f"雲端回應 {r.status_code}：{data.get('error') or r.text[:200]}")
    return data


def shrink_image(content):
    """超過雲端可存的大小時縮圖並轉成 JPEG"""
    from PIL import Image
    image = Image.open(io.BytesIO(content)).convert("RGB")
    for side, quality in ((2048, 85), (1600, 80), (1280, 75), (1024, 70)):
        resized = image.copy()
        resized.thumbnail((side, side))
        buffer = io.BytesIO()
        resized.save(buffer, "JPEG", quality=quality)
        if buffer.tell() <= MAX_STORED_IMAGE:
            return buffer.getvalue()
    raise RuntimeError("縮圖後仍超過雲端可存的大小")


def store_image(joomla_id, image_url):
    """把官網的摘要圖片存到雲端：雲端主機連不上官網，發文時要用這一份"""
    resp = requests.get(image_url, timeout=30, verify=False)
    resp.raise_for_status()
    content, content_type = resp.content, resp.headers.get("content-type", "").split(";")[0].strip()
    if not content_type.startswith("image/"):
        raise RuntimeError(f"官網回傳的不是圖片（{content_type or '沒有類型'}）")
    if len(content) > MAX_STORED_IMAGE:
        content, content_type = shrink_image(content), "image/jpeg"
    cloud_call({"action": "image", "joomlaId": int(joomla_id), "contentType": content_type,
                "data": base64.b64encode(content).decode()})
    return len(content)


def send_draft(cand, r, rewrite=False):
    """草稿送雲端前先存圖片；圖片失敗不擋草稿，發文時會由審核者決定要不要不附圖"""
    image_url = intro_image_url(cand["attrs"])
    if image_url and r["status"] != "generation_failed":
        try:
            store_image(cand["joomla_id"], image_url)
        except Exception as ex:
            log(f"  {cand['joomla_id']} 圖片存到雲端失敗：{type(ex).__name__}: {ex}")
    return cloud_call(draft_payload(cand, r, rewrite=rewrite))


def draft_payload(cand, r, rewrite=False):
    """本機草稿 → admin_put_x_draft 的內容"""
    payload = {"joomlaId": cand["joomla_id"], "title": r["title"], "publishUp": cand["publish_up"],
               "imageUrl": intro_image_url(cand["attrs"]), "rewrite": rewrite}
    if r["status"] == "generation_failed":
        return {**payload, "generationFailed": True, "failReason": r.get("reason", "")}
    return {**payload, "sensitiveFlags": r["sensitive_flags"], "uncertainTerms": r["uncertain_terms"],
            "version": {"text": r["post_text"], "hashtags": r["hashtags_suggested"] if USE_HASHTAGS else [],
                        "altText": r["image_alt_text"]}}


def candidate_for(jid, checklist):
    """雲端草稿對應回本機 checklist 與官網文章（重寫用）"""
    for unid, e in checklist.items():
        if e.get("joomla_id") and int(e["joomla_id"]) == int(jid):
            attrs = fetch_article(jid)
            if attrs is None:
                return None
            return {"unid": unid, "entry": e, "joomla_id": int(jid), "attrs": attrs,
                    "publish_up": (attrs.get("publish_up") or "")[:10]}
    return None


def print_status(posts):
    label = {"pending": "待審", "posting": "發佈中", "posted": "已發佈", "post_failed": "發佈失敗", "rejected": "已退件",
             "rewrite_requested": "等待重寫", "generation_failed": "產生失敗", "expired": "已過期"}
    if not posts:
        print("雲端沒有任何英文 X 貼文草稿")
    for p in sorted(posts, key=lambda p: p.get("createdAt", 0)):
        no = f"#{p['shortNo']}" if p.get("status") in ACTIVE else ""
        extra = " 測試" if p.get("testPost") else ""
        print(f"{no:>4} {p['joomlaId']} [{label.get(p['status'], p['status'])}{extra}] v{p.get('currentVersion', 0)} "
              f"{p.get('title', '')}")


def main():
    parser = argparse.ArgumentParser(description="新聞稿 → 英文 X 貼文草稿（送雲端由 LINE 審核；本程式不會發文）")
    parser.add_argument("--ids", nargs="+", help="只處理這些官網文章 ID（仍須已發佈）")
    parser.add_argument("--days", type=int, default=LOOKBACK_DAYS, help=f"回溯天數（預設 {LOOKBACK_DAYS}）")
    parser.add_argument("--limit", type=int, default=None, help="本次最多處理幾篇（--local-only 預設 5，其他預設不限）")
    parser.add_argument("--selected", action="store_true", help="改寫 LINE 上選中的文章與「重寫」要求；沒有要處理的就直接結束")
    parser.add_argument("--force", action="store_true", help="本機已有草稿也重新呼叫 Claude")
    parser.add_argument("--dry-run", action="store_true", help="只列出會處理哪些文章，不呼叫 Claude、不送雲端")
    parser.add_argument("--local-only", action="store_true", help="只在本機產生草稿，不送雲端")
    parser.add_argument("--status", action="store_true", help="列出雲端所有草稿與狀態")
    parser.add_argument("--repush", metavar="ID", help="重新推播某篇（官網文章 ID）的 LINE 審核訊息")
    parser.add_argument("--delete-test", metavar="ID", help="刪除雲端某篇的測試資料")
    parser.add_argument("--whoami", action="store_true", help="確認雲端的 X 憑證屬於哪個帳號、目前是測試或正式模式（不發文）")
    parser.add_argument("--sync-images", action="store_true", help="把待審草稿的摘要圖片補存到雲端（不呼叫 Claude）")
    args = parser.parse_args()
    os.makedirs(OUT_DIR, exist_ok=True)
    if args.local_only and args.limit is None:
        args.limit = 5

    use_cloud = not args.local_only
    selected_mode = args.selected and use_cloud
    offer_mode = use_cloud and not args.ids and not selected_mode   # 預設只列標題讓人選文，不呼叫 Claude
    if use_cloud and not (CLOUD_URL and CLOUD_HEADERS["X-Admin-Secret"]):
        log("錯誤：.env 缺少 STORE_AUTH_FUNCTIONS_BASE_URL／ADMIN_SHARED_SECRET（或改用 --local-only）")
        return 1

    # 管理用的單一動作
    if args.whoami:
        r = requests.get(f"{CLOUD_URL}/admin_x_whoami", headers=CLOUD_HEADERS, timeout=60, verify=False)
        try:
            d = r.json()
        except ValueError:
            d = {"ok": False, "error": f"HTTP {r.status_code}"}
        mode = {"live": "正式（會真的發到 X）", "test": "測試（不會發到 X）"}.get(d.get("mode"), d.get("mode"))
        if d.get("ok"):
            print(f"X 憑證屬於：@{d['username']}（{d['name']}）｜發文模式：{mode}")
            return 0
        print(f"X 憑證檢查失敗：{d.get('error')}｜發文模式：{mode}")
        return 1
    if args.status:
        posts, hook = cloud_list(with_webhook=True)
        print_status(posts)
        if hook:
            at = datetime.fromtimestamp(hook["at"]).strftime("%m/%d %H:%M:%S")
            if hook.get("invalidSignature"):
                print(f"\nLINE webhook 最後一次：{at} 簽章不符（NOTIFY_LINE_CHANNEL_SECRET 不是 Agent_Peter 這個 channel 的）")
            else:
                who = "審核者本人" if hook.get("user_matched") else (
                    "不是審核者（或 ADMIN_NOTIFY_LINE_USER_ID 不符）" if hook.get("reviewer_set") else "雲端沒有設定審核者")
                print(f"\nLINE webhook 最後一次：{at} {hook.get('type')} {hook.get('postbackAction', '')}｜{who}"
                      + (f"｜錯誤：{hook['error']}" if hook.get("error") else ""))
        else:
            print("\nLINE webhook：還沒收到過任何事件")
        return 0
    if args.sync_images:
        failed = 0
        targets = [p for p in cloud_list() if p.get("status") in ("pending", "post_failed") and p.get("imageUrl")]
        for p in targets:
            try:
                size = store_image(p["joomlaId"], p["imageUrl"])
                log(f"#{p.get('shortNo')} {p['joomlaId']} 圖片已存到雲端（{size // 1024} KB）")
            except Exception as ex:
                failed += 1
                log(f"#{p.get('shortNo')} {p['joomlaId']} 圖片存到雲端失敗：{type(ex).__name__}: {ex}")
        log(f"補存圖片完成：成功 {len(targets) - failed} 篇、失敗 {failed} 篇")
        return 1 if failed else 0
    if args.repush or args.delete_test:
        action, jid = ("repush", args.repush) if args.repush else ("delete", args.delete_test)
        try:
            cloud_call({"action": action, "joomlaId": int(jid)})
            log(f"{'已重新推播' if action == 'repush' else '已刪除雲端測試資料'}：{jid}")
            return 0
        except Exception as ex:
            log(f"{jid} {action} 失敗：{ex}")
            return 1

    summary = {"run_at": NOW(), "error": None, "offered": 0, "created": [], "rewritten": [], "failed": [],
               "expired": [], "pending": 0, "post_failed": 0}

    def finish(code):
        if not args.dry_run and use_cloud and not selected_mode:   # 週報只看每週排程的結果
            save_json(LAST_RUN, summary)
        return code

    # 1. 雲端現況（順便讓雲端把 7 天沒處理的設為過期）
    posts, candidate_doc = [], {}
    if use_cloud:
        try:
            state = cloud_state_with_portal() if selected_mode else cloud_state()
            posts, candidate_doc = state["posts"], state.get("candidates") or {}
        except Exception as ex:
            summary["error"] = f"連不到雲端：{ex}"
            log(summary["error"])
            return finish(1)

    queued = [i for i in candidate_doc.get("items") or [] if i.get("state") in ("selected", "generating")]
    rewrites = [p for p in posts if p.get("status") == "rewrite_requested"]
    if selected_mode and not queued and not rewrites:
        return 0                            # 每 10 分鐘執行一次，沒事就安靜結束

    # 2. 官網已下架的文章，未結案的草稿設為過期（sdd7 §6）
    if use_cloud and not args.dry_run and not selected_mode:
        for p in posts:
            if p.get("status") not in ACTIVE or p.get("status") == "posting":
                continue
            attrs = fetch_article(p["joomlaId"])
            if attrs is None or attrs.get("state") != 1:
                try:
                    cloud_call({"action": "expire", "joomlaId": p["joomlaId"], "reason": "官網文章已下架或刪除"})
                    summary["expired"].append({"id": p["joomlaId"], "title": p.get("title", "")})
                    log(f"官網已下架，設為過期：{p['joomlaId']} {p.get('title', '')}")
                except Exception as ex:
                    log(f"設為過期失敗 {p['joomlaId']}：{ex}")

    # 3. 挑出新文章
    cloud_ids = {int(p["joomlaId"]) for p in posts} if use_cloud else None
    picked, skipped = ([], []) if selected_mode else find_candidates(args, cloud_ids)
    for jid, why in skipped:
        log(f"略過 {jid}：{why}")

    # 預設流程：只把標題送到 LINE 讓審核者選文，這一步不呼叫 Claude
    if offer_mode:
        seen = {int(i) for i in candidate_doc.get("offeredIds") or []}
        offers = [c for c in picked if c["joomla_id"] not in seen]
        picked = []
        log(f"列入選文清單：{len(offers)} 篇；已選待改寫：{len(queued)} 篇；重寫要求：{len(rewrites)} 篇"
            + ("（dry-run）" if args.dry_run else ""))
        for c in offers:
            log(f"  {c['joomla_id']} {c['publish_up']} {c['attrs']['title'].strip()}")
        if offers and not args.dry_run:
            try:
                res = cloud_candidates({"action": "offer", "items": [
                    {"joomlaId": c["joomla_id"], "title": c["attrs"]["title"].strip(), "publishUp": c["publish_up"]}
                    for c in offers]})
                summary["offered"] = res.get("offered", 0)
                log(f"選文清單已推播到 LINE：{summary['offered']} 篇")
            except Exception as ex:
                summary["error"] = f"選文清單送出失敗：{ex}"
                log(summary["error"])
    else:
        log(f"要產生草稿：{len(picked)} 篇；已選待改寫：{len(queued)} 篇；重寫要求：{len(rewrites)} 篇"
            + ("（dry-run）" if args.dry_run else ""))
        for c in picked:
            log(f"  {c['joomla_id']} {c['publish_up']} {c['attrs']['title'].strip()}")

    client = None
    drafts = load_json(DRAFTS, {})
    results = []
    reuse_keys = ("status", "problems", "title", "has_image", "post_text", "full_text", "weighted",
                  "hashtags_suggested", "image_alt_text", "uncertain_terms", "sensitive_flags")
    needs_claude = rewrites or queued or any(args.force or str(c["joomla_id"]) not in drafts
                                   or drafts[str(c["joomla_id"])].get("status") == "generation_failed"
                                   for c in picked)
    if LLM not in ("claude", "local"):
        summary["error"] = f".env 的 X_DRAFT_LLM={LLM} 不是 claude 或 local"
        log("錯誤：" + summary["error"])
        return finish(1)
    if not args.dry_run and needs_claude and LLM == "local":
        log(f"改寫模型：{model_label()}（思考模式{'開' if LOCAL_THINKING else '關'}）")
    elif not args.dry_run and needs_claude:
        if not os.getenv("ANTHROPIC_API_KEY"):
            summary["error"] = ".env 沒有 ANTHROPIC_API_KEY"
            log("錯誤：" + summary["error"])
            return finish(1)
        client = anthropic.Anthropic()
    system = SYSTEM_PROMPT.format(glossary=glossary_text())

    def draft_for(c):
        """本機已有草稿（例如上次送雲端失敗）就沿用，不重新呼叫 Claude"""
        jid = c["joomla_id"]
        local = drafts.get(str(jid))
        if local and not args.force and local.get("status") != "generation_failed":
            r = {k: local[k] for k in reuse_keys}
            r["usage"] = []
            log(f"  {jid} 沿用本機草稿（不呼叫 Claude）")
            return r
        r = generate(client, system, c, recent=recent_openings(drafts, jid))
        drafts[str(jid)] = {**r, "joomla_id": jid, "unid": c["unid"], "publish_up": c["publish_up"],
                            "image_url": intro_image_url(c["attrs"]), "created_at": NOW()}
        save_json(DRAFTS, drafts)
        results.append({"cand": c, "result": r})
        return r

    # 4. 指定文章（--ids、--local-only）
    for c in ([] if args.dry_run else picked):
        jid = c["joomla_id"]
        try:
            r = draft_for(c)
            if use_cloud:
                res = send_draft(c, r)
                if res.get("result") == "created":
                    summary["created"].append({"id": jid, "no": res.get("shortNo"), "title": r["title"],
                                               "status": res.get("status")})
            log(f"  {jid} {r['status']}" + (f" 字數 {r['weighted']}" if "weighted" in r else "")
                + ("，已送雲端並推播" if use_cloud else ""))
        except Exception as ex:
            summary["failed"].append({"id": jid, "title": c["attrs"]["title"].strip(), "reason": str(ex)[:200]})
            log(f"  {jid} 失敗：{type(ex).__name__}: {ex}")

    checklist = load_json(KIND["checklist"], {})

    # 4-1. LINE 上選中的文章：先向雲端領取，同一篇不會被重複改寫
    claimed = []
    if use_cloud and queued and not args.dry_run:
        try:
            claimed = cloud_candidates({"action": "claim"}).get("claimed") or []
        except Exception as ex:
            summary["error"] = f"領取選文失敗：{ex}"
            log(summary["error"])
    for item in claimed:
        jid, title = int(item["joomlaId"]), item.get("title", "")
        try:
            if jid not in cloud_ids:
                c = candidate_for(jid, checklist)
                if c is None:
                    raise RuntimeError("本機 checklist 或官網找不到這篇")
                if c["attrs"].get("state") != 1:
                    raise RuntimeError(f"官網文章目前不是發佈狀態（state={c['attrs'].get('state')}）")
                r = draft_for(c)
                res = send_draft(c, r)
                if res.get("result") == "created":
                    summary["created"].append({"id": jid, "no": res.get("shortNo"), "title": r["title"],
                                               "status": res.get("status")})
                log(f"  {jid} 選文改寫完成：{r['status']}，已送雲端並推播")
            cloud_candidates({"action": "finish", "joomlaId": jid, "success": True})
        except Exception as ex:
            reason = str(ex)[:200]
            summary["failed"].append({"id": jid, "title": title, "reason": reason})
            log(f"  {jid} 選文改寫失敗：{type(ex).__name__}: {ex}")
            try:
                cloud_candidates({"action": "finish", "joomlaId": jid, "success": False, "reason": reason})
            except Exception as ex2:
                log(f"  {jid} 回報改寫失敗時出錯：{ex2}")

    # 5. LINE 上「重寫 N」的要求
    for p in ([] if args.dry_run else rewrites):
        jid = p["joomlaId"]
        try:
            c = candidate_for(jid, checklist)
            if c is None:
                raise RuntimeError("本機 checklist 或官網找不到這篇")
            versions = p.get("versions") or []
            previous = x_text.compose_post(versions[-1]["text"], versions[-1].get("hashtags") or []) if versions else ""
            r = generate(client, system, c, rewrite={"previous": previous,
                                                     "instruction": p.get("rewriteInstruction", "")},
                         recent=recent_openings(drafts, jid))
            drafts[str(jid)] = {**r, "joomla_id": jid, "unid": c["unid"], "publish_up": c["publish_up"],
                                "image_url": intro_image_url(c["attrs"]), "created_at": NOW(),
                                "rewrite_instruction": p.get("rewriteInstruction", "")}
            save_json(DRAFTS, drafts)
            results.append({"cand": c, "result": r})
            send_draft(c, r, rewrite=True)
            summary["rewritten"].append({"id": jid, "no": p.get("shortNo"), "title": r["title"]})
            log(f"  {jid} 重寫完成（{p.get('rewriteInstruction', '')}），已送雲端並推播")
        except Exception as ex:
            summary["failed"].append({"id": jid, "title": p.get("title", ""), "reason": f"重寫失敗：{str(ex)[:200]}"})
            log(f"  {jid} 重寫失敗：{type(ex).__name__}: {ex}")

    if results:
        log(f"審閱檔：{write_review(results)}")

    # 6. 目前待審數量（週報用）
    if use_cloud and not args.dry_run and not selected_mode:
        try:
            posts = cloud_list()
            summary["pending"] = sum(1 for p in posts
                                     if p.get("status") in ("pending", "rewrite_requested", "generation_failed"))
            summary["post_failed"] = sum(1 for p in posts if p.get("status") == "post_failed")
        except Exception as ex:
            log(f"查詢待審數量失敗：{ex}")
    return finish(1 if summary["failed"] or summary["error"] else 0)


if __name__ == "__main__":
    sys.exit(main())
