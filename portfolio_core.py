"""Разбор ежедневной выгрузки портфеля и расчет сводной таблицы
«Структура портфеля по типу активов»."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import yaml

BASE = Path(__file__).resolve().parent

# Порядок строк сводной таблицы. kind: item / sub (голубая) / total (серая)
LAYOUT = [
    ("Акции KZT", "item"),
    ("Акции USD", "item"),
    ("ETF на широкий рынок акций", "item"),
    ("ETF на облигации", "item"),
    ("Портфель акций", "sub"),
    ("Еврооблигации", "item"),
    ("Локальные облигации USD", "item"),
    ("Рос эмитенты", "item_italic"),
    ("Портфель облигаций в долларах США*", "sub"),
    ("ГЦБ в тенге", "item"),
    ("Локальные облигации", "item"),
    ("Облигации иностранных эмитентов", "item"),
    ("Портфель облигаций в тенге", "sub"),
    ("Портфель облигаций", "sub"),
    ("Структурные ноты", "sub"),
    ("Обратное РЕПО", "item"),
    ("Депозиты", "item"),
    ("Прочие активы (доля)", "item"),
    ("Дебиторская Задолженность", "item"),
    ("Деньги", "item"),
    ("ИТОГО ГРЯЗНЫЕ АКТИВЫ", "total"),
    ("Обязательства (Прямое РЕПО) KZT", "item_italic"),
    ("Обязательства (Прямое РЕПО) USD", "item_italic"),
    ("Прочие Обязательства", "item_italic"),
    ("ИТОГО ЧИСТЫЕ АКТИВЫ", "total"),
]

EQUITY = ["Акции KZT", "Акции USD", "ETF на широкий рынок акций", "ETF на облигации"]
BONDS_USD = ["Еврооблигации", "Локальные облигации USD"]
BONDS_KZT = ["ГЦБ в тенге", "Локальные облигации", "Облигации иностранных эмитентов"]
BOND_CATS = BONDS_USD + ["Рос эмитенты"] + BONDS_KZT
ALLOWED = set(EQUITY + BOND_CATS + ["Структурные ноты"])

SECTIONS = {"акции", "акции нерезидентов", "гцб", "гцб нерезидентов", "облигации",
            "еврооблигации", "портфель акций", "портфель облигаций", "репо", "депозит",
            "доля", "прочие активы", "прямое репо", "прочие обязательства"}

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]


def load_config(path: Path | None = None) -> dict:
    with open(path or BASE / "config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("manual_overrides", {})
    return cfg


def _txt(v) -> str:
    return "" if pd.isna(v) else str(v).strip()


def _num(v) -> float:
    try:
        x = float(v)
        return 0.0 if pd.isna(x) else x
    except (TypeError, ValueError):
        return 0.0


def _date(v):
    if pd.isna(v) or v == "":
        return None
    if isinstance(v, (datetime, pd.Timestamp)):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.strptime(str(v).strip()[:10], "%d.%m.%Y").date()
    except ValueError:
        return None


def _base_ticker(code: str) -> str:
    return re.split(r"[ _.]", code.upper())[0]


# ---------------------------------------------------------------- дюрация
def macaulay_duration(settle: date, maturity: date | None, coupon: float,
                      ytm_pct: float, freq: int) -> float | None:
    """Дюрация Маколея в годах. coupon — доля (0.15), ytm_pct — в % (14.5)."""
    if maturity is None or maturity <= settle:
        return 0.0 if maturity is not None else None
    t_mat = (maturity - settle).days / 365.0
    if not coupon or coupon <= 0 or ytm_pct is None or ytm_pct <= -100:
        return t_mat
    y = ytm_pct / 100.0
    step = 12 // freq
    dates, d = [], maturity
    while d > settle:
        dates.append(d)
        m = d.month - step
        yr = d.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        day = min(d.day, 28) if m == 2 else min(d.day, 30 if m in (4, 6, 9, 11) else 31)
        d = date(yr, m, day)
    pv_sum = tpv_sum = 0.0
    for cd in dates:
        t = (cd - settle).days / 365.0
        cf = coupon / freq * 100 + (100 if cd == maturity else 0)
        pv = cf / (1 + y / freq) ** (freq * t)
        pv_sum += pv
        tpv_sum += t * pv
    return tpv_sum / pv_sum if pv_sum else t_mat


# ---------------------------------------------------------------- парсинг
@dataclass
class Snapshot:
    report_date: date
    usd_rate: float
    source: str
    instruments: pd.DataFrame          # детализация по бумагам
    lines: dict = field(default_factory=dict)   # прочие суммы (тенге)
    file_totals: dict = field(default_factory=dict)


def _find_col(header: list[str], *needles: str) -> int:
    for i, h in enumerate(header):
        if all(n.lower() in h.lower() for n in needles):
            return i
    raise KeyError(f"Не найдена колонка: {needles}")


def _report_date(xl: pd.ExcelFile, port: pd.DataFrame, filename: str):
    if "расширенный портфель" in xl.sheet_names:
        ext = xl.parse("расширенный портфель", header=None, nrows=40)
        for r in range(len(ext)):
            for c in range(ext.shape[1]):
                if "Отчет о текущей стоимости активов на" in _txt(ext.iat[r, c]):
                    for cand in (ext.iat[r, c + 1] if c + 1 < ext.shape[1] else None,
                                 ext.iat[r + 1, c] if r + 1 < len(ext) else None):
                        d = _date(cand)
                        if d:
                            return d
    m = re.search(r"(\d{2})[._](\d{2})[._](\d{4})", filename)
    if m:
        return date(int(m[3]), int(m[2]), int(m[1]))
    for r in range(15):
        if _txt(port.iat[r, 1]).lower() == "дата отчета":
            d = _date(port.iat[r, 2])
            if d:
                return d
    raise ValueError("Не удалось определить дату отчета")


def classify(row: dict, section: str, cfg: dict) -> str:
    code, issuer, cur, isin = row["code"], row["issuer"].upper(), row["currency"], row["isin"].upper()
    ov = cfg["manual_overrides"].get(code)
    if ov:
        if ov not in ALLOWED:
            raise ValueError(f"manual_overrides: неизвестная строка «{ov}» для {code}")
        return ov
    base = _base_ticker(code)
    if section in ("акции", "акции нерезидентов"):
        if base in [t.upper() for t in cfg.get("etf_bonds", [])]:
            return "ETF на облигации"
        if base in [t.upper() for t in cfg.get("etf_broad_market", [])]:
            return "ETF на широкий рынок акций"
        return "Акции KZT" if cur == "KZT" else "Акции USD"
    # облигации
    if any(k.upper() in issuer for k in cfg.get("structured_notes_issuer_keywords", [])):
        return "Структурные ноты"
    text = f"{code.upper()} {issuer}"
    if isin.startswith("RU") or any(k.upper() in text for k in cfg.get("russian_keywords", [])):
        return "Рос эмитенты"
    if cur != "KZT":
        return "Локальные облигации USD" if isin.startswith("KZ") else "Еврооблигации"
    if section in ("гцб", "гцб нерезидентов") or "REPUBLIC OF KAZAKHSTAN" in issuer:
        return "ГЦБ в тенге"
    if any(k.upper() in issuer for k in cfg.get("foreign_issuer_keywords", [])):
        return "Облигации иностранных эмитентов"
    return "Локальные облигации"


def parse_file(path: str | Path, cfg: dict | None = None) -> Snapshot:
    cfg = cfg or load_config()
    path = Path(path)
    xl = pd.ExcelFile(path)
    port = xl.parse("портфель", header=None)

    usd = None
    for r in range(10):
        for c in range(port.shape[1] - 1):
            if _txt(port.iat[r, c]).lower() == "курс на сегодня usd":
                usd = _num(port.iat[r, c + 1])
    if not usd:
        raise ValueError("Не найден курс USD на листе «портфель»")
    rdate = _report_date(xl, port, path.name)

    hdr_row = next(r for r in range(30) if _txt(port.iat[r, 0]) == "Код финансового инструмента")
    header = [_txt(v) for v in port.iloc[hdr_row]]
    C = {
        "isin": _find_col(header, "ISIN"),
        "issuer": _find_col(header, "Эмитент"),
        "currency": _find_col(header, "Валюта выпуска"),
        "maturity": _find_col(header, "Дата погашения"),
        "coupon": _find_col(header, "Купонная ставка"),
        "kzt": _find_col(header, "Текущая стоимость в ТЕНГЕ"),
        "ytm": header.index("YTM"),
    }
    VAL = C["kzt"]

    rows, lines, totals = [], {"Депозиты": 0.0, "Прочие активы (доля)": 0.0,
                               "Прочие Обязательства": 0.0, "Деньги": 0.0,
                               "Дебиторская Задолженность": 0.0}, {}
    section = None
    for r in range(hdr_row + 1, len(port)):
        c0, c1 = _txt(port.iat[r, 0]), _txt(port.iat[r, 1])
        label = (c0 or c1).upper()
        val = _num(port.iat[r, VAL])
        # итоговые строки внизу
        if label.startswith("ОСТАТОК ДЕНЕЖН"):
            lines["Деньги"] += val
            continue
        for key, name in (("ИТОГО ДЕБИТОР", "Дебиторская Задолженность"),
                          ("ИТОГО ГРЯЗН", "dirty"), ("ИТОГО ОБЯЗАТ", "liab"), ("ИТОГО ЧИСТ", "net")):
            if label.startswith(key):
                if name == "Дебиторская Задолженность":
                    lines[name] = val
                else:
                    totals[name] = val
                section = "end"
        if section == "end" and not label.startswith("ОСТАТОК"):
            continue
        # заголовки разделов
        if c0 and not _txt(port.iat[r, C["isin"]]) and c0.lower() in SECTIONS:
            section = c0.lower()
            if section == "депозит":
                lines["Депозиты"] = val
            elif section == "доля":
                lines["Прочие активы (доля)"] = val
            elif section == "прочие обязательства":
                lines["Прочие Обязательства"] = val
            continue
        if section is None or not c0 or section in ("депозит", "доля", "прочие обязательства",
                                                    "прочие активы", "портфель акций", "портфель облигаций"):
            continue
        rec = {
            "code": c0,
            "isin": _txt(port.iat[r, C["isin"]]),
            "issuer": _txt(port.iat[r, C["issuer"]]),
            "currency": _txt(port.iat[r, C["currency"]]).upper(),
            "maturity": _date(port.iat[r, C["maturity"]]),
            "coupon": _num(port.iat[r, C["coupon"]]),
            "ytm": port.iat[r, C["ytm"]],
            "kzt": val,
            "section": section,
        }
        if section == "репо":
            rec["category"] = "Обратное РЕПО"
            rec["ytm"] = rec["coupon"] * 100
        elif section == "прямое репо":
            rec["category"] = ("Обязательства (Прямое РЕПО) KZT" if rec["currency"] == "KZT"
                               else "Обязательства (Прямое РЕПО) USD")
            rec["ytm"] = rec["coupon"] * 100
        else:
            rec["category"] = classify(rec, section, cfg)
        ytm = pd.to_numeric(rec["ytm"], errors="coerce")
        rec["ytm"] = None if pd.isna(ytm) else float(ytm)
        if rec["category"] in BOND_CATS:
            freq = cfg["coupon_frequency"]["govt_kzt" if rec["category"] == "ГЦБ в тенге" else "default"]
            rec["duration"] = macaulay_duration(rdate, rec["maturity"], rec["coupon"], rec["ytm"], freq)
        else:
            rec["duration"] = None
        rows.append(rec)

    df = pd.DataFrame(rows)
    return Snapshot(rdate, usd, path.name, df, lines, totals)


# ---------------------------------------------------------------- сводная
def _wavg(df: pd.DataFrame, col: str):
    d = df.dropna(subset=[col])
    d = d[d["kzt"] != 0]
    return None if d.empty or d["kzt"].sum() == 0 else float((d[col] * d["kzt"]).sum() / d["kzt"].sum())


def build_summary(s: Snapshot) -> pd.DataFrame:
    df = s.instruments
    agg = {}

    def put(name, part):
        agg[name] = {"kzt": float(part["kzt"].sum()) if len(part) else 0.0,
                     "ytm": _wavg(part, "ytm") if len(part) else None,
                     "dur": _wavg(part, "duration") if len(part) else None}

    for cat in EQUITY + BOND_CATS + ["Структурные ноты", "Обратное РЕПО",
                                     "Обязательства (Прямое РЕПО) KZT", "Обязательства (Прямое РЕПО) USD"]:
        put(cat, df[df["category"] == cat])
    for cat in EQUITY:
        agg[cat]["ytm"] = agg[cat]["dur"] = None
    agg["Структурные ноты"]["ytm"] = agg["Структурные ноты"]["dur"] = None
    put("Портфель акций", df[df["category"].isin(EQUITY)])
    agg["Портфель акций"]["ytm"] = None
    put("Портфель облигаций в долларах США*", df[df["category"].isin(BONDS_USD)])
    put("Портфель облигаций в тенге", df[df["category"].isin(BONDS_KZT)])
    put("Портфель облигаций", df[df["category"].isin(BOND_CATS)])
    for k, v in s.lines.items():
        agg[k] = {"kzt": v, "ytm": None, "dur": None}

    asset_rows = ["Портфель акций", "Портфель облигаций", "Структурные ноты", "Обратное РЕПО",
                  "Депозиты", "Прочие активы (доля)", "Дебиторская Задолженность", "Деньги"]
    dirty = sum(agg[k]["kzt"] for k in asset_rows)
    liab = sum(agg[k]["kzt"] for k in ["Обязательства (Прямое РЕПО) KZT",
                                        "Обязательства (Прямое РЕПО) USD", "Прочие Обязательства"])
    agg["ИТОГО ГРЯЗНЫЕ АКТИВЫ"] = {"kzt": dirty, "ytm": None, "dur": None}
    agg["ИТОГО ЧИСТЫЕ АКТИВЫ"] = {"kzt": dirty - liab, "ytm": None, "dur": None}

    group_base = {c: "Портфель акций" for c in EQUITY}
    group_base.update({c: "Портфель облигаций в долларах США*" for c in BONDS_USD})
    group_base.update({c: "Портфель облигаций в тенге" for c in BONDS_KZT})
    group_base.update({"Рос эмитенты": "Портфель облигаций",
                       "Портфель облигаций в долларах США*": "Портфель облигаций",
                       "Портфель облигаций в тенге": "Портфель облигаций",
                       "Портфель облигаций": "Портфель облигаций",
                       "Структурные ноты": "Структурные ноты"})

    out = []
    for name, kind in LAYOUT:
        a = agg[name]
        if name == "Депозиты" and a["kzt"] == 0:
            continue
        base = group_base.get(name)
        bkzt = agg[base]["kzt"] if base else 0
        out.append({
            "Код финансового инструмента": name,
            "kind": kind,
            "Доходность до погашения": a["ytm"] / 100 if a["ytm"] is not None else None,
            "Дюрация": a["dur"],
            "Рыночная стоимость, тыс $": a["kzt"] / s.usd_rate / 1000,
            "Текущая стоимость, тыс тенге": a["kzt"] / 1000,
            "Доля в отделе %": (a["kzt"] / bkzt) if base and bkzt else None,
            "Доля в портфеле %": a["kzt"] / dirty if dirty else None,
        })
    return pd.DataFrame(out)


def checks(s: Snapshot, summary: pd.DataFrame) -> list[tuple[str, float, float, bool]]:
    """Сверка расчетных итогов с итогами в самой выгрузке."""
    get = lambda n: float(summary.loc[summary["Код финансового инструмента"] == n,
                                      "Текущая стоимость, тыс тенге"].iloc[0]) * 1000
    res = []
    for label, key, name in (("Итого грязные активы", "dirty", "ИТОГО ГРЯЗНЫЕ АКТИВЫ"),
                             ("Итого чистые активы", "net", "ИТОГО ЧИСТЫЕ АКТИВЫ")):
        if key in s.file_totals:
            a, b = get(name), s.file_totals[key]
            res.append((label, a, b, abs(a - b) < 1000))
    return res


def date_ru(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year} г."
