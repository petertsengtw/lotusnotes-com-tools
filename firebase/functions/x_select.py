"""
英文 X 貼文「選文」邏輯（sdd7.md §10）——純函式，不碰 Firestore、不連網路，方便測試。

每梯次先用 LINE 列出新聞的中文標題，審核者回覆編號後，本機才呼叫 Claude 改寫選中的文章，
沒選的文章不花 token。資料存在 Firestore 的 xMeta/candidates：
  items：[{no, joomlaId, title, publishUp, state}]
  offeredIds：列過的官網文章 ID（列過就不再列，避免同一篇每週重複出現）

state：offered（待選）→ selected（已選）→ generating（本機改寫中）→ done／failed；skipped（略過）
"""
from __future__ import annotations

import re
import unicodedata

from x_review import ReviewError

CLAIM_SECONDS = 30 * 60                     # 本機領走後超過這個時間沒有回報，視為中斷，可以重新領取
MAX_OFFERED_IDS = 1000
PICKABLE = ("offered", "skipped", "failed")
STATE_NOTE = {"selected": "已選，等待改寫", "generating": "改寫中", "done": "已改寫",
              "failed": "改寫失敗，可再選一次", "skipped": "已略過"}
FORMAT_HELP = "請回覆要改寫的編號，例如「選 1 3」或「選 1-3」；「全選」全部改寫；「略過」這批都不改寫"


def parse(text: str):
    """回傳 (動作, 編號) 或 None（不是選文指令）。動作：show／all／skip／pick／bad"""
    t = unicodedata.normalize("NFKC", text or "").strip()
    if t == "選文":
        return ("show", [])
    if t == "全選":
        return ("all", [])
    if t in ("略過", "全部略過"):
        return ("skip", [])
    m = re.fullmatch(r"選\s*:?\s*([\d\s,、~-]+)", t)
    if not m:
        return ("bad", []) if re.fullmatch(r"選\s*:?\s*", t) else None
    nums = []
    for part in re.split(r"[\s,、]+", m.group(1).strip()):
        r = re.fullmatch(r"(\d+)(?:[~-](\d+))?", part)
        if not r:
            return ("bad", [])
        start, end = int(r.group(1)), int(r.group(2) or r.group(1))
        if end < start or end - start > 100:
            return ("bad", [])
        nums.extend(range(start, end + 1))
    return ("pick", sorted(set(nums)))


def find(doc: dict, joomla_id) -> dict | None:
    return next((i for i in doc.get("items") or [] if int(i["joomlaId"]) == int(joomla_id)), None)


def offer(doc: dict, items: list[dict], now: float) -> tuple[dict, int]:
    """新梯次：回傳 (文件, 新列出幾篇)。沒有新文章時文件不變；上一梯次沒選的不再列，改寫失敗的重新列出"""
    doc = dict(doc or {})
    old = doc.get("items") or []
    seen = {int(i) for i in doc.get("offeredIds") or []}
    fresh, fresh_ids = [], set()
    for item in items:
        jid = int(item["joomlaId"])
        if jid not in seen and jid not in fresh_ids:
            fresh_ids.add(jid)
            fresh.append({"joomlaId": jid, "title": item.get("title", ""), "publishUp": item.get("publishUp", "")})
    if not fresh:
        return doc, 0
    retry = [{"joomlaId": i["joomlaId"], "title": i.get("title", ""), "publishUp": i.get("publishUp", "")}
             for i in old if i.get("state") == "failed"]
    active = [dict(i) for i in old if i.get("state") in ("selected", "generating")]
    listed = [{**i, "state": "offered"} for i in retry + fresh] + active
    for no, item in enumerate(listed, 1):
        item["no"] = no
    doc.update(items=listed, createdAt=now, offeredIds=sorted(seen | fresh_ids)[-MAX_OFFERED_IDS:])
    return doc, len(fresh)


def pick(doc: dict, nums: list[int] | None) -> tuple[dict, list[dict]]:
    """選文。nums=None 是全選。編號有誤時整批不生效"""
    items = doc.get("items") or []
    if nums is None:
        chosen = [i for i in items if i.get("state") in PICKABLE]
    else:
        by_no = {i.get("no"): i for i in items}
        wrong = [n for n in nums if n not in by_no]
        if wrong:
            raise ReviewError(f"沒有編號 {'、'.join(map(str, wrong))}，回「選文」可以看目前的清單")
        chosen = [by_no[n] for n in nums if by_no[n].get("state") in PICKABLE]
    for item in chosen:
        item["state"] = "selected"
        item.pop("failReason", None)
    return doc, chosen


def skip(doc: dict) -> tuple[dict, int]:
    count = 0
    for item in doc.get("items") or []:
        if item.get("state") == "offered":
            item["state"] = "skipped"
            count += 1
    return doc, count


def claim(doc: dict, token: str, now: float) -> dict:
    """本機領取已選的文章；同一篇不會被兩個程式同時改寫，中斷超過 30 分鐘的可以重新領取"""
    for item in doc.get("items") or []:
        stale = item.get("state") == "generating" and now - item.get("claimedAt", 0) > CLAIM_SECONDS
        if item.get("state") == "selected" or stale:
            item.update(state="generating", claimedAt=now, claimId=token)
    return doc


def claimed(doc: dict, token: str) -> list[dict]:
    return [i for i in doc.get("items") or [] if i.get("state") == "generating" and i.get("claimId") == token]


def finish(doc: dict, joomla_id, ok: bool, reason: str, now: float) -> dict:
    item = find(doc, joomla_id)
    if item is not None:
        item.update(state="done" if ok else "failed", finishedAt=now)
        if ok:
            item.pop("failReason", None)
        else:
            item["failReason"] = (reason or "")[:300]
    return doc


def _date(item: dict) -> str:
    date = item.get("publishUp") or ""
    return f"（{date[5:].replace('-', '/')}）" if len(date) >= 10 else ""


def list_text(doc: dict) -> str:
    items = sorted(doc.get("items") or [], key=lambda i: i.get("no", 0))
    if not items:
        return "目前沒有待選的新聞"
    waiting = sum(1 for i in items if i.get("state") in PICKABLE)
    lines = [f"【英文 X 貼文選文】本梯次 {len(items)} 篇"]
    for item in items:
        note = STATE_NOTE.get(item.get("state"))
        lines.append(f"{item.get('no')}. {item.get('title', '')}{_date(item)}" + (f"［{note}］" if note else ""))
    if waiting:
        lines += ["", FORMAT_HELP, "只有選中的文章才會呼叫 Claude 改寫"]
    return "\n".join(lines)
