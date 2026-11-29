"""Страница «Динамика»: показатели по всем датам и изменения к предыдущей дате."""
import altair as alt
import pandas as pd
import streamlit as st

from ui_common import KZT, NAME, SHARE, colors, ctx, val

c = ctx()
st.title("Динамика портфеля")

rows = []
for s, sm in zip(c.snaps, c.summaries):
    rows.append({"Дата": s.report_date.strftime("%d.%m.%Y"),
                 "Чистые активы, млн ₸": (val(sm, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0) / 1000,
                 "Акции": val(sm, "Портфель акций", SHARE) or 0,
                 "Облигации": val(sm, "Портфель облигаций", SHARE) or 0})
ts = pd.DataFrame(rows)
order = list(ts["Дата"])
if len(ts) < 2:
    st.info("Для графиков нужно хотя бы две даты: добавьте выгрузку за другую дату в боковой панели.")

x = alt.X("Дата:O", sort=order, title=None, axis=alt.Axis(labelAngle=0))
st.subheader("Чистые активы, млн ₸")
net = alt.Chart(ts).mark_line(strokeWidth=2, color=colors()[0],
                              point=alt.OverlayMarkDef(size=80, filled=True, color=colors()[0])).encode(
    x=x, y=alt.Y("Чистые активы, млн ₸:Q", title=None, scale=alt.Scale(zero=False),
                 axis=alt.Axis(format=",.0f")),
    tooltip=["Дата:O", alt.Tooltip("Чистые активы, млн ₸:Q", format=",.0f")])
st.altair_chart(net.properties(height=280), width="stretch")

st.subheader("Доли акций и облигаций в портфеле")
long = ts.melt(id_vars="Дата", value_vars=["Акции", "Облигации"], var_name="Группа", value_name="Доля")
series = ["Акции", "Облигации"]
share = alt.Chart(long).mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=80, filled=True)).encode(
    x=x, y=alt.Y("Доля:Q", title=None, axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
    color=alt.Color("Группа:N", scale=alt.Scale(domain=series, range=colors()[:2]),
                    legend=alt.Legend(title=None, orient="top")),
    tooltip=["Дата:O", "Группа:N", alt.Tooltip("Доля:Q", format=".2%")])
st.altair_chart(share.properties(height=280), width="stretch")

# ---- изменения к предыдущей дате
st.subheader("Изменения к предыдущей дате")
cur, prev = c.summary, c.prev_summary
if prev is None:
    st.info(f"Для {c.snap.report_date:%d.%m.%Y} нет более ранней даты для сравнения.")
else:
    d0, d1 = c.prev_snap.report_date.strftime("%d.%m.%Y"), c.snap.report_date.strftime("%d.%m.%Y")
    st.caption(f"{d1} к {d0}, стоимость в тыс тенге")
    out = []
    for name in cur[NAME]:
        a, b = val(prev, name) or 0.0, val(cur, name) or 0.0
        if a == 0 and b == 0:
            continue
        sa, sb = val(prev, name, SHARE) or 0.0, val(cur, name, SHARE) or 0.0
        out.append({"Строка": name, d0: a, d1: b, "Изменение": b - a,
                    "Изменение, %": (b - a) / abs(a) if a else None,
                    "Доля, изм. п.п.": (sb - sa) * 100})
    money = st.column_config.NumberColumn(format="localized")
    st.dataframe(pd.DataFrame(out), hide_index=True, width="stretch", height=35 * len(out) + 40,
                 column_config={d0: money, d1: money, "Изменение": money,
                                "Изменение, %": st.column_config.NumberColumn(format="percent"),
                                "Доля, изм. п.п.": st.column_config.NumberColumn(format="%.2f")})
