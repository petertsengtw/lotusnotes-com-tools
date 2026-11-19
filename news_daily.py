"""
新聞稿／日誌自動上稿（排程用）
用法: python news_daily.py [--days 7] [--kind news diary]
對每一種內容（預設新聞稿、日誌都跑）：
1. query_news.py --kind K --days N：從 Notes 擷取最近 N 天的文件（已下載的自動跳過）
2. upload_joomla.py --kind K：官網沒有的建成草稿；官網已有的只記 ID；標題相似的列為待確認
3. （.env 設 X_DRAFT_ENABLED=1 時）x_draft.py：已發佈的新聞稿用 Claude 產生英文 X 貼文草稿，送雲端由 LINE 審核（sdd7.md）
最後把各類結果合成一則 LINE 推播（每次都發，沒有新文章也發，才知道排程有執行）
執行過程完整寫入 news_daily.log
注意：HCL Notes 用戶端開著時 Notes 會被鎖住，排程時間要避開有人使用這台電腦的時段
"""
import os, sys, json, argparse, subprocess
from datetime import datetime

import requests
import urllib3
from dotenv import load_dotenv

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

BASE_DIR       = os.path.dirname(os.path.abspath(__file__))
PYTHON         = sys.executable
LOG_FILE       = os.path.join(BASE_DIR, "news_daily.log")
LINE_MAX_CHARS = 4800  # LINE 單則文字上限 5000，留一點餘裕

load_dotenv(os.path.join(BASE_DIR, ".env"))
import joomla_kinds   # 要在 load_dotenv 之後，分類 ID 等設定從 .env 讀


def log(text):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {text}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_step(name, cmd, timeout):
    """執行子程式，輸出完整寫入 log，回傳 (exit code, 輸出文字)"""
    log(f"── {name}：{' '.join(cmd)}")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run([PYTHON] + cmd, cwd=BASE_DIR, env=env, timeout=timeout,
                           stdin=subprocess.DEVNULL, capture_output=True)
        out = (p.stdout + p.stderr).decode("utf-8", errors="replace")
        code = p.returncode
    except subprocess.TimeoutExpired:
        out, code = f"執行超過 {timeout // 60} 分鐘，已中止", -1
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(out.rstrip() + "\n")
    log(f"── {name} 結束，exit code {code}")
    return code, out


def send_line(text):
    """比照 store/expiry_report.py：推播給 .env 的 LINE_USER_ID"""
    token   = os.getenv("LINE_CHANNEL_TOKEN", "")
    user_id = os.getenv("LINE_USER_ID", "")
    if not token or not user_id:
        raise RuntimeError(".env 缺少 LINE_CHANNEL_TOKEN／LINE_USER_ID")
    resp = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"to": user_id, "messages": [{"type": "text", "text": text[:LINE_MAX_CHARS]}]},
        timeout=15,
        verify=False,  # 院內網路 SSL 攔截，比照 auto_checkin.py
    )
    if resp.status_code != 200:
        raise RuntimeError(f"LINE push HTTP {resp.status_code}: {resp.text}")


def empty_summary(error):
    return {"error": error, "created": [], "existing": [], "review": [], "failed": [], "review_open": 0}


def build_section(kind, s):
    """單一類型（新聞稿／日誌）的通知段落"""
    k = joomla_kinds.KINDS[kind]
    parts = [f"\n【{k['label']}】"]
    if s.get("error"):
        parts.append(f"❌ 執行錯誤：{s['error']}")
    if s["created"]:
        parts.append(f"✅ 新建草稿 {len(s['created'])} 篇，請到後台審核發佈：")
        parts += [f"・{a['id']} {a['title']}" for a in s["created"]]
    if s["review"]:
        parts.append(f"⚠️ 待確認 {len(s['review'])} 篇（官網有相似標題，先不上傳）：")
        for a in s["review"]:
            parts.append(f"・{a['date'][5:]} {a['title']}")
            parts += [f"   ≈ {c[0]} {c[1]}（相似度 {c[2]}）" for c in a["candidates"]]
            parts.append(f"   不同篇: upload_joomla.py --kind {kind} --resolve {a['unid8']} new")
            parts.append(f"   同一篇: upload_joomla.py --kind {kind} --resolve {a['unid8']} {a['candidates'][0][0]}")
    if s["failed"]:
        parts.append(f"❌ 失敗 {len(s['failed'])} 篇（下次排程會自動重試）：")
        parts += [f"・{a['title']}：{a['reason']}" for a in s["failed"]]
    older = s.get("review_open", 0) - len(s["review"])
    if older > 0:
        parts.append(f"另有 {older} 篇之前的待確認還沒處理")
    if not (s.get("error") or s["created"] or s["review"] or s["failed"]):
        parts.append(f"✔️ 沒有新的{k['label']}需要上傳")
    return parts


def build_x_section(x):
    """英文 X 貼文段落（x_draft.py 的 output_x/last_run.json）"""
    parts = ["\n【英文 X 貼文】"]
    if x.get("error"):
        parts.append(f"❌ 執行錯誤：{x['error']}")
    if x.get("offered"):
        parts.append(f"📋 本梯次 {x['offered']} 篇新聞的標題已推播到 LINE，請回覆編號選擇要改寫的文章")
    if x.get("created"):
        parts.append(f"✅ 新草稿 {len(x['created'])} 篇，已推播到 LINE 待審：")
        parts += [f"・#{a['no']} {a['title']}" for a in x["created"]]
    if x.get("rewritten"):
        parts.append(f"🔁 重寫 {len(x['rewritten'])} 篇，已重新推播：")
        parts += [f"・#{a['no']} {a['title']}" for a in x["rewritten"]]
    if x.get("expired"):
        parts.append(f"⌛ 官網已下架，草稿設為過期 {len(x['expired'])} 篇")
    if x.get("failed"):
        parts.append(f"❌ 失敗 {len(x['failed'])} 篇：")
        parts += [f"・{a['title']}：{a['reason']}" for a in x["failed"]]
    if not (x.get("error") or x.get("offered") or x.get("created") or x.get("rewritten") or x.get("failed")):
        parts.append("✔️ 沒有新的新聞需要選文")
    if not x.get("error"):
        parts.append(f"目前待審 {x.get('pending', 0)} 篇、發佈失敗待處理 {x.get('post_failed', 0)} 篇（在 LINE 回「清單」可查看）")
    return parts


def ensure_portal():
    """通過院內 Portal 上網認證。排程一早執行時可能還沒認證，連外的請求會被導到認證頁
    （2026-10-19～11-02 LINE 通知逾時；2026-11-16 x_draft.py 連雲端收到非 JSON 回應）"""
    try:
        from auto_checkin import portal_login   # 匯入時不會操作 Notes；Portal 登入過程記在 checkin.log
        ok = portal_login()
    except Exception as ex:
        log(f"Portal 上網認證發生錯誤：{type(ex).__name__}: {ex}")
        return False
    log("Portal 上網認證：" + ("成功／已登入" if ok else "失敗，仍繼續執行"))
    return ok


def run_x_draft():
    """英文 X 貼文草稿；失敗不影響上稿與通知，只在通知裡顯示"""
    ensure_portal()                         # x_draft.py 要連 Claude API 與 Cloud Functions
    path = os.path.join(BASE_DIR, "output_x", "last_run.json")
    if os.path.exists(path):
        os.remove(path)
    code, out = run_step("英文 X 貼文草稿", ["x_draft.py"], timeout=30 * 60)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"error": f"x_draft.py 沒有產生結果（exit code {code}），請查看 news_daily.log"}


def build_message(results, x_result=None):
    """results: [(kind, summary)]；x_result：英文 X 貼文結果（沒有執行就是 None）"""
    parts = [f"[新聞稿／日誌自動上稿] {datetime.now():%Y-%m-%d %H:%M}"]
    for kind, s in results:
        parts += build_section(kind, s)
    if x_result is not None:
        parts += build_x_section(x_result)
    parts.append("\n詳細記錄：news_daily.log")
    return "\n".join(parts)


def notify(text):
    """發 LINE 通知，成功回傳 True；比照 auto_checkin.py 先登入 Portal 再發"""
    ensure_portal()
    try:
        send_line(text)
        log("LINE 通知已送出")
        return True
    except Exception as ex:
        log(f"LINE 通知失敗: {ex}")
        return False


def run_kind(kind, days):
    """擷取＋上傳一種內容，回傳結果摘要"""
    label = joomla_kinds.KINDS[kind]["label"]

    # 1. 從 Notes 擷取
    code, out = run_step(f"擷取{label}", ["query_news.py", "--kind", kind, "--days", str(days)], timeout=30 * 60)
    if code != 0:
        hint = "請關閉 HCL Notes 用戶端後再執行" if "鎖住" in out else "請查看 news_daily.log"
        return empty_summary(f"從 Notes 擷取{label}失敗，本次沒有上傳。{hint}")

    # 2. 上傳 Joomla（先刪掉舊摘要，避免讀到上一次的結果）
    summary_path = joomla_kinds.get(kind)["summary"]
    if os.path.exists(summary_path):
        os.remove(summary_path)
    code, out = run_step(f"上傳{label}", ["upload_joomla.py", "--kind", kind], timeout=30 * 60)
    try:
        with open(summary_path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return empty_summary(f"upload_joomla.py 沒有產生結果摘要（exit code {code}），請查看 news_daily.log")


def main():
    parser = argparse.ArgumentParser(description="新聞稿／日誌自動上稿（排程用）")
    parser.add_argument("--days", type=int, default=7, help="擷取最近幾天（預設 7，含今天）")
    parser.add_argument("--kind", nargs="+", choices=joomla_kinds.KINDS, default=list(joomla_kinds.KINDS),
                        help="要處理哪幾種（預設 news diary 都跑）")
    parser.add_argument("--no-x", action="store_true", help="這次不產生英文 X 貼文草稿")
    args = parser.parse_args()

    log(f"===== 自動上稿開始（{'、'.join(args.kind)}，最近 {args.days} 天）=====")
    results = [(kind, run_kind(kind, args.days)) for kind in args.kind]

    # 英文 X 貼文草稿（sdd7.md）：.env 設 X_DRAFT_ENABLED=1 才執行；要在新聞稿上傳之後跑
    x_result = None
    if os.getenv("X_DRAFT_ENABLED", "0") == "1" and "news" in args.kind and not args.no_x:
        x_result = run_x_draft()

    # 每次都發，沒有新文章也發，才知道排程有執行
    notify_ok = notify(build_message(results, x_result))

    log("===== 結束 =====")
    # 任何錯誤、失敗或通知失敗都回傳非 0，工作排程器的「上次執行結果」才看得出來
    failed = any(s.get("error") or s["failed"] for _, s in results)
    sys.exit(1 if failed or not notify_ok else 0)


if __name__ == "__main__":
    main()
