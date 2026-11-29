"""Страница «Обзор»: ключевые показатели и структура портфеля по группам."""
import altair as alt
import pandas as pd
import streamlit as st

from portfolio_core import date_ru
from ui_common import KZT, SHARE, colors, ctx, num, text_color, val

c = ctx()
s, p = c.summary, c.prev_summary

st.title("Обзор портфеля")
st.caption(f"по состоянию на {date_ru(c.snap.report_date)}"
           + (f"; изменения к {c.prev_snap.report_date:%d.%m.%Y}" if p is not None else ""))


def card(col, label, cur, prev, show, delta_show):
    delta = None
    if prev is not None and cur is not None:
        d = cur - prev
        delta = delta_show(d)
    col.metric(label, show(cur) if cur is not None else "—", delta, border=True)


sign = lambda x, s: ("+" if x > 0 else "") + s     # noqa: E731
BONDS = "Портфель облигаций"
k = st.columns(5)
card(k[0], "Итого грязные активы, млн ₸",
     (val(s, "ИТОГО ГРЯЗНЫЕ АКТИВЫ") or 0) / 1000,
     None if p is None else (val(p, "ИТОГО ГРЯЗНЫЕ АКТИВЫ") or 0) / 1000,
     lambda v: num(v), lambda d: sign(d, num(d)))
card(k[1], "Итого чистые активы, млн ₸",
     (val(s, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0) / 1000,
     None if p is None else (val(p, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0) / 1000,
     lambda v: num(v), lambda d: sign(d, num(d)))
card(k[2], "Доля облигаций", val(s, BONDS, SHARE), val(p, BONDS, SHARE),
     lambda v: f"{v:.1%}", lambda d: sign(d, f"{d * 100:.2f} п.п."))
card(k[3], "Доходность облигаций (YTM)", val(s, BONDS, "Доходность до погашения"),
     val(p, BONDS, "Доходность до погашения"),
     lambda v: f"{v:.2%}", lambda d: sign(d, f"{d * 100:.2f} п.п."))
card(k[4], "Дюрация облигаций, лет", val(s, BONDS, "Дюрация"), val(p, BONDS, "Дюрация"),
     lambda v: f"{v:.2f}", lambda d: sign(d, f"{d:.2f}"))
st.caption("Доходность и дюрация — средневзвешенные по стоимости, по всему портфелю облигаций.")

# ---- структура по группам (в сумме = итого грязные активы)
st.subheader("Структура портфеля по группам")
groups = [("Акции", ["Портфель акций"]),
          ("Облигации", ["Портфель облигаций"]),
          ("Структурные ноты", ["Структурные ноты"]),
          ("Обратное РЕПО", ["Обратное РЕПО"]),
          ("Дебиторская задолженность", ["Дебиторская Задолженность"]),
          ("Деньги", ["Деньги"]),
          ("Прочее (депозиты, доли)", ["Депозиты", "Прочие активы (доля)"])]
dirty = val(s, "ИТОГО ГРЯЗНЫЕ АКТИВЫ") or 0
rows = []
for i, (g, names) in enumerate(groups):
    v = sum(val(s, n) or 0 for n in names)
    rows.append({"Группа": g, "order": i, "млн ₸": v / 1000, "Доля": v / dirty if dirty else 0})
df = pd.DataFrame(rows)
pie_df = df[df["млн ₸"] > 0]
domain = [g for g, _ in groups]

left, right = st.columns([3, 2], vertical_alignment="center")
base = alt.Chart(pie_df).encode(
    theta=alt.Theta("млн ₸:Q", stack=True),
    order=alt.Order("order:Q"),
    tooltip=[alt.Tooltip("Группа:N"), alt.Tooltip("млн ₸:Q", format=",.0f"),
             alt.Tooltip("Доля:Q", format=".1%")],
)
arcs = base.mark_arc(outerRadius=130, padAngle=0.012, cornerRadius=3).encode(
    color=alt.Color("Группа:N", sort=domain,
                    scale=alt.Scale(domain=domain, range=colors()[:len(domain)]),
                    legend=alt.Legend(title=None, orient="bottom", columns=2)))
labels = base.transform_filter("datum['Доля'] >= 0.03").mark_text(
    radius=152, fontSize=12, color=text_color()).encode(text=alt.Text("Доля:Q", format=".1%"))
left.altair_chart((arcs + labels).properties(height=380), width="stretch")

right.dataframe(df.drop(columns="order"), hide_index=True, width="stretch",
                column_config={"млн ₸": st.column_config.NumberColumn(format="localized"),
                               "Доля": st.column_config.NumberColumn(format="percent")})
if (df["млн ₸"] < 0).any():
    right.caption("Группы с отрицательной суммой на диаграмме не показаны.")
