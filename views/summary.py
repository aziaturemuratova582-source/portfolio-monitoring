"""Страница «Сводная»: таблица «Структура портфеля по типу активов»."""
import streamlit as st

from portfolio_core import checks, date_ru
from ui_common import ctx, fmt

c = ctx()
snap, summary = c.snap, c.summary

st.title("Структура портфеля по типу активов")

cols = [("Код финансового инструмента", "txt"), ("Доходность до погашения", "pct2"),
        ("Дюрация", "dur"), ("Рыночная стоимость, тыс $", "num"),
        ("Текущая стоимость, тыс тенге", "num"), ("Доля в отделе %", "pct1"),
        ("Доля в портфеле %", "pct2")]
style = {"item": "", "item_italic": "font-style:italic;",
         "sub": "font-weight:700;background:#DDEBF7;color:#191919;",
         "total": "font-weight:700;font-style:italic;background:#D9D9D9;color:#191919;"}
head = "".join(f'<th style="background:#1F3E7A;color:#fff;padding:6px;text-align:'
               f'{"left" if i == 0 else "center"}">{col}</th>' for i, (col, _) in enumerate(cols))
body = ""
for _, r in summary.iterrows():
    tds = "".join(
        f'<td style="padding:4px 6px;border-bottom:1px solid #BFBFBF;text-align:'
        f'{"left" if k == "txt" else "center"}">{r[col] if k == "txt" else fmt(r[col], k)}</td>'
        for col, k in cols)
    body += f'<tr style="{style[r["kind"]]}">{tds}</tr>'
st.markdown(f"<div style='text-align:right;font-size:13px'>по состоянию на "
            f"{date_ru(snap.report_date)}</div>"
            f"<div style='overflow-x:auto'>"
            f"<table style='border-collapse:collapse;width:100%;font-size:14px'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
            f"<div style='font-size:12px;font-weight:700;font-style:italic'>*без эмитентов РФ</div>",
            unsafe_allow_html=True)

for label, a, b, ok in checks(snap, summary):
    (st.success if ok else st.error)(f"{label}: расчет {a:,.0f} / в выгрузке {b:,.0f}".replace(",", " "))

with st.expander("Какие бумаги в какую строку попали"):
    st.dataframe(snap.instruments[["category", "code", "issuer", "currency", "ytm", "duration", "kzt"]],
                 width="stretch")
