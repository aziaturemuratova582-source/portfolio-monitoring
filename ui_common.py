"""Общее для всех страниц сайта: боковая панель (загрузка файлов, выбор даты),
кэш разобранных выгрузок, форматирование и графики.
Расчеты берутся из portfolio_core.py и build_report.py без изменений."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from build_report import INPUT, OUTPUT, build, load_all
from portfolio_core import BOND_CATS, EQUITY, Snapshot, build_summary

NAME = "Код финансового инструмента"
KZT = "Текущая стоимость, тыс тенге"
SHARE = "Доля в портфеле %"
SECURITY_CATS = EQUITY + BOND_CATS + ["Структурные ноты"]
BOND_TABLE_CATS = BOND_CATS + ["Структурные ноты"]

# Категориальная палитра: фиксированный порядок, отдельные шаги для светлой и темной темы
_LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
_DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]


def is_dark() -> bool:
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def colors() -> list[str]:
    return _DARK if is_dark() else _LIGHT


def text_color() -> str:
    return "#efefef" if is_dark() else "#191919"


# ---------------------------------------------------------------- данные
def _signature() -> tuple:
    """Отпечаток папки input/: меняется, когда файлы добавлены или изменены."""
    if not INPUT.exists():
        return ()
    return tuple((f.name, f.stat().st_mtime_ns, f.stat().st_size)
                 for f in sorted(INPUT.glob("*.xls*")) if not f.name.startswith("~$"))


@st.cache_data(show_spinner="Читаю выгрузки…")
def _load(sig: tuple) -> list[Snapshot]:
    return load_all()


@st.cache_data(show_spinner=False)
def _summaries(sig: tuple) -> list[pd.DataFrame]:
    return [build_summary(s) for s in _load(sig)]


@st.cache_data(show_spinner="Собираю Excel…")
def _excel(sig: tuple) -> bytes:
    return build(_load(sig)).read_bytes()


@st.cache_data(show_spinner=False)
def _ratings(path: str, mtime: int) -> dict[str, str]:
    """Код инструмента -> текст кредитного рейтинга из колонки «Кредитный рейтинг» (с кэшем)."""
    from market import read_ratings
    return read_ratings(path)


GRADES = ["AAA", "AA", "A", "BBB", "BB", "B", "CCC и ниже", "Нет рейтинга"]
_MOODYS = {"AAA": "AAA", "AA": "AA", "A": "A", "BAA": "BBB", "BA": "BB", "B": "B",
           "CAA": "CCC и ниже", "CA": "CCC и ниже", "C": "CCC и ниже"}
_SP_LOW = {"CCC", "CC", "C", "D", "SD", "RD"}


def rating_grade(text: str) -> str:
    """«Standard & Poor's - BBB-» -> «BBB»; шкала Moody's (Baa1, Ba3) приводится к S&P."""
    t = (text or "").strip()
    if not t or "нет" in t.lower():
        return "Нет рейтинга"
    r = t.split(" - ")[-1].strip()
    if "moody" in t.lower():
        return _MOODYS.get(re.sub(r"\d", "", r).upper(), "Нет рейтинга")
    base = r.rstrip("+-").upper()
    if base in GRADES[:6]:
        return base
    return "CCC и ниже" if base in _SP_LOW else "Нет рейтинга"


@dataclass
class Ctx:
    snaps: list[Snapshot]
    summaries: list[pd.DataFrame]
    idx: int

    @property
    def snap(self) -> Snapshot:
        return self.snaps[self.idx]

    @property
    def summary(self) -> pd.DataFrame:
        return self.summaries[self.idx]

    @property
    def prev_snap(self) -> Snapshot | None:
        return self.snaps[self.idx - 1] if self.idx > 0 else None

    @property
    def prev_summary(self) -> pd.DataFrame | None:
        return self.summaries[self.idx - 1] if self.idx > 0 else None

    def instruments(self) -> pd.DataFrame:
        """Бумаги выбранной даты + кредитный рейтинг из выгрузки."""
        df = self.snap.instruments.copy()
        path = INPUT / self.snap.source
        try:
            m = _ratings(str(path), path.stat().st_mtime_ns)
        except Exception:
            m = {}
        df["rating"] = df["code"].map(m).fillna("")
        df["grade"] = df["rating"].map(rating_grade)
        return df


def sidebar() -> bool:
    """Боковая панель, общая для всех страниц. Кладет Ctx в session_state.
    Возвращает False, если выгрузок нет."""
    with st.sidebar:
        st.header("Выгрузки портфеля")
        files = st.file_uploader("Добавьте файл(ы) за новую дату (.xls / .xlsx)",
                                 type=["xls", "xlsx"], accept_multiple_files=True)
        saved = st.session_state.setdefault("_saved_uploads", set())
        new = [f for f in files or [] if f.file_id not in saved]
        if new:
            INPUT.mkdir(exist_ok=True)
            for f in new:
                (INPUT / Path(f.name).name).write_bytes(f.getbuffer())
                saved.add(f.file_id)
            st.success(f"Сохранено файлов: {len(new)}")
        st.caption(f"Папка с выгрузками: {INPUT}")

    sig = _signature()
    snaps = _load(sig) if sig else []
    if not snaps:
        st.info("Загрузите выгрузку портфеля слева, чтобы построить таблицу.")
        return False

    dates = [s.report_date for s in snaps]
    chosen = st.sidebar.selectbox("Дата отчета", dates[::-1], key="report_date",
                                  format_func=lambda d: d.strftime("%d.%m.%Y"))
    st.session_state["ctx"] = Ctx(snaps, _summaries(sig), dates.index(chosen))
    st.sidebar.download_button("Скачать Excel со всеми датами", _excel(sig),
                               file_name=OUTPUT.name, width="stretch",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return True


def ctx() -> Ctx:
    return st.session_state["ctx"]


def val(summary: pd.DataFrame | None, name: str, col: str = KZT):
    """Значение строки сводной; None, если строки нет (например, «Депозиты» = 0)."""
    if summary is None:
        return None
    hit = summary.loc[summary[NAME] == name, col]
    return None if hit.empty or pd.isna(hit.iloc[0]) else float(hit.iloc[0])


# ---------------------------------------------------------------- формат
def num(v, digits: int = 0) -> str:
    return "" if v is None else f"{v:,.{digits}f}".replace(",", " ")


def fmt(v, kind):
    if v is None or pd.isna(v):
        return ""
    if kind == "num":
        return "–" if round(v) == 0 else num(v)
    if kind == "pct1":
        return f"{v:.1%}" if v else ""
    if kind == "pct2":
        return f"{v:.2%}" if v else ""
    return f"{v:.2f}" if v else ""


# ---------------------------------------------------------------- графики
def hbar(df: pd.DataFrame, cat: str, value: str, tooltip: list, sort="-x") -> alt.LayerChart:
    """Горизонтальные столбцы с подписью доли на конце."""
    base = alt.Chart(df).encode(
        y=alt.Y(f"{cat}:N", sort=sort, title=None, axis=alt.Axis(labelLimit=300)),
        x=alt.X(f"{value}:Q", title=None, axis=alt.Axis(format="%", tickCount=5),
                scale=alt.Scale(nice=True)),
        tooltip=tooltip,
    )
    bars = base.mark_bar(color=colors()[0], cornerRadiusEnd=4, height={"band": 0.7})
    labels = base.mark_text(align="left", dx=4, color=text_color()).encode(
        text=alt.Text(f"{value}:Q", format=".1%"))
    return (bars + labels).properties(height=32 * len(df) + 30)


# ---------------------------------------------------------------- рыночные данные и план сделок
SCENARIO_KEY, BASE_RATE_KEY = "scenario_value", "base_rate_value"   # общие для страниц значения


@st.cache_data(show_spinner=False)
def _universe(path: str, mtime: int):
    import market as M
    from portfolio_core import load_config
    return M.load_universe(Path(path), load_config())


def market_file(cfg: dict) -> Path:
    from portfolio_core import BASE
    return BASE / cfg.get("recommendations", {}).get("market_file", "market/universe.xlsx")


def market_data(cfg: dict):
    """(universe, info, имя источника): загруженный в сессии файл или market/universe.xlsx."""
    from portfolio_core import BASE
    override = st.session_state.get("market_override")
    if override:
        return override["df"], override["info"], override["name"]
    main = market_file(cfg)
    if main.exists():
        u, info = _universe(str(main), main.stat().st_mtime_ns)
        return u, info, str(main.relative_to(BASE))
    return None, {}, None


def scenario_controls(cfg: dict, key_prefix: str):
    """Сценарий ставки и базовая ставка — общие для «Рекомендаций» и «Контроля лимитов»."""
    import market as M
    p1, p2 = st.columns([2, 1])
    scenario = p1.segmented_control("Сценарий ставки", M.SCENARIOS, key=f"{key_prefix}_scenario",
                                    default=st.session_state.get(SCENARIO_KEY, "без изменений")) or "без изменений"
    base_rate = p2.number_input("Базовая ставка, %", min_value=0.0, max_value=100.0, step=0.25, format="%.2f",
                                value=float(st.session_state.get(BASE_RATE_KEY, cfg.get("base_rate", 0.0))),
                                key=f"{key_prefix}_base_rate")
    st.session_state[SCENARIO_KEY], st.session_state[BASE_RATE_KEY] = scenario, base_rate
    return scenario, base_rate


def rebalancing(c: "Ctx", cfg: dict, universe, info: dict, scenario: str, base_rate: float) -> dict:
    """Сигналы, план сделок и его проверка лимитами для выбранной даты и сценария."""
    import compliance as CMP
    import market as M
    import signals as S
    ev = None
    if universe is not None:
        settle = M._parse_date(info.get("Дата данных")) or c.snap.report_date
        ev = M.evaluate(universe, c.snap, c.summary, cfg, settle, base_rate)
    inst = c.instruments()
    ratings = dict(zip(inst["code"], inst["rating"]))
    sig = S.build_signals(c.snap, c.summary, c.prev_snap, cfg, ev, scenario, ratings, history=c.snaps[:c.idx])
    plan = CMP.plan_from_signals(sig, ev, c.snap)
    result = CMP.check_trades(c.snap, plan, cfg, ratings)
    return {"ev": ev, "sig": sig, "plan": plan, "result": result,
            "allowed_sig": CMP.filter_signals(sig, result), "ratings": ratings}


def trades_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{"№": r["id"], "Сделка": r["label"], "План, млн ₸": r["planned"] / 1e6,
                          "Исполнимо, млн ₸": r["amount"] / 1e6, "Статус": r["status"],
                          "Причина": r["reason"]} for r in rows])


TRADES_CFG = {"План, млн ₸": st.column_config.NumberColumn(format="localized"),
              "Исполнимо, млн ₸": st.column_config.NumberColumn(format="localized")}
LIMITS_NOTE = ("Лимиты условные; в реальности устанавливаются нормативами АРРФР, правилами фонда "
               "и инвестиционной декларацией.")
