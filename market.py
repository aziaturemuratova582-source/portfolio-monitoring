"""Рыночные данные по облигациям (market/universe.xlsx или выгрузка KASE/Bloomberg)
и правила страницы «Рекомендации». Без Streamlit — можно вызывать из тестов и скриптов.

Дюрация считается той же функцией macaulay_duration из portfolio_core.py,
класс бумаги (если его нет в файле) — той же функцией classify.
"""
from __future__ import annotations

import re
import shutil
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import yaml

from portfolio_core import BASE, BOND_CATS, Snapshot, classify, macaulay_duration

MARKET_DIR = BASE / "market"
MAPPING_FILE = MARKET_DIR / "column_map.yaml"

# Поля нормализованной таблицы: ключ -> (название в universe.xlsx, обязательное)
FIELDS = {
    "code": ("Код", True),
    "issuer": ("Эмитент", False),
    "currency": ("Валюта", True),
    "rating": ("Рейтинг", False),
    "maturity": ("Погашение", True),
    "coupon": ("Купон", True),
    "ytm": ("YTM, %", True),
    "price": ("Цена, %", False),
    "klass": ("Класс", False),
    "isin": ("ISIN", False),
}
# Подсказки для автосопоставления колонок (KASE / Bloomberg / свои файлы), в нижнем регистре
SYNONYMS = {
    "isin": ["isin"],
    "ytm": ["ytm", "yld", "yield", "доходн"],
    "coupon": ["купон", "cpn", "coupon"],
    "price": ["цена", "price", "px_", "px "],
    "maturity": ["погаш", "maturity", "mty", "maturity date"],
    "currency": ["валют", "crncy", "currency", "ccy"],
    "rating": ["рейтинг", "rtg", "rating"],
    "issuer": ["эмитент", "issuer", "name", "наименование"],
    "klass": ["класс", "class"],
    "code": ["код", "ticker", "тикер", "symbol", "торговый код", "security"],
}
SCENARIOS = ["снижение", "без изменений", "рост"]


# ---------------------------------------------------------------- рейтинги
_SP = ["AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+", "BB", "BB-",
       "B+", "B", "B-", "CCC+", "CCC", "CCC-", "CC", "C", "D"]
_MOODYS = ["Aaa", "Aa1", "Aa2", "Aa3", "A1", "A2", "A3", "Baa1", "Baa2", "Baa3", "Ba1", "Ba2", "Ba3",
           "B1", "B2", "B3", "Caa1", "Caa2", "Caa3", "Ca", "C"]


def rating_notch(text) -> int | None:
    """Ступень рейтинга: 0 = AAA, 11 = BB, … None = нет рейтинга / не распознан.
    Понимает «BBB-», «Standard & Poor's - BB+», «Fitch Ratings - BBB», Moody's «Baa2», «(P)Ba1»."""
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return None
    t = str(text).strip()
    if " - " in t:
        t = t.split(" - ")[-1].strip()
    t = re.sub(r"^\(P\)", "", t)
    t = re.sub(r"[^A-Za-z0-9+\-]", "", t)
    if t.endswith("u") and t[:-1].upper() in _SP:      # Bloomberg: «BBB-u» (unsolicited)
        t = t[:-1]
    if t in _MOODYS:
        return _MOODYS.index(t)
    u = t.upper()
    return _SP.index(u) if u in _SP else None


# ---------------------------------------------------------------- чтение
def read_ratings(path) -> dict[str, str]:
    """Выгрузка портфеля: код инструмента -> текст из колонки «Кредитный рейтинг»."""
    port = pd.read_excel(path, sheet_name="портфель", header=None)
    hdr = next(r for r in range(30) if str(port.iat[r, 0]).strip() == "Код финансового инструмента")
    header = [str(v).strip().lower() for v in port.iloc[hdr]]
    rc = next(i for i, h in enumerate(header) if "кредитный рейтинг" in h)
    out = {}
    for r in range(hdr + 1, len(port)):
        code, rt = port.iat[r, 0], port.iat[r, rc]
        if pd.notna(code):
            out.setdefault(str(code).strip(), "" if pd.isna(rt) else str(rt).strip())
    return out


def _parse_date(v) -> date | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, (datetime, pd.Timestamp)):
        return v.date()
    if isinstance(v, date):
        return v
    d = pd.to_datetime(str(v).strip(), dayfirst=True, errors="coerce")
    return None if pd.isna(d) else d.date()


def read_info(path: Path) -> dict:
    """Лист info: пары «ключ — значение» в двух первых колонках."""
    try:
        raw = pd.read_excel(path, sheet_name="info", header=None)
    except (ValueError, KeyError):
        return {}
    info = {}
    for _, r in raw.iterrows():
        if pd.notna(r.iloc[0]):
            info[str(r.iloc[0]).strip()] = "" if len(r) < 2 or pd.isna(r.iloc[1]) else r.iloc[1]
    return info


def guess_mapping(columns: list[str], saved: dict | None = None) -> dict:
    """Поле -> колонка файла. Сначала сохраненное сопоставление, затем точное имя, затем подсказки."""
    cols = [str(c) for c in columns]
    taken, out = set(), {}
    saved = saved or {}
    for f in SYNONYMS:                      # порядок важен: ISIN раньше «код»
        canon = FIELDS[f][0]
        cand = None
        if saved.get(f) in cols:
            cand = saved[f]
        elif canon in cols:
            cand = canon
        else:
            for c in cols:
                if c not in taken and any(s in c.lower() for s in SYNONYMS[f]):
                    cand = c
                    break
        if cand and cand not in taken:
            out[f] = cand
            taken.add(cand)
    return out


def load_saved_mapping() -> dict:
    if MAPPING_FILE.exists():
        return yaml.safe_load(MAPPING_FILE.read_text(encoding="utf-8")) or {}
    return {}


def normalize(raw: pd.DataFrame, mapping: dict, cfg: dict,
              coupon_in_pct: bool | None = None, ytm_in_pct: bool | None = None) -> pd.DataFrame:
    """Сырая таблица + сопоставление колонок -> таблица с колонками FIELDS.
    Купон -> доля (0.13), YTM и цена -> в %. Пустой класс выводится функцией classify."""
    missing = [FIELDS[f][0] for f, (_, req) in FIELDS.items() if req and not mapping.get(f)]
    if missing:
        raise ValueError("Не сопоставлены обязательные колонки: " + ", ".join(missing))
    g = lambda f: raw[mapping[f]] if mapping.get(f) else pd.Series([None] * len(raw), index=raw.index)  # noqa: E731
    num = lambda s: pd.to_numeric(s.astype(str).str.replace(",", ".").str.replace("%", "")  # noqa: E731
                                  .str.replace(" ", "").str.strip(), errors="coerce")
    df = pd.DataFrame({
        "code": g("code").astype(str).str.strip(),
        "issuer": g("issuer").fillna("").astype(str).str.strip(),
        "currency": g("currency").fillna("").astype(str).str.strip().str.upper(),
        "rating": g("rating").fillna("").astype(str).str.strip(),
        "maturity": g("maturity").map(_parse_date),
        "coupon": num(g("coupon")),
        "ytm": num(g("ytm")),
        "price": num(g("price")),
        "klass": g("klass").fillna("").astype(str).str.strip(),
        "isin": g("isin").fillna("").astype(str).str.strip(),
    })
    df = df[(df["code"] != "") & (df["code"].str.lower() != "nan")]
    if coupon_in_pct is None:
        coupon_in_pct = df["coupon"].median() > 1
    if coupon_in_pct:
        df["coupon"] = df["coupon"] / 100
    if ytm_in_pct is None:
        ytm_in_pct = df["ytm"].median() > 1
    if not ytm_in_pct:
        df["ytm"] = df["ytm"] * 100
    for i, r in df[df["klass"] == ""].iterrows():
        rec = {"code": r["code"], "issuer": r["issuer"], "currency": r["currency"], "isin": r["isin"]}
        df.at[i, "klass"] = classify(rec, "облигации", cfg)
    return df.reset_index(drop=True)


def load_universe(path: Path, cfg: dict) -> tuple[pd.DataFrame, dict]:
    """market/universe.xlsx (лист universe + info) -> (нормализованная таблица, info)."""
    raw = pd.read_excel(path, sheet_name="universe")
    df = normalize(raw, guess_mapping(list(raw.columns)), cfg)
    return df, read_info(path)


def save_as_main(df: pd.DataFrame, info: dict, mapping: dict, path: Path) -> Path | None:
    """Записывает нормализованные данные как основной файл. Старый файл -> market/archive/."""
    backup = None
    if path.exists():
        arch = path.parent / "archive"
        arch.mkdir(exist_ok=True)
        backup = arch / f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}"
        shutil.copy2(path, backup)
    out = df.copy()                          # купон — доля, как в universe.xlsx
    out = out.rename(columns={f: FIELDS[f][0] for f in FIELDS})
    out["Погашение"] = pd.to_datetime(out["Погашение"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        out.to_excel(xw, sheet_name="universe", index=False)
        pd.DataFrame(list(info.items())).to_excel(xw, sheet_name="info", index=False, header=False)
    MAPPING_FILE.write_text(yaml.safe_dump(mapping, allow_unicode=True), encoding="utf-8")
    return backup


# ---------------------------------------------------------------- правила
def class_benchmarks(summary: pd.DataFrame) -> dict[str, float]:
    """Средневзвешенная YTM (в %) по каждому классу облигаций в портфеле — из сводной."""
    out = {}
    for cat in BOND_CATS:
        hit = summary.loc[summary["Код финансового инструмента"] == cat, "Доходность до погашения"]
        if not hit.empty and pd.notna(hit.iloc[0]):
            out[cat] = float(hit.iloc[0]) * 100
    return out


def portfolio_bond_duration(summary: pd.DataFrame) -> float | None:
    hit = summary.loc[summary["Код финансового инструмента"] == "Портфель облигаций", "Дюрация"]
    return None if hit.empty or pd.isna(hit.iloc[0]) else float(hit.iloc[0])


def evaluate(universe: pd.DataFrame, snap: Snapshot, summary: pd.DataFrame, cfg: dict,
             settle: date, base_rate: float) -> pd.DataFrame:
    """Каждой бумаге universe: бенчмарк класса, спред, дюрация, статус и причина."""
    rc = cfg.get("recommendations", {})
    min_spread = float(rc.get("min_spread_pp", 1.0))
    min_notch = rating_notch(rc.get("min_rating", "BB"))
    bench = class_benchmarks(summary)
    held = set(snap.instruments["code"].astype(str).str.strip().str.upper())
    freq = cfg["coupon_frequency"]

    df = universe.copy()
    df["bench"] = df["klass"].map(bench)
    df["spread"] = df["ytm"] - df["bench"]
    df["vs_base"] = (df["ytm"] - base_rate).where(df["currency"] == "KZT")
    df["notch"] = df["rating"].map(rating_notch)
    df["in_portfolio"] = df["code"].str.upper().isin(held)
    df["duration"] = [
        macaulay_duration(settle, m, c, y, freq["govt_kzt" if k == "ГЦБ в тенге" else "default"])
        if m is not None and pd.notna(c) and pd.notna(y) else None
        for m, c, y, k in zip(df["maturity"], df["coupon"], df["ytm"], df["klass"])]

    def reason(r):
        if r["in_portfolio"]:
            return "уже в портфеле"
        if pd.isna(r["ytm"]):
            return "нет YTM"
        if pd.isna(r["bench"]):
            return f"класса «{r['klass']}» нет в портфеле — не с чем сравнить"
        if r["notch"] is None or pd.isna(r["notch"]) or r["notch"] > min_notch:
            return f"рейтинг ниже {rc.get('min_rating', 'BB')}" if r["notch"] is not None and pd.notna(r["notch"]) \
                else "нет рейтинга"
        if r["spread"] < min_spread - 1e-9:
            return f"спред к классу {r['spread']:+.2f} п.п. < {min_spread:g} п.п."
        return ""

    df["reason"] = df.apply(reason, axis=1)
    df["candidate"] = df["reason"] == ""
    return df


def prioritize(cands: pd.DataFrame, scenario: str, avg_duration: float | None) -> pd.DataFrame:
    """Сортировка кандидатов под сценарий ставки. Добавляет колонку priority (bool)."""
    d = cands.copy()
    if scenario not in SCENARIOS:
        raise ValueError(f"Неизвестный сценарий: {scenario}")
    if scenario == "без изменений" or avg_duration is None:
        d["priority"] = False
        return d.sort_values(["ytm", "spread"], ascending=False)
    if scenario == "снижение":
        d["priority"] = d["duration"] > avg_duration
    else:  # рост
        d["priority"] = d["duration"] < avg_duration
    return d.sort_values(["priority", "spread"], ascending=[False, False])


def reverse_repo_stats(snap: Snapshot, dirty_kzt: float) -> dict | None:
    """Обратное РЕПО в портфеле: стоимость, доля, средневзвешенная ставка и срок."""
    r = snap.instruments[snap.instruments["category"] == "Обратное РЕПО"]
    if r.empty:
        return None
    w = r["kzt"]
    days = [(m - snap.report_date).days if m else None for m in r["maturity"]]
    days = pd.Series(days, index=r.index, dtype="float")
    return {"kzt": float(w.sum()),
            "share": float(w.sum() / dirty_kzt) if dirty_kzt else None,
            "rate": float((r["ytm"] * w).sum() / w.sum()) if w.sum() else None,
            "days": float((days * w).sum() / w[days.notna()].sum()) if days.notna().any() else None}
