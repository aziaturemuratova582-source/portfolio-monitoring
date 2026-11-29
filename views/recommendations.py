"""Страница «Рекомендации»: кандидаты на покупку из рыночных данных и сценарий ставки."""
from datetime import date
from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st

import market as M
from commentary import make_commentary
from prompt_builder import build_prompt, signals_table
from portfolio_core import BASE, date_ru, load_config
from ui_common import (LIMITS_NOTE, TRADES_CFG, _universe, ctx, market_data, market_file, num, rebalancing,
                       scenario_controls, trades_frame, val)

c = ctx()
cfg = load_config()
rc = cfg.get("recommendations", {})
MAIN = market_file(cfg)

st.title("Рекомендации")
if flash := st.session_state.pop("market_flash", None):
    st.success(flash)


# ---------------------------------------------------------------- источник рыночных данных
override = st.session_state.get("market_override")
universe, info, src_name = market_data(cfg)

if universe is None:
    st.warning(f"Нет файла рыночных данных {MAIN.relative_to(BASE)}. Загрузите его в блоке внизу страницы.")
else:
    mdate = M._parse_date(info.get("Дата данных"))
    lines = [f"**Рыночные данные:** {src_name}",
             f"**Дата данных:** {mdate:%d.%m.%Y}" if mdate else "**Дата данных:** не указана"]
    lines += [f"**{k}:** {v}" for k, v in info.items() if k != "Дата данных"]
    st.info("  \n".join(lines), icon=":material/database:")
    if mdate and (c.snap.report_date - mdate).days > 0:
        st.caption(f"Рыночные данные старше даты портфеля ({c.snap.report_date:%d.%m.%Y}).")
    if override and st.button("Вернуться к основному файлу " + str(MAIN.relative_to(BASE))):
        del st.session_state["market_override"]
        st.rerun()

# ---------------------------------------------------------------- параметры
scenario, base_rate = scenario_controls(cfg, "reco")
st.caption(f"Правило: YTM бумаги выше средневзвешенной YTM своего класса в портфеле на "
           f"{rc.get('min_spread_pp', 1.0):g}+ п.п., рейтинг не ниже {rc.get('min_rating', 'BB')}, "
           "бумаги еще нет в портфеле. Параметры — в config.yaml → recommendations.")

rb = rebalancing(c, cfg, universe, info, scenario, base_rate)
ev, res = rb["ev"], rb["result"]
if universe is not None:
    s = c.summary
    avg_dur = M.portfolio_bond_duration(s)
    settle = M._parse_date(info.get("Дата данных")) or c.snap.report_date
    cands = M.prioritize(ev[ev["candidate"]], scenario, avg_dur)
    dirty = (val(s, "ИТОГО ГРЯЗНЫЕ АКТИВЫ") or 0) * 1000

    k = st.columns(4)
    k[0].metric("Кандидатов на покупку", f"{len(cands)} из {len(ev)}", border=True)
    k[1].metric("Средняя дюрация облигаций портфеля", f"{avg_dur:.2f} лет" if avg_dur else "—", border=True)
    gcb = val(s, "ГЦБ в тенге", "Доходность до погашения")
    k[2].metric("YTM ГЦБ в тенге в портфеле", f"{gcb:.2%}" if gcb else "—",
                f"{gcb * 100 - base_rate:+.2f} п.п. к базовой" if gcb else None, delta_color="off", border=True)
    k[3].metric("Базовая ставка", f"{base_rate:.2f}%", border=True)

    explain = {
        "снижение": f"При снижении ставки цены длинных бумаг растут сильнее: приоритет — дюрация выше средней "
                    f"по портфелю ({avg_dur:.2f} лет), внутри групп — по спреду к классу.",
        "рост": f"При росте ставки длинные бумаги дешевеют сильнее: приоритет — дюрация ниже средней "
                f"({avg_dur:.2f} лет) и обратное РЕПО, которое быстро переразмещается по новой ставке.",
        "без изменений": "Ставка не меняется: кандидаты упорядочены по доходности (YTM).",
    }
    st.subheader(f"Сценарий: {scenario}")
    st.write(explain[scenario])

    if scenario == "рост":
        repo = M.reverse_repo_stats(c.snap, dirty)
        with st.container(border=True):
            st.markdown("**Приоритет: обратное РЕПО**")
            if repo:
                r = st.columns(3)
                r[0].metric("Доля в портфеле", f"{repo['share']:.2%}")
                r[1].metric("Средневзв. ставка", f"{repo['rate']:.2f}%",
                            f"{repo['rate'] - base_rate:+.2f} п.п. к базовой", delta_color="off")
                r[2].metric("Средний срок до закрытия", f"{repo['days']:.0f} дн." if repo["days"] else "—")
                st.caption(f"Сейчас в обратном РЕПО {num(repo['kzt'] / 1e6)} млн ₸. При росте ставки короткое РЕПО "
                           "переразмещается по новой ставке; освобождающиеся средства и погашения — в РЕПО "
                           "и короткие бумаги из списка ниже.")
            else:
                st.caption("Обратного РЕПО в портфеле нет — при росте ставки стоит рассмотреть его открытие.")

    st.subheader("Кандидаты на покупку")
    show_cols = {"priority": "Приоритет", "code": "Код", "issuer": "Эмитент", "klass": "Класс",
                 "currency": "Валюта", "rating": "Рейтинг", "maturity": "Погашение", "ytm": "YTM, %",
                 "bench": "Ср. YTM класса в портфеле, %", "spread": "Спред к классу, п.п.",
                 "duration": "Дюрация, лет", "vs_base": "Спред к базовой, п.п.", "price": "Цена, %"}
    cfg_cols = {"Приоритет": st.column_config.CheckboxColumn(),
                "Погашение": st.column_config.DateColumn(format="DD.MM.YYYY"),
                **{n: st.column_config.NumberColumn(format="%.2f") for n in
                   ["YTM, %", "Ср. YTM класса в портфеле, %", "Спред к классу, п.п.", "Дюрация, лет",
                    "Спред к базовой, п.п.", "Цена, %"]}}
    if cands.empty:
        st.info("По текущим правилам кандидатов нет. Причины по каждой бумаге — в таблице ниже.")
    else:
        t = cands[list(show_cols)].rename(columns=show_cols)
        t["Погашение"] = pd.to_datetime(t["Погашение"])
        if scenario == "без изменений":
            t = t.drop(columns="Приоритет")
        st.dataframe(t, hide_index=True, width="stretch", column_config=cfg_cols)
        st.caption(f"Дюрация Маколея на {settle:%d.%m.%Y} — той же функцией, что в portfolio_core.py "
                   "(ГЦБ в тенге — 1 купон в год, остальные — 2).")

    with st.expander(f"Все бумаги из рыночных данных ({len(ev)}) и почему они не прошли"):
        allt = ev.assign(status=ev["reason"].replace("", "✅ кандидат"))
        allt = allt[["status", *[k for k in show_cols if k != "priority"]]].rename(
            columns={**show_cols, "status": "Статус"})
        allt["Погашение"] = pd.to_datetime(allt["Погашение"])
        st.dataframe(allt, hide_index=True, width="stretch", column_config=cfg_cols)

# ---------------------------------------------------------------- план сделок и контроль лимитов
st.subheader("План сделок")
st.caption("Сделки из сигналов выше, проверенные лимитами (страница «Контроль лимитов»): структура "
           "считается после каждой сделки; покупки оплачиваются из строки «Деньги», погашения и продажи ее "
           "пополняют. " + LIMITS_NOTE)
if not res.rows:
    st.info("Сделок в плане нет.")
else:
    ok_rows, bad_rows = res.allowed, res.blocked
    m = st.columns(3)
    m[0].metric("Сделок прошли проверку", f"{len(ok_rows)} из {len(res.rows)}", border=True)
    m[1].metric("Заблокировано", len(bad_rows), border=True)
    m[2].metric("Свободные деньги, млн ₸", f"{num(res.cash_before / 1e6)} → {num(res.cash_after / 1e6)}",
                border=True)
    st.markdown("**Прошли проверку**")
    if ok_rows:
        st.dataframe(trades_frame(ok_rows), hide_index=True, width="stretch", column_config=TRADES_CFG)
    else:
        st.caption("Ни одна сделка не прошла проверку.")
    if bad_rows:
        st.markdown("**Заблокированы**")
        st.dataframe(trades_frame(bad_rows), hide_index=True, width="stretch", column_config=TRADES_CFG)

# ---------------------------------------------------------------- комментарий аналитика
st.subheader("Комментарий аналитика")
mode = cfg.get("commentary_mode", "template")
st.caption(f"Текст собирается {'по шаблонам в Python' if mode == 'template' else 'через Claude API'} "
           f"(config.yaml → commentary_mode: «{mode}») из сводной, сигналов и выбранного сценария ставки. "
           "Целевые диапазоны и лимиты — config.yaml → targets, limits.")
ckey = (str(c.snap.report_date), scenario, float(base_rate), src_name)
tag = {"снижение": "down", "без изменений": "flat", "рост": "up"}[scenario]


def current_signals():
    """Сигналы с исполнимыми сделками (заблокированные исключены) — для комментария и запроса к ИИ."""
    return rb["allowed_sig"]


if st.button("Сформулировать комментарий", type="primary", icon=":material/edit_note:"):
    sig = current_signals()
    with st.spinner("Формулирую…"):
        text = make_commentary(c.summary, c.prev_summary, sig, scenario, base_rate, cfg)
    st.session_state["commentary"] = {"key": ckey, "text": text, "signals": sig}

cm = st.session_state.get("commentary")
if cm and cm["key"] == ckey:
    with st.container(border=True):
        st.write(cm["text"])
    header = (f"Комментарий к портфелю на {date_ru(c.snap.report_date)}\n"
              f"Сценарий ставки: {scenario}; базовая ставка НБК: {base_rate:.2f}%\n"
              f"Рыночные данные: {src_name or '—'}\n\n")
    st.download_button("Скачать комментарий", (header + cm["text"] + "\n").encode("utf-8"),
                       file_name=f"commentary_{c.snap.report_date:%Y%m%d}_{tag}.txt",
                       mime="text/plain", icon=":material/download:")
    with st.expander("На чем основан комментарий — таблица сигналов"):
        st.dataframe(signals_table(cm["signals"], cfg), hide_index=True, width="stretch")
        st.caption("В текст попадают первые 2–3 действия, подходящие сценарию ставки.")
elif cm:
    st.caption("Дата, сценарий или ставка изменились — нажмите «Сформулировать комментарий» еще раз.")

# ---------------------------------------------------------------- запрос для ИИ
st.subheader("Запрос для ИИ")
st.caption("Готовый текст запроса с данными портфеля, целями, лимитами и сигналами — для ChatGPT, Claude и т.п. "
           "Учтите: вставляя его во внешний сервис, вы передаете туда данные портфеля.")
if st.button("Подготовить запрос для ИИ", icon=":material/smart_toy:"):
    sig = current_signals()
    st.session_state["ai_prompt"] = {
        "key": ckey,
        "text": build_prompt(c.snap, c.summary, c.prev_snap, c.prev_summary, sig, cfg, scenario, base_rate,
                             info if universe is not None else None),
    }
ap = st.session_state.get("ai_prompt")
if ap and ap["key"] == ckey:
    st.code(ap["text"], language=None, wrap_lines=True, height=420)
    st.download_button("Скачать запрос", ap["text"].encode("utf-8"),
                       file_name=f"ai_prompt_{c.snap.report_date:%Y%m%d}_{tag}.txt",
                       mime="text/plain", icon=":material/download:", key="dl_prompt")
    st.caption(f"{len(ap['text']):,} символов; кнопка копирования — в правом верхнем углу поля.".replace(",", " "))
elif ap:
    st.caption("Дата, сценарий или ставка изменились — нажмите «Подготовить запрос для ИИ» еще раз.")

# ---------------------------------------------------------------- загрузка другого файла
st.divider()
with st.expander("Загрузить другие рыночные данные (KASE / Bloomberg)",
                 icon=":material/upload_file:", expanded=universe is None):
    up = st.file_uploader("Файл с доходностями облигаций (.xlsx, .xls, .csv)", type=["xlsx", "xls", "csv"],
                          key="market_upload")
    if up:
        data = up.getvalue()
        try:
            if up.name.lower().endswith(".csv"):
                try:
                    raw = pd.read_csv(BytesIO(data), sep=None, engine="python", encoding="utf-8-sig")
                except UnicodeDecodeError:
                    raw = pd.read_csv(BytesIO(data), sep=None, engine="python", encoding="cp1251")
                file_info = {}
            else:
                xl = pd.ExcelFile(BytesIO(data))
                sheets = xl.sheet_names
                sheet = st.selectbox("Лист с данными", sheets,
                                     index=sheets.index("universe") if "universe" in sheets else 0)
                hdr = st.number_input("Строка заголовков (1 = первая)", min_value=1, max_value=50, value=1)
                raw = xl.parse(sheet, header=int(hdr) - 1)
                file_info = M.read_info(BytesIO(data)) if "info" in sheets else {}
        except Exception as e:
            st.error(f"Не удалось прочитать файл: {e}")
            st.stop()

        raw.columns = [str(col).strip() for col in raw.columns]
        st.caption(f"Строк: {len(raw)}, колонок: {len(raw.columns)}")
        st.dataframe(raw.head(5), width="stretch", hide_index=True)

        st.markdown("**Сопоставление колонок** (* — обязательные; «Класс» можно не указывать — "
                    "он определится по правилам config.yaml)")
        guess = M.guess_mapping(list(raw.columns), M.load_saved_mapping())
        opts = ["—"] + list(raw.columns)
        mapping = {}
        grid = st.columns(5)
        for i, (f, (label, req)) in enumerate(M.FIELDS.items()):
            pick = grid[i % 5].selectbox(label + (" *" if req else ""), opts,
                                         index=opts.index(guess[f]) if f in guess else 0, key=f"map_{f}")
            if pick != "—":
                mapping[f] = pick

        u1, u2, u3 = st.columns(3)
        auto_c = auto_y = None
        try:
            cser = pd.to_numeric(raw[mapping["coupon"]].astype(str).str.replace(",", "."), errors="coerce")
            auto_c = bool(cser.median() > 1)
            yser = pd.to_numeric(raw[mapping["ytm"]].astype(str).str.replace(",", "."), errors="coerce")
            auto_y = bool(yser.median() > 1)
        except KeyError:
            pass
        c_pct = u1.checkbox("Купон указан в % (5.95, а не 0.0595)", value=auto_c if auto_c is not None else True)
        y_pct = u2.checkbox("YTM указана в % (6.15, а не 0.0615)", value=auto_y if auto_y is not None else True)
        d0 = M._parse_date(file_info.get("Дата данных")) or date.today()
        m_date = u3.date_input("Дата рыночных данных", value=d0, format="DD.MM.YYYY")
        default_src = str(file_info.get("Источник") or ("Bloomberg" if "bloomberg" in up.name.lower()
                                                        else "KASE" if "kase" in up.name.lower() else ""))
        src = st.text_input("Источник", value=default_src, placeholder="например, KASE, итоги торгов 27.11.2026")

        try:
            norm = M.normalize(raw, mapping, cfg, coupon_in_pct=c_pct, ytm_in_pct=y_pct)
        except Exception as e:
            st.error(str(e))
        else:
            bad = norm[norm["ytm"].isna() | norm["coupon"].isna() | norm["maturity"].isna()]
            st.markdown(f"**Результат:** {len(norm)} бумаг" + (f", без YTM/купона/погашения: {len(bad)}" if len(bad) else ""))
            prev = norm.rename(columns={f: M.FIELDS[f][0] for f in M.FIELDS}).head(10)
            prev["Погашение"] = pd.to_datetime(prev["Погашение"])
            st.dataframe(prev, hide_index=True, width="stretch",
                         column_config={"Погашение": st.column_config.DateColumn(format="DD.MM.YYYY")})
            new_info = {"Дата данных": m_date.strftime("%d.%m.%Y"), "Источник": src or up.name,
                        "Файл": up.name}
            b1, b2 = st.columns(2)
            if b1.button("Применить в этой сессии", type="primary", width="stretch"):
                st.session_state["market_override"] = {"df": norm, "info": new_info, "name": up.name}
                st.rerun()
            if b2.button(f"Сохранить как основной ({MAIN.relative_to(BASE)})", width="stretch"):
                backup = M.save_as_main(norm, new_info, mapping, MAIN)
                st.session_state.pop("market_override", None)
                _universe.clear()  # ui_common: кэш основного файла
                st.session_state["market_flash"] = (
                    f"Сохранено в {MAIN.relative_to(BASE)}."
                    + (f" Старый файл: {backup.relative_to(BASE)}." if backup else "")
                    + " Сопоставление колонок запомнено в market/column_map.yaml.")
                st.rerun()
