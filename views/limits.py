"""Страница «Контроль лимитов»: лимиты портфеля, пассивные нарушения, проверка плана сделок."""
import pandas as pd
import streamlit as st

import compliance as CMP
from portfolio_core import date_ru, load_config
from ui_common import (LIMITS_NOTE, TRADES_CFG, ctx, market_data, num, rebalancing, scenario_controls,
                       trades_frame)

c = ctx()
cfg = load_config()
lim = CMP.settings(cfg)

st.title("Контроль лимитов")
st.warning(LIMITS_NOTE, icon=":material/gavel:")
st.caption(f"по состоянию на {date_ru(c.snap.report_date)}; доли — от итого грязных активов. "
           "Параметры — config.yaml → compliance.")

inst = c.instruments()
ratings = dict(zip(inst["code"], inst["rating"]))
rows = CMP.check_portfolio(c.snap, cfg, ratings, history=c.snaps[:c.idx])
ICON = {CMP.STATUS_OK: "✅ OK", CMP.STATUS_NEAR: "⚠️ близко к лимиту", CMP.STATUS_BREACH: "❌ нарушение"}


def limit_text(r: CMP.LimitRow) -> str:
    return "только разрешенные строки" if r.key == "class" else f"≤ {r.limit:.1%}"


breaches = [r for r in rows if r.status == CMP.STATUS_BREACH]
nears = [r for r in rows if r.status == CMP.STATUS_NEAR]
k = st.columns(3)
k[0].metric("Нарушений", len(breaches), border=True)
k[1].metric("Близко к лимиту", len(nears), border=True)
k[2].metric("В норме", len(rows) - len(breaches) - len(nears), border=True)

st.subheader("Лимиты портфеля")
table = pd.DataFrame([{"Лимит": r.name, "Объект": r.obj, "Лимит, доля": limit_text(r),
                       "Факт": "—" if r.key == "class" and r.status == CMP.STATUS_OK else f"{r.value:.2%}",
                       "Сумма, млн ₸": r.kzt / 1e6 if r.kzt else None, "Статус": ICON[r.status]} for r in rows])
st.dataframe(table, hide_index=True, width="stretch",
             column_config={"Сумма, млн ₸": st.column_config.NumberColumn(format="localized")})
st.caption(f"«Близко к лимиту» — от {lim['near_limit_ratio']:.0%} значения лимита. Эмитенты без лимита: "
           f"{', '.join(lim['issuer_exempt']) or 'нет'}. Валюта — по ценным бумагам и РЕПО: деньги в выгрузке "
           f"не разбиты по валютам. Минимальный рейтинг новых покупок облигаций: {lim['min_rating']}.")

st.subheader("Пассивные нарушения")
if not breaches:
    st.success("Пассивных нарушений нет.")
else:
    st.caption(f"Нарушение, возникшее без сделок (из-за изменения цен, погашений и т.п.). Срок устранения — "
               f"{lim['passive_breach_days']} дней с даты обнаружения; дата обнаружения — первая дата подряд "
               "идущих выгрузок, в которых нарушение уже было.")
    st.dataframe(pd.DataFrame([{
        "Лимит": r.name, "Объект": r.obj, "Факт": f"{r.value:.2%}", "Лимит, доля": limit_text(r),
        "Сократить на, млн ₸": r.excess_kzt / 1e6, "Обнаружено": pd.Timestamp(r.detected),
        "Устранить до": pd.Timestamp(r.deadline), "Осталось дней": (r.deadline - c.snap.report_date).days,
    } for r in breaches]), hide_index=True, width="stretch", column_config={
        "Сократить на, млн ₸": st.column_config.NumberColumn(format="localized"),
        "Обнаружено": st.column_config.DateColumn(format="DD.MM.YYYY"),
        "Устранить до": st.column_config.DateColumn(format="DD.MM.YYYY")})

st.subheader("Проверка плана сделок")
st.caption("План — сделки из сигналов страницы «Рекомендации» для выбранного сценария ставки.")
scenario, base_rate = scenario_controls(cfg, "limits")
universe, info, src = market_data(cfg)
if universe is None:
    st.caption("Рыночных данных нет — в плане только реинвестирование погашений и РЕПО.")
rb = rebalancing(c, cfg, universe, info, scenario, base_rate)
res = rb["result"]
if not res.rows:
    st.info("Сделок в плане нет.")
else:
    st.dataframe(trades_frame(res.rows), hide_index=True, width="stretch", column_config=TRADES_CFG)
    st.caption(f"Свободные деньги: {num(res.cash_before / 1e6)} → {num(res.cash_after / 1e6)} млн ₸. "
               f"«{CMP.ACTIVE}» — сделка создает или усиливает превышение лимита и исключается из плана.")
    st.markdown("**Структура после разрешенных сделок**")
    before = {(r.key, r.obj): r for r in res.before}
    after_rows = []
    for r in res.after:
        b = before.get((r.key, r.obj))
        after_rows.append({"Лимит": r.name, "Объект": r.obj, "Лимит, доля": limit_text(r),
                           "До сделок": f"{b.value:.2%}" if b else "—",
                           "После сделок": "—" if r.key == "class" and r.status == CMP.STATUS_OK else f"{r.value:.2%}",
                           "Статус после": ICON[r.status]})
    st.dataframe(pd.DataFrame(after_rows), hide_index=True, width="stretch")
