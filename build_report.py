"""Собирает сводный Excel по всем выгрузкам в папке input/.

Запуск:  python build_report.py
Добавили новый файл за новую дату в input/ -> запустите еще раз, отчет пересоберется
(новый лист с датой + новая колонка на листе «Динамика»).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from portfolio_core import build_summary, checks, date_ru, load_config, parse_file

BASE = Path(__file__).resolve().parent
INPUT = BASE / "input"
OUTPUT = BASE / "output" / "Сводная_портфеля.xlsx"

NAVY, SUB, TOTAL, GRID = "#1F3E7A", "#DDEBF7", "#D9D9D9", "#BFBFBF"
COLS = ["Код финансового инструмента", "Доходность до погашения", "Дюрация",
        "Рыночная стоимость, тыс $", "Текущая стоимость, тыс тенге",
        "Доля в отделе %", "Доля в портфеле %"]


def load_all(folder: Path = INPUT):
    cfg = load_config()
    snaps = {}
    for f in sorted(folder.glob("*.xls*")):
        if f.name.startswith("~$"):
            continue
        try:
            s = parse_file(f, cfg)
        except Exception as e:  # один битый файл не должен ломать весь отчет
            print(f"[пропущен] {f.name}: {e}")
            continue
        snaps[s.report_date] = s   # если за дату два файла, берется последний по имени
    return [snaps[d] for d in sorted(snaps)]


def _formats(wb):
    base = {"font_name": "Calibri", "font_size": 11, "valign": "vcenter",
            "bottom": 1, "bottom_color": GRID}
    num = {"num": '#,##0;-#,##0;"–"', "pct2": '0.00%;-0.00%;""', "pct1": '0.0%;-0.0%;""',
           "dur": '0.00;-0.00;""', "txt": "@"}
    styles = {"item": {}, "item_italic": {"italic": True},
              "sub": {"bold": True, "bg_color": SUB},
              "total": {"bold": True, "italic": True, "bg_color": TOTAL, "top": 1}}
    F = {}
    for kind, st in styles.items():
        for k, n in num.items():
            F[(kind, k)] = wb.add_format({**base, **st, "num_format": n,
                                          "align": "left" if k == "txt" else "center",
                                          "text_wrap": k == "txt"})
    F["head"] = wb.add_format({"bold": True, "font_color": "white", "bg_color": NAVY,
                               "align": "center", "valign": "vcenter", "text_wrap": True,
                               "font_name": "Calibri", "font_size": 11, "border": 1,
                               "border_color": NAVY})
    F["head_left"] = wb.add_format({"bold": True, "font_color": "white", "bg_color": NAVY,
                                    "align": "left", "valign": "vcenter", "text_wrap": True,
                                    "font_name": "Calibri", "font_size": 11})
    F["title"] = wb.add_format({"font_name": "Calibri", "font_size": 16})
    F["date"] = wb.add_format({"font_name": "Calibri", "font_size": 10, "align": "right"})
    F["note"] = wb.add_format({"font_name": "Calibri", "font_size": 9, "bold": True, "italic": True})
    F["ok"] = wb.add_format({"font_color": "#2E7D32", "bold": True})
    F["bad"] = wb.add_format({"font_color": "#C62828", "bold": True})
    F["plain_num"] = wb.add_format({"num_format": "#,##0"})
    F["plain_pct"] = wb.add_format({"num_format": "0.00%"})
    F["plain_dur"] = wb.add_format({"num_format": "0.00"})
    F["bold"] = wb.add_format({"bold": True})
    return F


def write_summary_sheet(wb, F, s, summary, name):
    ws = wb.add_worksheet(name)
    ws.hide_gridlines(2)
    ws.set_column(0, 0, 34)
    ws.set_column(1, 2, 12)
    ws.set_column(3, 4, 17)
    ws.set_column(5, 6, 12)
    ws.write(0, 0, "Структура портфеля по типу активов", F["title"])
    ws.merge_range(0, 4, 0, 6, f"по состоянию на {date_ru(s.report_date)}", F["date"])
    ws.set_row(1, 46)
    for c, h in enumerate(COLS):
        ws.write(1, c, h, F["head_left"] if c == 0 else F["head"])
    kinds = ["txt", "pct2", "dur", "num", "num", "pct1", "pct2"]
    for i, row in summary.reset_index(drop=True).iterrows():
        r = i + 2
        tall = len(row[COLS[0]]) > 30
        ws.set_row(r, 30 if tall else 18)
        for c, (col, k) in enumerate(zip(COLS, kinds)):
            v = row[col]
            fmt = F[(row["kind"], k)]
            if v is None or (isinstance(v, float) and pd.isna(v)):
                ws.write_blank(r, c, None, fmt)
            else:
                ws.write(r, c, v, fmt)
    last = len(summary) + 2
    ws.write(last, 0, "*без эмитентов РФ", F["note"])
    ws.write(last + 1, 0, f"Источник: {s.source}; курс USD {s.usd_rate:,.2f}".replace(",", " "),
             wb.add_format({"font_size": 8, "font_color": "#7F7F7F"}))
    ws.freeze_panes(2, 1)
    ws.set_landscape()
    ws.fit_to_pages(1, 1)
    return ws


def write_dynamics(wb, F, snaps, summaries):
    ws = wb.add_worksheet("Динамика")
    names = [n for n in summaries[-1]["Код финансового инструмента"]]
    dates = [s.report_date.strftime("%d.%m.%Y") for s in snaps]
    ws.set_column(0, 0, 36)
    ws.set_column(1, len(dates) + 2, 14)
    blocks = [("Текущая стоимость, тыс тенге", "Текущая стоимость, тыс тенге", F["plain_num"]),
              ("Доля в портфеле %", "Доля в портфеле %", F["plain_pct"]),
              ("Доходность до погашения", "Доходность до погашения", F["plain_pct"]),
              ("Дюрация", "Дюрация", F["plain_dur"])]
    r = 0
    for title, col, fmt in blocks:
        ws.write(r, 0, title, F["head_left"])
        for j, d in enumerate(dates):
            ws.write(r, j + 1, d, F["head"])
        if col == "Текущая стоимость, тыс тенге" and len(dates) > 1:
            ws.write(r, len(dates) + 1, "Изм. к пред. дате", F["head"])
        r += 1
        for n in names:
            vals = []
            for sm in summaries:
                hit = sm.loc[sm["Код финансового инструмента"] == n, col]
                vals.append(None if hit.empty or pd.isna(hit.iloc[0]) else float(hit.iloc[0]))
            if all(v is None for v in vals):
                continue
            kind = summaries[-1].loc[summaries[-1]["Код финансового инструмента"] == n, "kind"].iloc[0]
            ws.write(r, 0, n, F["bold"] if kind in ("sub", "total") else None)
            for j, v in enumerate(vals):
                if v is not None:
                    ws.write(r, j + 1, v, fmt)
            if col == "Текущая стоимость, тыс тенге" and len(vals) > 1 and None not in vals[-2:]:
                ws.write(r, len(dates) + 1, vals[-1] - vals[-2], F["plain_num"])
            r += 1
        r += 1
    ws.freeze_panes(0, 1)


def write_detail(wb, F, s):
    ws = wb.add_worksheet(f"Бумаги {s.report_date:%d.%m}")
    d = s.instruments.copy()
    d = d[["category", "code", "isin", "issuer", "currency", "maturity", "coupon", "ytm", "duration", "kzt"]]
    d.columns = ["Строка сводной", "Код", "ISIN", "Эмитент", "Валюта", "Погашение",
                 "Купон", "YTM, %", "Дюрация", "Стоимость, тенге"]
    for c, h in enumerate(d.columns):
        ws.write(0, c, h, F["head"])
    widths = [32, 22, 15, 40, 8, 12, 8, 9, 9, 18]
    for c, w in enumerate(widths):
        ws.set_column(c, c, w)
    datef = wb.add_format({"num_format": "dd.mm.yyyy"})
    for i, row in enumerate(d.itertuples(index=False), start=1):
        for c, v in enumerate(row):
            if v is None or (isinstance(v, float) and pd.isna(v)):
                continue
            if c == 5:
                ws.write_datetime(i, c, pd.Timestamp(v).to_pydatetime(), datef)
            elif c == 6:
                ws.write(i, c, v, F["plain_pct"])
            elif c in (7, 8):
                ws.write(i, c, v, F["plain_dur"])
            elif c == 9:
                ws.write(i, c, v, F["plain_num"])
            else:
                ws.write(i, c, v)
    ws.autofilter(0, 0, len(d), len(d.columns) - 1)
    ws.freeze_panes(1, 0)


def write_checks(wb, F, snaps, summaries):
    ws = wb.add_worksheet("Проверки")
    ws.set_column(0, 0, 14); ws.set_column(1, 1, 24); ws.set_column(2, 3, 22); ws.set_column(4, 4, 10)
    for c, h in enumerate(["Дата", "Показатель", "Расчет, тенге", "В выгрузке, тенге", "Статус"]):
        ws.write(0, c, h, F["head"])
    r = 1
    for s, sm in zip(snaps, summaries):
        for label, a, b, ok in checks(s, sm):
            ws.write(r, 0, s.report_date.strftime("%d.%m.%Y"))
            ws.write(r, 1, label)
            ws.write(r, 2, a, F["plain_num"])
            ws.write(r, 3, b, F["plain_num"])
            status = "OK" if ok else ("Итог в файле пустой — откройте и сохраните файл в Excel"
                                       if b == 0 else "Расхождение")
            ws.write(r, 4, status, F["ok"] if ok else F["bad"])
            r += 1


def build(snaps, out: Path = OUTPUT) -> Path:
    if not snaps:
        raise SystemExit("В папке input/ нет выгрузок портфеля (.xls/.xlsx)")
    out.parent.mkdir(parents=True, exist_ok=True)
    summaries = [build_summary(s) for s in snaps]
    with pd.ExcelWriter(out, engine="xlsxwriter") as xw:
        wb = xw.book
        F = _formats(wb)
        # самая свежая дата — первым листом
        for s, sm in reversed(list(zip(snaps, summaries))):
            write_summary_sheet(wb, F, s, sm, s.report_date.strftime("%d.%m.%Y"))
        write_dynamics(wb, F, snaps, summaries)
        write_detail(wb, F, snaps[-1])
        write_checks(wb, F, snaps, summaries)
    return out


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else INPUT
    snaps = load_all(folder)
    path = build(snaps)
    print(f"Готово: {path}  (дат в отчете: {len(snaps)}: "
          f"{', '.join(s.report_date.strftime('%d.%m.%Y') for s in snaps)})")
