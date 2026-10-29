"""
從 Notes「電子薪資條」（elsPayment.nsf）匯出本人歷年薪資條成 CSV（sdd6.md）。

    venv32\\Scripts\\python.exe payslip\\export_payslip.py

執行前請關閉 Notes 用戶端。輸出 payslip/output/payslip.csv（已列入 .gitignore），
接著自動呼叫 make_payslip_chart.py 重畫長條圖。
畫面只印筆數、年月範圍、核對結果，不印金額。身分證字號、銀行帳號不輸出。
"""
from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

SERVER = "hladmin2/medicine/Tzuchi"
DB_PATH = "elsPayment.nsf"
VIEW = "所有薪資條"
OUTPUT_DIR = Path(__file__).resolve().parent / "output"
CSV_PATH = OUTPUT_DIR / "payslip.csv"

FIXED_COLUMNS = ["年月", "發薪日", "表單", "獎金註記", "部門", "應發合計", "應扣合計", "實發金額"]


def parse_item(raw: str) -> tuple[str, str, int, str] | None:
    """解析明細字串「代碼:名稱:會計科目:…:正負:金額:備註」。

    回傳 (代碼, 名稱, 金額, 備註)；格式不符回 None。金額為 0 的項目也照常回傳，
    由呼叫端決定要不要略過。備註可能含冒號，所以最多切 12 刀。
    """
    parts = str(raw).split(":", 12)
    if len(parts) < 12 or not parts[1]:
        return None
    try:
        amount = int(float(parts[11]))
    except ValueError:
        return None
    memo = parts[12] if len(parts) > 12 else ""
    return parts[0], parts[1], amount, memo


def roc_to_iso(roc: str) -> str:
    """民國日期「1101029」→「2021-10-29」；格式不符原樣回傳。"""
    roc = (roc or "").strip()
    if len(roc) == 7 and roc.isdigit():
        return f"{int(roc[:3]) + 1911}-{roc[3:5]}-{roc[5:]}"
    return roc


def collect_items(item_strings) -> tuple[dict[str, int], list[tuple[str, str]]]:
    """把一張薪資條的明細字串彙總成 {名稱: 金額}（同名項目相加，略過 0 元），
    另回傳 (代碼, 名稱) 清單供欄位排序用。"""
    items: dict[str, int] = {}
    codes: list[tuple[str, str]] = []
    for raw in item_strings:
        parsed = parse_item(raw)
        if parsed is None:
            continue
        code, name, amount, _memo = parsed
        if amount == 0:
            continue
        items[name] = items.get(name, 0) + amount
        codes.append((code, name))
    return items, codes


def check_totals(items: dict[str, int], add: int, deduct: int, net: int) -> list[str]:
    """核對明細加總與表頭合計，回傳不符的說明（空清單表示一致）。"""
    problems = []
    plus = sum(v for v in items.values() if v > 0)
    minus = sum(v for v in items.values() if v < 0)
    if plus != add:
        problems.append("應發")
    if minus != deduct:
        problems.append("應扣")
    if add + deduct != net:
        problems.append("實發")
    return problems


def _first(doc, name: str):
    v = doc.GetItemValue(name)
    return v[0] if v else ""


def _int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def read_payslips():
    import win32com.client
    from dotenv import load_dotenv

    load_dotenv()
    notes = win32com.client.Dispatch("Lotus.NotesSession")
    notes.Initialize(os.getenv("NOTES_PASSWORD", ""))
    db = notes.GetDatabase(SERVER, DB_PATH)
    if not db.IsOpen:
        db.Open(SERVER, DB_PATH)
    view = db.GetView(VIEW)

    rows = []
    doc = view.GetFirstDocument()
    while doc:
        # 固定項目在 fd_ItmeNamePay；績效獎金、加班費、停車位費用等「其他給付／扣款」
        # 另存在 fd_OtherPayment，兩者合起來才等於應發／應扣合計。
        item_strings = list(doc.GetItemValue("fd_ItmeNamePay")) or list(doc.GetItemValue("fd_ItmeName"))
        item_strings += list(doc.GetItemValue("fd_OtherPayment"))
        items, codes = collect_items(item_strings)
        year, month = str(_first(doc, "fd_PayYear")), str(_first(doc, "fd_PayMonth"))
        rows.append({
            "年月": f"{year}-{int(month):02d}" if year and month.isdigit() else f"{year}-{month}",
            "發薪日": roc_to_iso(str(_first(doc, "fd_BankADate"))),
            "表單": str(_first(doc, "Form")),
            "獎金註記": str(_first(doc, "fd_IsAward")),
            "部門": str(_first(doc, "fd_OrgDeptFullName")),
            "應發合計": _int(_first(doc, "fd_AddC")),
            "應扣合計": _int(_first(doc, "fd_DelC")),
            "實發金額": _int(_first(doc, "fd_PaymentC")),
            "_items": items,
            "_codes": codes,
        })
        doc = view.GetNextDocument(doc)
    return rows


def write_csv(rows, path: Path) -> list[str]:
    """依年月、發薪日排序寫出 CSV，回傳明細欄位名稱（依代碼排序）。"""
    code_of: dict[str, str] = {}
    for r in rows:
        for code, name in r["_codes"]:
            code_of.setdefault(name, code)
    item_columns = sorted(code_of, key=lambda n: (code_of[n], n))

    rows = sorted(rows, key=lambda r: (r["年月"], r["發薪日"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIXED_COLUMNS + item_columns)
        for r in rows:
            w.writerow([r[c] for c in FIXED_COLUMNS] + [r["_items"].get(n, "") for n in item_columns])
    return item_columns


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    print("讀取 Notes 電子薪資條…", flush=True)
    rows = read_payslips()
    if not rows:
        print("沒有讀到任何薪資條。")
        return
    item_columns = write_csv(rows, CSV_PATH)

    months = sorted(r["年月"] for r in rows)
    forms: dict[str, int] = {}
    for r in rows:
        forms[r["表單"]] = forms.get(r["表單"], 0) + 1
    mismatched = [(r["年月"], p) for r in rows if (p := check_totals(r["_items"], r["應發合計"], r["應扣合計"], r["實發金額"]))]

    print(f"共 {len(rows)} 筆，{months[0]} ～ {months[-1]}")
    print("表單：" + "、".join(f"{k} {v} 筆" for k, v in forms.items()))
    print(f"明細項目 {len(item_columns)} 種：" + "、".join(item_columns))
    if mismatched:
        print(f"⚠ {len(mismatched)} 筆明細加總與合計不符：" + "、".join(f"{m}({'/'.join(p)})" for m, p in mismatched))
    else:
        print("核對：每筆明細加總都與應發／應扣／實發合計一致")
    print(f"已輸出：{CSV_PATH}")

    # 匯出後順便重畫長條圖；畫圖只讀 CSV，之後也可單獨執行 make_payslip_chart.py。
    import make_payslip_chart
    make_payslip_chart.main()


if __name__ == "__main__":
    main()
