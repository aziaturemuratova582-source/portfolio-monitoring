"""Веб-приложение: загрузите выгрузку портфеля -> сводная таблица, обзор, динамика,
облигации и риски.
Запуск:  streamlit run app.py
Страницы лежат в папке views/, общая боковая панель и данные — в ui_common.py.
"""
import streamlit as st

from ui_common import sidebar

st.set_page_config(page_title="Структура портфеля", layout="wide")

pages = [
    st.Page("views/summary.py", title="Сводная", icon=":material/table_chart:", default=True),
    st.Page("views/overview.py", title="Обзор", icon=":material/dashboard:"),
    st.Page("views/dynamics.py", title="Динамика", icon=":material/show_chart:"),
    st.Page("views/bonds.py", title="Облигации", icon=":material/receipt_long:"),
    st.Page("views/risks.py", title="Риски", icon=":material/shield:"),
    st.Page("views/recommendations.py", title="Рекомендации", icon=":material/lightbulb:"),
    st.Page("views/limits.py", title="Контроль лимитов", icon=":material/gavel:"),
]
page = st.navigation(pages)

if sidebar():          # загрузка файлов и выбор даты — общие для всех страниц
    page.run()
