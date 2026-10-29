"""
依 payslip/output/payslip.csv 畫兩張長條圖（sdd6.md §4.4）：

  payslip_monthly.png  每月實發金額（月薪與獎勵金堆疊）
  payslip_yearly.png   每年應發金額依大類堆疊，頂端標實發合計

    venv32\\Scripts\\python.exe payslip\\make_payslip_chart.py

只讀 CSV，不需要 Notes。畫圖用 Pillow（venv32 沒有 matplotlib 可用）。
"""
from __future__ import annotations

import csv
import sys
from collections import OrderedDict, defaultdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUTPUT_DIR = Path(__file__).resolve().parent / "output"
CSV_PATH = OUTPUT_DIR / "payslip.csv"
FONT_REGULAR = r"C:\Windows\Fonts\msjh.ttc"
FONT_BOLD = r"C:\Windows\Fonts\msjhbd.ttc"

BG = (255, 255, 255)
INK = (33, 37, 41)
MUTED = (110, 117, 125)
GRID = (226, 230, 234)

# 應發項目的大類（依名稱關鍵字，由上往下第一個符合的為準）；扣項不分類。
CATEGORIES = OrderedDict([
    ("本薪", (["薪津"], (47, 94, 158))),
    ("加給津貼", (["加給", "津貼"], (92, 156, 207))),
    ("加班／積休", (["加班", "積休"], (240, 160, 60))),
    ("績效獎金", (["績效"], (56, 158, 110))),
    ("年終與其他獎金", (["年終", "紅包", "獎金"], (196, 84, 84))),
])
OTHER = ("其他", (150, 150, 150))
MONTHLY_COLORS = {"每月薪資條": (47, 94, 158), "獎勵金": (196, 84, 84)}

FIXED = {"年月", "發薪日", "表單", "獎金註記", "部門", "應發合計", "應扣合計", "實發金額"}


def font(size, bold=False):
    return ImageFont.truetype(FONT_BOLD if bold else FONT_REGULAR, size)


def category_of(name: str) -> str:
    for cat, (keywords, _color) in CATEGORIES.items():
        if any(k in name for k in keywords):
            return cat
    return OTHER[0]


def color_of(cat: str):
    return CATEGORIES[cat][1] if cat in CATEGORIES else OTHER[1]


def load_rows(path: Path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def to_int(s) -> int:
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return 0


def money(n: int) -> str:
    return f"{n:,}"


def nice_max(v: int) -> tuple[int, int]:
    """Y 軸上限與刻度間距（取 1/2/5 × 10^n，大約 5 格）。"""
    if v <= 0:
        return 1, 1
    raw = v / 5
    mag = 10 ** (len(str(int(raw))) - 1)
    for m in (1, 2, 5, 10):
        step = m * mag
        if step >= raw:
            break
    top = ((v + step - 1) // step) * step
    return top, step


def monthly_series(rows):
    """{年月: {表單: 實發}}，依年月排序。"""
    data: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        data[r["年月"]][r["表單"]] += to_int(r["實發金額"])
    return OrderedDict(sorted(data.items()))


def yearly_series(rows):
    """回傳 ({年: {大類: 金額}}, {年: 實發合計}, {年: 月份數})。"""
    item_cols = [c for c in rows[0].keys() if c not in FIXED] if rows else []
    gross: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    net: dict[str, int] = defaultdict(int)
    months: dict[str, set] = defaultdict(set)
    for r in rows:
        year = r["年月"][:4]
        net[year] += to_int(r["實發金額"])
        if r["表單"] == "每月薪資條":
            months[year].add(r["年月"])
        for c in item_cols:
            v = to_int(r.get(c))
            if v > 0:
                gross[year][category_of(c)] += v
    years = sorted(gross)
    return ({y: gross[y] for y in years}, {y: net[y] for y in years}, {y: len(months[y]) for y in years})


def draw_axes(d, left, top, right, bottom, ymax, step):
    f = font(16)
    v = 0
    while v <= ymax:
        y = bottom - (bottom - top) * v / ymax
        d.line([(left, y), (right, y)], fill=GRID, width=1)
        label = money(v)
        w = d.textlength(label, font=f)
        d.text((left - 10 - w, y - 11), label, font=f, fill=MUTED)
        v += step
    d.line([(left, bottom), (right, bottom)], fill=INK, width=2)


def draw_legend(d, x, y, items):
    f = font(18)
    for label, color in items:
        d.rectangle([x, y + 4, x + 18, y + 22], fill=color)
        d.text((x + 26, y), label, font=f, fill=INK)
        x += 26 + d.textlength(label, font=f) + 30


def make_monthly(rows, path: Path):
    series = monthly_series(rows)
    keys = list(series)
    bar, gap = 18, 8
    left, right_pad, top, bottom_pad = 110, 40, 120, 110
    width = max(1000, left + len(keys) * (bar + gap) + right_pad)
    height = 640
    bottom = height - bottom_pad
    ymax, step = nice_max(max(sum(v.values()) for v in series.values()))

    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)
    d.text((left, 28), "每月實發金額", font=font(30, True), fill=INK)
    d.text((left, 70), f"{keys[0]} ～ {keys[-1]}，共 {len(keys)} 個月（同月有獎勵金時疊在月薪上方）", font=font(17), fill=MUTED)
    draw_legend(d, width - 330, 34, [(k, c) for k, c in MONTHLY_COLORS.items()])
    draw_axes(d, left, top, width - right_pad, bottom, ymax, step)

    f_month, f_year = font(13), font(18, True)
    prev_year = None
    for i, ym in enumerate(keys):
        x0 = left + gap + i * (bar + gap)
        y = bottom
        for form, color in MONTHLY_COLORS.items():
            v = series[ym].get(form, 0)
            if v <= 0:
                continue
            h = (bottom - top) * v / ymax
            d.rectangle([x0, y - h, x0 + bar, y], fill=color)
            y -= h
        m = ym[5:]
        d.text((x0 + bar / 2 - d.textlength(m, font=f_month) / 2, bottom + 8), m, font=f_month, fill=MUTED)
        year = ym[:4]
        if year != prev_year:
            if prev_year is not None:
                sx = x0 - gap / 2
                d.line([(sx, top), (sx, bottom + 60)], fill=GRID, width=2)
            d.text((x0, bottom + 34), year, font=f_year, fill=INK)
            prev_year = year
    img.save(path)


def make_yearly(rows, path: Path):
    gross, net, months = yearly_series(rows)
    years = list(gross)
    used = [c for c in list(CATEGORIES) + [OTHER[0]] if any(gross[y].get(c) for y in years)]
    bar, gap = 110, 70
    left, top, bottom_pad = 130, 150, 110
    width = max(1000, left + len(years) * (bar + gap) + 60)
    height = 700
    bottom = height - bottom_pad
    ymax, step = nice_max(int(max(sum(g.values()) for g in gross.values()) * 1.08))

    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)
    d.text((left, 28), "每年應發金額（依大類）與實發合計", font=font(30, True), fill=INK)
    d.text((left, 70), "長條為應發（扣款前）；上方數字為實發合計。月數不足 12 個月的年度在年份下方註明。", font=font(17), fill=MUTED)
    draw_legend(d, left, 104, [(c, color_of(c)) for c in used])
    draw_axes(d, left, top, width - 40, bottom, ymax, step)

    f_val, f_year, f_note = font(17, True), font(20, True), font(15)
    for i, y in enumerate(years):
        x0 = left + gap / 2 + i * (bar + gap)
        cur = bottom
        for c in used:
            v = gross[y].get(c, 0)
            if v <= 0:
                continue
            h = (bottom - top) * v / ymax
            d.rectangle([x0, cur - h, x0 + bar, cur], fill=color_of(c))
            cur -= h
        label = f"實發 {money(net[y])}"
        d.text((x0 + bar / 2 - d.textlength(label, font=f_val) / 2, cur - 26), label, font=f_val, fill=INK)
        d.text((x0 + bar / 2 - d.textlength(y, font=f_year) / 2, bottom + 10), y, font=f_year, fill=INK)
        if months[y] < 12:
            note = f"（{months[y]} 個月）"
            d.text((x0 + bar / 2 - d.textlength(note, font=f_note) / 2, bottom + 40), note, font=f_note, fill=MUTED)
    img.save(path)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if not CSV_PATH.exists():
        print(f"找不到 {CSV_PATH}，請先執行 export_payslip.py")
        return
    rows = load_rows(CSV_PATH)
    monthly, yearly = OUTPUT_DIR / "payslip_monthly.png", OUTPUT_DIR / "payslip_yearly.png"
    make_monthly(rows, monthly)
    make_yearly(rows, yearly)
    print(f"已輸出：\n  {monthly}\n  {yearly}")


if __name__ == "__main__":
    main()
