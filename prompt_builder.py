"""Запрос для внешнего ИИ: роль, данные портфеля, цели и лимиты, сигналы, сценарий ставки
и инструкция. Без Streamlit — функцию build_prompt можно вызывать из тестов и скриптов.

Числа форматируются теми же функциями, что и комментарий (commentary.py).
"""
from __future__ import annotations

import pandas as pd

from commentary import _n, money, pct, pp, rate, range_pct
from portfolio_core import Snapshot, date_ru
from signals import KZT, NAME, SHARE, Signals, _row, reinvest_target

ROLE = ("Ты — инвестиционный аналитик управляющей компании в Казахстане. Напиши комментарий к портфелю "
        "для управляющего на русском языке, 6–8 предложений, деловой стиль, без списков.")
INSTRUCTION = ("Опиши, что изменилось в портфеле, какие есть отклонения от целевой структуры, что "
               "целесообразно докупить или сократить и почему, с учетом сценария ставки, и какие риски "
               "стоит учесть. Опирайся только на приведенные данные, не придумывай цифры. В конце укажи, "
               "что рекомендации носят информационный характер.")
KIND_RU = {"buy": "купить", "replace": "заменить", "reinvest": "реинвестировать", "repo": "нарастить"}


# ---------------------------------------------------------------- текстовые таблицы
def text_table(headers: list[str], rows: list[list[str]], right: set[int] | None = None) -> str:
    """Компактная моноширинная таблица: колонки через « | », числа выровнены вправо."""
    right = right or set()
    rows = [[str(c) for c in r] for r in rows]
    w = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    fmt = lambda cells: " | ".join(c.rjust(w[i]) if i in right else c.ljust(w[i])  # noqa: E731
                                   for i, c in enumerate(cells)).rstrip()
    return "\n".join([fmt(headers), "-+-".join("-" * x for x in w)] + [fmt(r) for r in rows])


def pct2(x: float) -> str:
    """YTM в запросе — с двумя знаками: иначе 6,9% − 5,8% не сходится со спредом +1,01 п.п."""
    return _n(x, 2) + "%"


def pp2(x: float) -> str:
    return ("+" if x > 0 else "") + _n(x, 2) + " п.п."


def _v(x, f) -> str:
    return "—" if x is None or (isinstance(x, float) and pd.isna(x)) else f(x)


# ---------------------------------------------------------------- таблица сигналов
def signals_table(sig: Signals, cfg: dict) -> pd.DataFrame:
    """Единая таблица сигналов: правило, бумага/класс, текущее значение, цель, действие, сумма.
    Та же таблица показывается на странице «Рекомендации»."""
    rc = cfg.get("recommendations", {})
    spread, min_r = rc.get("min_spread_pp", 1.0), rc.get("min_rating", "BB")
    rows = []
    for d in sig.deviations:
        bound = d["hi"] if d["side"] == "above" else d["lo"]
        rows.append({"Правило": "Целевой диапазон доли", "Бумага/класс": d["name"],
                     "Текущее значение": pct(d["share"]), "Цель": range_pct(d["lo"], d["hi"]),
                     "Действие": f"{'сократить' if d['side'] == 'above' else 'увеличить'} до {pct(bound)}",
                     "Сумма": money(d["gap_kzt"])})
    for a in sig.actions:
        k = a["kind"]
        if k in ("buy", "replace"):
            bench = a["ytm"] - a["spread"]
            obj = f"{a['code']} ({a['klass']})"
            act = KIND_RU[k] if k == "buy" else f"заменить {a['old_code']} (YTM {pct2(a['old_ytm'])}) на {a['code']}"
            rows.append({"Правило": f"YTM выше средней по классу на {_n(spread, 1)}+ п.п., рейтинг не ниже {min_r}",
                         "Бумага/класс": obj,
                         "Текущее значение": f"YTM {pct2(a['ytm'])} при средней по классу {pct2(bench)}; "
                                             f"рейтинг {a['rating'] or '—'}; дюрация {_n(a['duration'], 2)}",
                         "Цель": f"спред ≥ {_n(spread, 1)} п.п. (факт {pp2(a['spread'])})",
                         "Действие": act, "Сумма": "до " + money(a["amount"])})
        elif k == "reinvest":
            rows.append({"Правило": f"Погашения в ближайшие {a['days']} дней", "Бумага/класс": ", ".join(a["codes"]),
                         "Текущее значение": f"погашается {money(a['amount'])}", "Цель": "—",
                         "Действие": "реинвестировать " + reinvest_target(a, sig.scenario),
                         "Сумма": money(a["amount"])})
        elif k == "repo":
            rows.append({"Правило": "Сценарий «рост»: обратное РЕПО до середины целевого диапазона",
                         "Бумага/класс": "Обратное РЕПО", "Текущее значение": pct(a["share"]),
                         "Цель": pct(a["goal_pct"]), "Действие": "нарастить", "Сумма": money(a["amount"])})
    names = {"issuer": "Лимит на эмитента", "unrated": "Лимит: облигации без рейтинга",
             "equity": "Лимит: акции и ETF", "usd": "Лимит: активы в долларах США",
             "class": "Разрешенные классы активов"}
    for r in sig.risks:
        excess = r.get("excess_kzt", max(r["value"] - r["limit"], 0) / 100 * sig.dirty_kzt)
        act = "сократить" if r["breach"] else "контролировать (близко к лимиту)"
        if r["breach"] and r.get("deadline"):
            act += f" до {r['deadline']:%d.%m.%Y} (пассивное нарушение)"
        rows.append({"Правило": names.get(r["kind"], r["kind"]),
                     "Бумага/класс": r.get("name") or "весь портфель",
                     "Текущее значение": pct(r["value"]),
                     "Цель": "запрещено" if r["kind"] == "class" else f"≤ {pct(r['limit'])}",
                     "Действие": act, "Сумма": money(excess) if r["breach"] else "—"})
    return pd.DataFrame(rows, columns=["Правило", "Бумага/класс", "Текущее значение", "Цель", "Действие", "Сумма"])


# ---------------------------------------------------------------- блоки запроса
def _summary_block(summary: pd.DataFrame) -> str:
    rows = []
    for _, r in summary.iterrows():
        name = r[NAME] if r["kind"] not in ("sub", "total") else r[NAME].upper()
        rows.append([name, _v(r[KZT], lambda x: _n(x)), _v(r[SHARE], lambda x: pct(x * 100)),
                     _v(r["Доходность до погашения"], lambda x: pct2(x * 100)),
                     _v(r["Дюрация"], lambda x: _n(x, 2))])
    return text_table(["Строка сводной", "Стоимость, тыс тенге", "Доля в портфеле", "Доходность (YTM)",
                       "Дюрация, лет"], rows, right={1, 2, 3, 4})


def _changes_block(cur: pd.DataFrame, prev: pd.DataFrame | None, prev_date) -> str:
    if prev is None:
        return "Предыдущей даты в данных нет — изменения не рассчитываются."
    net0, net1 = _row(prev, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0, _row(cur, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0
    rows = [["Чистые активы, тыс тенге", _n(net0), _n(net1), _n(net1 - net0),
             pct((net1 - net0) / net0 * 100, signed=True) if net0 else "—"]]
    for label, name, col in [("Доля акций", "Портфель акций", SHARE),
                             ("Доля облигаций", "Портфель облигаций", SHARE),
                             ("Доходность облигаций (YTM)", "Портфель облигаций", "Доходность до погашения")]:
        a, b = (_row(prev, name, col) or 0) * 100, (_row(cur, name, col) or 0) * 100
        f = pct2 if col != SHARE else pct
        rows.append([label, f(a), f(b), pp2(b - a) if col != SHARE else pp(b - a, signed=True), "—"])
    d0, d1 = (_row(prev, "Портфель облигаций", "Дюрация"), _row(cur, "Портфель облигаций", "Дюрация"))
    if d0 is not None and d1 is not None:
        rows.append(["Дюрация облигаций, лет", _n(d0, 2), _n(d1, 2), ("+" if d1 > d0 else "") + _n(d1 - d0, 2), "—"])
    return text_table(["Показатель", f"{prev_date:%d.%m.%Y}", "Текущая дата", "Изменение", "Изменение, %"],
                      rows, right={1, 2, 3, 4})


def _targets_block(summary: pd.DataFrame, cfg: dict) -> str:
    rows = [[name, range_pct(lo, hi), pct((_row(summary, name, SHARE) or 0) * 100)]
            for name, (lo, hi) in cfg.get("targets", {}).items()]
    out = [text_table(["Строка сводной", "Целевой диапазон доли", "Факт"], rows, right={1, 2})
           if rows else "Целевые диапазоны не заданы."]
    from compliance import settings
    lim, rc = settings(cfg), cfg.get("recommendations", {})
    ex = ", ".join(lim["issuer_exempt"]) or "нет"
    lines = [f"- на одного эмитента: не более {pct(lim['max_issuer_share'] * 100)} активов (без лимита: {ex})",
             f"- акции и ETF: не более {pct(lim['max_equity_share'] * 100)} активов",
             f"- активы в долларах США: не более {pct(lim['max_usd_share'] * 100)} активов",
             f"- облигации без кредитного рейтинга: не более {pct(lim['max_unrated_share'] * 100)} активов",
             f"- новые покупки облигаций — с рейтингом не ниже {lim['min_rating']}",
             f"- разрешенные строки сводной: {', '.join(lim['allowed_classes'] or []) or 'без ограничений'}",
             f"- пассивное нарушение устраняется в течение {lim['passive_breach_days']} дней",
             f"- «близко к лимиту» — от {_n(lim['near_limit_ratio'] * 100)}% значения лимита"]
    lines.append(f"- правило отбора бумаг на покупку: YTM выше средневзвешенной YTM своего класса в портфеле "
                 f"на {_n(rc.get('min_spread_pp', 1.0), 1)}+ п.п., рейтинг не ниже {rc.get('min_rating', 'BB')}, "
                 f"сумма одной покупки — не более {pct(rc.get('max_single_buy_pct', 2.0))} активов")
    out.append("Лимиты (доли — от итого грязных активов):\n" + "\n".join(lines))
    return "\n\n".join(out)


def build_prompt(snap: Snapshot, summary: pd.DataFrame, prev_snap: Snapshot | None,
                 prev_summary: pd.DataFrame | None, sig: Signals, cfg: dict,
                 rate_scenario: str, base_rate: float, market_info: dict | None = None) -> str:
    st = signals_table(sig, cfg)
    sig_txt = (text_table(list(st.columns), st.values.tolist(), right=set())
               if not st.empty else "Сигналов нет.")
    prev_txt = f"{date_ru(prev_snap.report_date)} ({prev_snap.report_date:%d.%m.%Y})" if prev_snap else "нет"
    mkt = ""
    if market_info:
        src = str(market_info.get("Источник") or "—").rstrip(". ")
        mkt = f"\nРыночные данные для отбора бумаг: {market_info.get('Дата данных', '—')}, источник: {src}."
    parts = [
        ROLE,
        f"## Даты\nДата отчета: {date_ru(snap.report_date)} ({snap.report_date:%d.%m.%Y}).\n"
        f"Предыдущая дата: {prev_txt}.\nКурс USD на дату отчета: {_n(snap.usd_rate, 2)} тенге.",
        "## Сводная таблица «Структура портфеля по типу активов» на дату отчета\n"
        "Доля — от итого грязных активов; доходность и дюрация — средневзвешенные по стоимости; "
        "заглавными буквами — подытоги и итоги.\n\n" + _summary_block(summary),
        "## Изменения к предыдущей дате\n" + _changes_block(summary, prev_summary,
                                                              prev_snap.report_date if prev_snap else None),
        "## Целевые диапазоны и лимиты (config.yaml; лимиты условные)\n" + _targets_block(summary, cfg),
        "## Сигналы\n" + sig_txt + mkt,
        f"## Ставка\nБазовая ставка НБК: {rate(base_rate)}.\nСценарий ставки: {rate_scenario}.",
        "## Задание\n" + INSTRUCTION,
    ]
    return "\n\n".join(parts) + "\n"
