"""
新聞稿 → 英文 X 貼文草稿（sdd7.md）

挑出官網「已發佈」（state=1）、發佈日在最近 N 天內、雲端還沒有草稿的新聞稿，
用 Claude 改寫成英文貼文，檢查 X 加權字數與網址後：
  - 送到雲端（admin_put_x_draft），雲端存進 Firestore 並用通知 bot 推播 LINE 審核訊息
  - 本機留一份 output_x/drafts.json 與給人看的 output_x/review_時間.md
每次執行也會：處理 LINE 上「重寫 N」的要求；把官網已下架文章的草稿設為過期；
結果寫到 output_x/last_run.json（news_daily.py 的週報通知用）。

本程式沒有任何發文到 X 的功能，也不持有 X 憑證——發文只能在 LINE 上按【發佈】【確定發佈】。

用法：
  venv32\\Scripts\\python.exe x_draft.py                  最近 14 天、最多 5 篇，送雲端審核
  venv32\\Scripts\\python.exe x_draft.py --ids 4740 4741  只處理指定的官網文章（仍須已發佈）
  venv32\\Scripts\\python.exe x_draft.py --dry-run        只列出會處理哪些文章，不呼叫 Claude、不送雲端
  venv32\\Scripts\\python.exe x_draft.py --local-only     只在本機產生草稿，不送雲端
  venv32\\Scripts\\python.exe x_draft.py --status         列出雲端所有草稿與狀態
  --repush ID  重新推播某篇的審核訊息；--delete-test ID  刪除雲端的測試資料（真的發到 X 的不能刪）
  --days N  回溯天數；--limit N  本次最多幾篇；--force  本機已有草稿也重新呼叫 Claude
"""
import os, sys, json, re, base64, argparse, urllib3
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

MODEL       = "claude-opus-5-5"
EFFORT      = "medium"
PRICE_IN, PRICE_OUT = 4.00, 20.00          # 美元／每百萬 token（Opus 5.5）；快取讀取 0.1 倍、寫入 1.25 倍
USE_HASHTAGS = os.getenv("X_USE_HASHTAGS", "0") == "1"   # hashtag 政策未定（sdd7 §9），先不附，只記錄建議
LOOKBACK_DAYS = int(os.getenv("X_DRAFT_LOOKBACK_DAYS", "14"))
MAX_IMAGE_BYTES = 5 * 1024 * 1024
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


class PostDraft(BaseModel):
    post_text: str = Field(description="English post body. No URLs, no hashtags, no @mentions.")
    hashtags: list[str] = Field(description="0-2 suggested hashtags without the # sign")
    image_alt_text: str = Field(description="English alt text for the attached photo, or empty string if there is no photo")
    uncertain_terms: list[UncertainTerm] = Field(description="Names or terms whose English rendering is not in the glossary or is uncertain")
    sensitive_flags: list[str] = Field(description="Points the human reviewer should check, written in Traditional Chinese; empty if none")


SYSTEM_PROMPT = """You write English posts for the official X (Twitter) account of Hualien Tzu Chi Hospital in Hualien, Taiwan. Each post is based on one Chinese news release that has already been published on the hospital's website. A staff member reviews every draft before anything is posted, so your job is to give them an accurate, ready-to-post draft and to point out anything they should double-check.

Audience: international readers — overseas medical partners, foreign patients and residents in Taiwan, and the global Tzu Chi community. Most of them cannot read the Chinese original, so the post must make sense entirely on its own.

Accuracy comes first. This is a hospital speaking in public, and medical errors or exaggeration would harm patients and the hospital's credibility.
- Use only facts stated in the release. Do not add numbers, dates, outcomes, comparisons ("first in Taiwan", "most advanced") or medical claims that the release does not state. If the release says something is a first or a record, you may say so, attributed as the release does.
- Keep medical statements as cautious as the original. Do not turn "may help" into "cures" or present a single case as a general result.
- Patient privacy: never add details that could identify a patient. Keep patients as anonymous as the release keeps them, or more so (e.g. "an 8-year-old girl" is fine if the release says it; do not add names, villages or schools).
- Use the glossary below for every name it covers, exactly as written there. For any person, department, organization or program not in the glossary, use a reasonable rendering and list it in uncertain_terms. For Taiwanese personal names not in the glossary, use the common Wade-Giles-style romanization with given-name hyphenation (e.g. 陳偉德 → Chen Wei-te) and list it.

Style:
- Third person, news tone, plain and warm. No hype words, no exclamation-mark chains, no emoji.
- Lead with what happened and why it matters to people; skip ceremony details and long title lists unless they are the news.
- Usually 2–3 sentences. Shorter is better than crowded.
- Never include a URL, web address, domain name (anything like example.com), @mention, or phrases that depend on a link such as "read more", "link below" or "see our website". Hashtags go only in the hashtags field, never in post_text.

Length: X counts length by weight — English letters, digits, spaces and ordinary punctuation count 1 each, curly quotes and dashes count 1, but the ellipsis character "…" and any Chinese characters count 2. post_text must not exceed the budget given in each request. Stay comfortably under it.

Other fields:
- hashtags: up to 2 short, widely used tags (no #), or none.
- image_alt_text: describe the attached photo factually for a screen-reader user, using the caption in the release when it identifies people or the event; one or two sentences. Empty string if no photo is attached.
- sensitive_flags: in Traditional Chinese, list anything the reviewer should look at closely — minors or identifiable patients, descriptions of treatment effects, drugs or devices, statistics you condensed, political or religious content, or anything you were unsure how to translate. Empty list if nothing stands out.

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


def generate(client, system, cand, rewrite=None):
    """產生一篇草稿；正文超過預算或含網址時帶著原因重試一次
    rewrite：LINE 上「重寫 N：指示」→ {"previous": 目前版本全文, "instruction": 指示}"""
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

    base_text = (f"Title: {title}\nPublished: {cand['publish_up']}\n\n{body}\n\n"
                 f"Budget for post_text: {budget} weighted characters. "
                 + ("The first photo of the article is attached; write image_alt_text for it."
                    if image else "No photo is attached; leave image_alt_text empty."))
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
        draft, usage = call_claude(client, system, content)
        usages.append(usage)
        if draft is None:
            return {"status": "generation_failed", "reason": f"Claude 拒答（stop_reason={usage['stop_reason']}）",
                    "usage": usages, "title": title, "has_image": bool(image)}
        n = x_text.weighted_length(draft.post_text)
        urls = [u for _, _, u in x_text.find_urls(draft.post_text)]
        problems = ([f"正文 {n} 超過預算 {budget}"] if n > budget else []) + [f"含網址 {u}" for u in urls]
        if not problems:
            break
        if attempt == 1:
            log(f"  {cand['joomla_id']} 第 1 次不合格（{'；'.join(problems)}），重試")
            fix = (f"\n\nYour previous draft was:\n{draft.post_text}\n\nIt is not acceptable: "
                   + ("; ".join(([f"its weighted length is {n}, it must be at most {budget}"] if n > budget else [])
                                + [f"it contains a link-like text '{u}'" for u in urls]))
                   + ". Write a new draft that fixes this.")
            content = content[:-1] + [{"type": "text", "text": base_text + fix}]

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
        "sensitive_flags": draft.sensitive_flags,
        "usage": usages,
    }


def write_review(results):
    path = os.path.join(OUT_DIR, f"review_{datetime.now():%Y%m%d_%H%M%S}.md")
    total = sum(u["usd"] for r in results for u in r["result"].get("usage", []))
    lines = [f"# 英文 X 貼文草稿（{NOW()}）", "",
             f"模型 {MODEL}（effort {EFFORT}）｜共 {len(results)} 篇｜Claude 費用約 US${total:.3f}｜"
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


def cloud_call(payload):
    r = requests.post(f"{CLOUD_URL}/admin_put_x_draft", headers=CLOUD_HEADERS, json=payload, timeout=60, verify=False)
    try:
        data = r.json()
    except ValueError:
        data = {"ok": False, "error": f"HTTP {r.status_code}"}
    if r.status_code != 200 or not data.get("ok"):
        raise RuntimeError(f"雲端回應 {r.status_code}：{data.get('error') or r.text[:200]}")
    return data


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
    parser.add_argument("--limit", type=int, default=5, help="本次最多處理幾篇（預設 5）")
    parser.add_argument("--force", action="store_true", help="本機已有草稿也重新呼叫 Claude")
    parser.add_argument("--dry-run", action="store_true", help="只列出會處理哪些文章，不呼叫 Claude、不送雲端")
    parser.add_argument("--local-only", action="store_true", help="只在本機產生草稿，不送雲端")
    parser.add_argument("--status", action="store_true", help="列出雲端所有草稿與狀態")
    parser.add_argument("--repush", metavar="ID", help="重新推播某篇（官網文章 ID）的 LINE 審核訊息")
    parser.add_argument("--delete-test", metavar="ID", help="刪除雲端某篇的測試資料")
    parser.add_argument("--whoami", action="store_true", help="確認雲端的 X 憑證屬於哪個帳號、目前是測試或正式模式（不發文）")
    args = parser.parse_args()
    os.makedirs(OUT_DIR, exist_ok=True)

    use_cloud = not args.local_only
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
    if args.repush or args.delete_test:
        action, jid = ("repush", args.repush) if args.repush else ("delete", args.delete_test)
        try:
            cloud_call({"action": action, "joomlaId": int(jid)})
            log(f"{'已重新推播' if action == 'repush' else '已刪除雲端測試資料'}：{jid}")
            return 0
        except Exception as ex:
            log(f"{jid} {action} 失敗：{ex}")
            return 1

    summary = {"run_at": NOW(), "error": None, "created": [], "rewritten": [], "failed": [], "expired": [],
               "pending": 0, "post_failed": 0}

    def finish(code):
        if not args.dry_run and use_cloud:
            save_json(LAST_RUN, summary)
        return code

    # 1. 雲端現況（順便讓雲端把 7 天沒處理的設為過期）
    posts = []
    if use_cloud:
        try:
            posts = cloud_list()
        except Exception as ex:
            summary["error"] = f"連不到雲端：{ex}"
            log(summary["error"])
            return finish(1)

    # 2. 官網已下架的文章，未結案的草稿設為過期（sdd7 §6）
    if use_cloud and not args.dry_run:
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
    picked, skipped = find_candidates(args, cloud_ids)
    rewrites = [p for p in posts if p.get("status") == "rewrite_requested"]
    for jid, why in skipped:
        log(f"略過 {jid}：{why}")
    log(f"要產生草稿：{len(picked)} 篇；重寫要求：{len(rewrites)} 篇" + ("（dry-run）" if args.dry_run else ""))
    for c in picked:
        log(f"  {c['joomla_id']} {c['publish_up']} {c['attrs']['title'].strip()}")

    client = None
    drafts = load_json(DRAFTS, {})
    results = []
    reuse_keys = ("status", "problems", "title", "has_image", "post_text", "full_text", "weighted",
                  "hashtags_suggested", "image_alt_text", "uncertain_terms", "sensitive_flags")
    needs_claude = rewrites or any(args.force or str(c["joomla_id"]) not in drafts
                                   or drafts[str(c["joomla_id"])].get("status") == "generation_failed"
                                   for c in picked)
    if not args.dry_run and needs_claude:
        if not os.getenv("ANTHROPIC_API_KEY"):
            summary["error"] = ".env 沒有 ANTHROPIC_API_KEY"
            log("錯誤：" + summary["error"])
            return finish(1)
        client = anthropic.Anthropic()
    system = SYSTEM_PROMPT.format(glossary=glossary_text())

    # 4. 新草稿：本機已有（例如第一階段產生過）就沿用，不重新呼叫 Claude
    for c in ([] if args.dry_run else picked):
        jid = c["joomla_id"]
        try:
            local = drafts.get(str(jid))
            if local and not args.force and local.get("status") != "generation_failed":
                r = {k: local[k] for k in reuse_keys}
                r["usage"] = []
                log(f"  {jid} 沿用本機草稿（不呼叫 Claude）")
            else:
                r = generate(client, system, c)
                drafts[str(jid)] = {**r, "joomla_id": jid, "unid": c["unid"], "publish_up": c["publish_up"],
                                    "image_url": intro_image_url(c["attrs"]), "created_at": NOW()}
                save_json(DRAFTS, drafts)
                results.append({"cand": c, "result": r})
            if use_cloud:
                res = cloud_call(draft_payload(c, r))
                if res.get("result") == "created":
                    summary["created"].append({"id": jid, "no": res.get("shortNo"), "title": r["title"],
                                               "status": res.get("status")})
            log(f"  {jid} {r['status']}" + (f" 字數 {r['weighted']}" if "weighted" in r else "")
                + ("，已送雲端並推播" if use_cloud else ""))
        except Exception as ex:
            summary["failed"].append({"id": jid, "title": c["attrs"]["title"].strip(), "reason": str(ex)[:200]})
            log(f"  {jid} 失敗：{type(ex).__name__}: {ex}")

    # 5. LINE 上「重寫 N」的要求
    checklist = load_json(KIND["checklist"], {})
    for p in ([] if args.dry_run else rewrites):
        jid = p["joomlaId"]
        try:
            c = candidate_for(jid, checklist)
            if c is None:
                raise RuntimeError("本機 checklist 或官網找不到這篇")
            versions = p.get("versions") or []
            previous = x_text.compose_post(versions[-1]["text"], versions[-1].get("hashtags") or []) if versions else ""
            r = generate(client, system, c, rewrite={"previous": previous,
                                                     "instruction": p.get("rewriteInstruction", "")})
            drafts[str(jid)] = {**r, "joomla_id": jid, "unid": c["unid"], "publish_up": c["publish_up"],
                                "image_url": intro_image_url(c["attrs"]), "created_at": NOW(),
                                "rewrite_instruction": p.get("rewriteInstruction", "")}
            save_json(DRAFTS, drafts)
            results.append({"cand": c, "result": r})
            cloud_call(draft_payload(c, r, rewrite=True))
            summary["rewritten"].append({"id": jid, "no": p.get("shortNo"), "title": r["title"]})
            log(f"  {jid} 重寫完成（{p.get('rewriteInstruction', '')}），已送雲端並推播")
        except Exception as ex:
            summary["failed"].append({"id": jid, "title": p.get("title", ""), "reason": f"重寫失敗：{str(ex)[:200]}"})
            log(f"  {jid} 重寫失敗：{type(ex).__name__}: {ex}")

    if results:
        log(f"審閱檔：{write_review(results)}")

    # 6. 目前待審數量（週報用）
    if use_cloud and not args.dry_run:
        try:
            posts = cloud_list()
            summary["pending"] = sum(1 for p in posts
                                     if p.get("status") in ("pending", "rewrite_requested", "generation_failed"))
            summary["post_failed"] = sum(1 for p in posts if p.get("status") == "post_failed")
        except Exception as ex:
            log(f"查詢待審數量失敗：{ex}")
    return finish(1 if summary["failed"] else 0)


if __name__ == "__main__":
    sys.exit(main())
