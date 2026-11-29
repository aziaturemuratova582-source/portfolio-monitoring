"""Страница «Риски»: структура по рейтингам, валютам и топ-10 эмитентов."""
import altair as alt
import pandas as pd
import streamlit as st

from ui_common import BOND_TABLE_CATS, GRADES, SECURITY_CATS, ctx, hbar, val

c = ctx()
st.title("Риски")

scope = st.segmented_control("Какие бумаги учитывать", ["Все ценные бумаги", "Только облигации"],
                             default="Все ценные бумаги") or "Все ценные бумаги"
cats = SECURITY_CATS if scope == "Все ценные бумаги" else BOND_TABLE_CATS
df = c.instruments()
df = df[df["category"].isin(cats)]
dirty = (val(c.summary, "ИТОГО ГРЯЗНЫЕ АКТИВЫ") or 0) * 1000   # сводная в тыс тенге, бумаги в тенге
total = df["kzt"].sum()
st.caption(f"Доли — от итого грязных активов. Учтено бумаг на {total / dirty:.1%} портфеля; "
           "РЕПО, деньги и дебиторская задолженность не включены.")


def grouped(col: str) -> pd.DataFrame:
    g = df.groupby(col, as_index=False)["kzt"].sum()
    g["млн ₸"] = g["kzt"] / 1e6
    g["Доля"] = g["kzt"] / dirty if dirty else 0
    return g.drop(columns="kzt")


TIP = lambda cat: [alt.Tooltip(f"{cat}:N"), alt.Tooltip("млн ₸:Q", format=",.0f"),  # noqa: E731
                   alt.Tooltip("Доля:Q", format=".2%")]
TABLE_CFG = {"млн ₸": st.column_config.NumberColumn(format="localized"),
             "Доля": st.column_config.NumberColumn(format="percent")}

left, right = st.columns(2)
with left:
    st.subheader("По кредитным рейтингам")
    r = grouped("grade").rename(columns={"grade": "Рейтинг"})
    order = [g for g in GRADES if g in set(r["Рейтинг"])]
    st.altair_chart(hbar(r, "Рейтинг", "Доля", TIP("Рейтинг"), sort=order), width="stretch")
    st.caption("Рейтинг эмитента/выпуска из выгрузки; шкала Moody's приведена к S&P.")
    with st.expander("Таблица по рейтингам"):
        detail = df.assign(rating=df["rating"].replace("", "нет рейтинга")).groupby(
            ["grade", "rating"], as_index=False)["kzt"].sum()
        detail["млн ₸"] = detail["kzt"] / 1e6
        detail["Доля"] = detail["kzt"] / dirty
        detail["_o"] = detail["grade"].map(GRADES.index)
        st.dataframe(detail.sort_values(["_o", "Доля"], ascending=[True, False])
                     .rename(columns={"grade": "Группа", "rating": "Рейтинг в выгрузке"})
                     .drop(columns=["kzt", "_o"]),
                     hide_index=True, width="stretch", column_config=TABLE_CFG)

with right:
    st.subheader("По валютам")
    v = grouped("currency").rename(columns={"currency": "Валюта"})
    st.altair_chart(hbar(v, "Валюта", "Доля", TIP("Валюта")), width="stretch")
    with st.expander("Таблица по валютам"):
        st.dataframe(v.sort_values("Доля", ascending=False), hide_index=True, width="stretch",
                     column_config=TABLE_CFG)

st.subheader("Топ-10 эмитентов по доле в портфеле")
e = df.assign(Эмитент=df["issuer"].str.strip().str.upper()).groupby("Эмитент", as_index=False).agg(
    kzt=("kzt", "sum"), Бумаг=("code", "nunique"))
e["млн ₸"] = e["kzt"] / 1e6
e["Доля"] = e["kzt"] / dirty
top = e[e["Эмитент"] != ""].nlargest(10, "Доля").drop(columns="kzt")
st.altair_chart(hbar(top, "Эмитент", "Доля", TIP("Эмитент") + [alt.Tooltip("Бумаг:Q")]), width="stretch")
with st.expander("Таблица топ-10 эмитентов"):
    st.dataframe(top, hide_index=True, width="stretch", column_config=TABLE_CFG)
