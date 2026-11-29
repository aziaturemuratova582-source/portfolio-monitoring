"""Страница «Облигации»: все облигации с фильтрами и ближайшие погашения."""
from datetime import timedelta

import pandas as pd
import streamlit as st

from ui_common import BOND_TABLE_CATS, ctx, num

c = ctx()
rdate = c.snap.report_date
st.title("Облигации")
st.caption(f"по состоянию на {rdate:%d.%m.%Y}")

d = c.snap.instruments
d = d[d["category"].isin(BOND_TABLE_CATS)]
t = pd.DataFrame({
    "Код": d["code"], "Эмитент": d["issuer"], "Валюта": d["currency"], "Строка сводной": d["category"],
    "YTM, %": d["ytm"], "Дюрация, лет": d["duration"],
    "Погашение": pd.to_datetime(d["maturity"]), "Стоимость, тыс ₸": d["kzt"] / 1000,
}).sort_values("Стоимость, тыс ₸", ascending=False)

cfg = {"YTM, %": st.column_config.NumberColumn(format="%.2f"),
       "Дюрация, лет": st.column_config.NumberColumn(format="%.2f"),
       "Погашение": st.column_config.DateColumn(format="DD.MM.YYYY"),
       "Стоимость, тыс ₸": st.column_config.NumberColumn(format="localized")}

f1, f2 = st.columns(2)
cats = [x for x in BOND_TABLE_CATS if x in set(t["Строка сводной"])]
pick_cat = f1.multiselect("Строка сводной", cats, default=cats)
curs = sorted(t["Валюта"].unique())
pick_cur = f2.multiselect("Валюта", curs, default=curs)
view = t[t["Строка сводной"].isin(pick_cat) & t["Валюта"].isin(pick_cur)]
st.caption(f"Бумаг: {len(view)}, стоимость {num(view['Стоимость, тыс ₸'].sum())} тыс ₸")
st.dataframe(view, hide_index=True, width="stretch", column_config=cfg)

st.subheader("Погашения в ближайшие 90 дней")
horizon = rdate + timedelta(days=90)
soon = t[t["Погашение"].notna()
         & (t["Погашение"] >= pd.Timestamp(rdate)) & (t["Погашение"] <= pd.Timestamp(horizon))].copy()
soon.insert(0, "Дней до погашения", (soon["Погашение"] - pd.Timestamp(rdate)).dt.days)
soon = soon.sort_values(["Погашение", "Код"])
if soon.empty:
    st.info(f"До {horizon:%d.%m.%Y} погашений облигаций нет.")
else:
    st.caption(f"с {rdate:%d.%m.%Y} по {horizon:%d.%m.%Y}, по всем облигациям (без учета фильтров выше): "
               f"{len(soon)} бумаг на {num(soon['Стоимость, тыс ₸'].sum())} тыс ₸")
    st.dataframe(soon, hide_index=True, width="stretch", column_config=cfg)
