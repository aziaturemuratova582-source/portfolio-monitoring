"""Telegram-бот «Аналитик портфеля».

Запуск:  python3 bot.py
Токен — в файле .env (TELEGRAM_BOT_TOKEN), см. .env.example. Расчеты — те же функции,
что у сайта и Excel-отчета: build_report.py, portfolio_core.py; рекомендации и комментарий —
market.py, signals.py, commentary.py (режим template).
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from build_report import INPUT, OUTPUT, build, load_all
from portfolio_core import build_summary, checks, date_ru, load_config, parse_file

BASE = Path(__file__).resolve().parent
MAX_FILE_MB = 20                      # Telegram отдает ботам файлы до 20 МБ

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
# httpx на уровне INFO пишет URL запроса, а в нем токен бота, — глушим
for noisy in ("httpx", "httpcore"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("portfolio_bot")

EXAMPLES = ("Можно писать обычными словами, например:\n"
            "• «лимиты сегодня», «лимиты 17.11», «нарушения вчера»\n"
            "• «рекомендации», «что купить», «рекомендации рост»\n"
            "• «сводная», «итоги 17 ноября»\n"
            "• «какие даты»")
COMMANDS = ("/summary — резюме сводной (можно с датой: /summary 17.11)\n"
            "/limits — контроль лимитов (можно с датой: /limits вчера)\n"
            "/recommend — план сделок и комментарий (сценарий: /recommend рост, /recommend снижение)\n"
            "/dates — даты, по которым есть выгрузки\n"
            "/help — список команд\n\n"
            "Пришлите файл .xls/.xlsx — построю сводную и пришлю Excel.\n\n" + EXAMPLES)
WELCOME = ("Я — Аналитик портфеля. Пришлите выгрузку портфеля (.xls/.xlsx), "
           "и я построю сводную структуру портфеля по типу активов.")
NAME, KZT, SHARE = "Код финансового инструмента", "Текущая стоимость, тыс тенге", "Доля в портфеле %"
SCENARIOS = {"снижение": "снижение", "рост": "рост", "без": "без изменений", "без изменений": "без изменений"}
TG_LIMIT = 4000                       # лимит сообщения Telegram — 4096 символов, берем с запасом
MONTHS_GEN = {m: i for i, m in enumerate(["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
                                           "августа", "сентября", "октября", "ноября", "декабря"], 1)}
# намерение -> ключевые слова (подстроки, без учета регистра); порядок важен: первое совпадение
INTENTS = [("limits", ("лимит", "нарушен", "комплаенс", "compliance")),
           ("recommend", ("рекоменд", "что купить", "что продать", "ребаланс")),
           ("dates", ("какие даты", "даты")),
           ("summary", ("сводн", "структур", "итог", "портфел"))]

_build_lock = asyncio.Lock()          # отчет пишется в один файл — не собираем два одновременно


# ---------------------------------------------------------------- форматирование
def num(x: float, d: int = 0) -> str:
    """Разряды через пробел, десятичная запятая."""
    s = f"{abs(x):,.{d}f}".replace(",", " ").replace(".", ",")
    return ("−" if x < 0 and round(abs(x), d) != 0 else "") + s


def mln(kzt_thousands: float) -> str:
    return f"{num(kzt_thousands / 1000)} млн тенге"


def pct(x: float | None, d: int = 1) -> str:
    return "—" if x is None or pd.isna(x) else f"{num(x * 100, d)}%"


def esc(s) -> str:
    return html.escape(str(s))


def _row(summary: pd.DataFrame | None, name: str, col: str = KZT):
    if summary is None:
        return None
    hit = summary.loc[summary[NAME] == name, col]
    return None if hit.empty or pd.isna(hit.iloc[0]) else float(hit.iloc[0])


# ---------------------------------------------------------------- тексты ответов
def summary_text(snaps: list, idx: int = -1) -> str:
    """Резюме по выгрузке snaps[idx] (HTML для Telegram)."""
    idx = idx % len(snaps)
    s = snaps[idx]
    sm = build_summary(s)
    prev = build_summary(snaps[idx - 1]) if idx > 0 else None
    dirty, net = _row(sm, "ИТОГО ГРЯЗНЫЕ АКТИВЫ") or 0, _row(sm, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0
    dur = _row(sm, "Портфель облигаций", "Дюрация")
    lines = [f"<b>Структура портфеля на {esc(date_ru(s.report_date))}</b>",
             f"Файл: {esc(s.source)}", "",
             f"Итого грязные активы: <b>{mln(dirty)}</b>",
             f"Итого чистые активы: <b>{mln(net)}</b>",
             f"Доля облигаций: {pct(_row(sm, 'Портфель облигаций', SHARE))}",
             f"Доля акций: {pct(_row(sm, 'Портфель акций', SHARE))}",
             f"Доходность облигаций (YTM): {pct(_row(sm, 'Портфель облигаций', 'Доходность до погашения'), 2)}",
             f"Дюрация облигаций: {num(dur, 2) + ' года' if dur is not None else '—'}"]
    if prev is not None:
        p_net = _row(prev, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0
        d = net - p_net
        sign = "+" if d > 0 else ""
        rel = f" ({sign}{num(d / p_net * 100, 1)}%)" if p_net else ""
        lines.append(f"Изменение чистых активов к {snaps[idx - 1].report_date:%d.%m.%Y}: "
                     f"{sign}{mln(d)}{rel}")
    else:
        lines.append("Изменение чистых активов: более ранней выгрузки нет")
    lines.append("")
    res = checks(s, sm)
    if not res:
        lines.append("Проверки: в выгрузке нет итоговых строк для сверки")
    for label, a, b, ok in res:
        if ok:
            lines.append(f"✅ {esc(label)}: OK")
        elif b == 0:
            lines.append(f"⚠️ {esc(label)}: итог в файле пустой — откройте и сохраните файл в Excel")
        else:
            lines.append(f"❌ {esc(label)}: расхождение — расчет {num(a / 1e6)} млн, "
                         f"в выгрузке {num(b / 1e6)} млн тенге")
    return "\n".join(lines)


def dates_text(snaps: list) -> str:
    if not snaps:
        return "В папке input/ пока нет выгрузок. Пришлите файл .xls/.xlsx."
    rows = [f"• {s.report_date:%d.%m.%Y} — {esc(s.source)}" for s in reversed(snaps)]
    text = f"<b>Даты с выгрузками ({len(snaps)}):</b>\n" + "\n".join(rows)
    used = {s.source for s in snaps}
    unused = sorted(f.name for f in INPUT.glob("*.xls*") if f.name not in used and not f.name.startswith("~$"))
    if unused:
        text += ("\n\nНе попали в отчет (дата совпадает с другим файлом или файл не разобрать): "
                 + ", ".join(esc(n) for n in unused))
    return text


def explain_error(e: Exception) -> str:
    """Понятная причина ошибки разбора выгрузки."""
    m = str(e)
    if "Worksheet named" in m or "портфель" in m and "not found" in m:
        return "в файле нет листа «портфель»"
    if "format cannot be determined" in m or "not a zip file" in m.lower() or "Unsupported format" in m:
        return "файл поврежден или это не Excel"
    if isinstance(e, StopIteration):
        return "на листе «портфель» не найдена строка «Код финансового инструмента»"
    if isinstance(e, (KeyError, ValueError)):
        return m
    return f"{type(e).__name__}: {m}"


def detect_intent(text: str) -> str | None:
    """«лимиты 17.11» -> limits; «что купить» -> recommend; ничего не подошло -> None."""
    t = (text or "").lower().replace("ё", "е")
    for intent, keys in INTENTS:
        if any(k in t for k in keys):
            return intent
    return None


def detect_scenario(text: str) -> str:
    t = (text or "").lower()
    if "снижен" in t:
        return "снижение"
    if "рост" in t or "повышен" in t:
        return "рост"
    return "без изменений"


def resolve_date(text: str, snaps: list) -> tuple[int | None, str | None]:
    """Индекс выгрузки по тексту: «сегодня»/без даты — последняя, «вчера»/«прошлый день» — предыдущая,
    «17.11», «17.11.2026», «17 ноября» — эта дата. Ошибка — (None, текст с доступными датами)."""
    t = (text or "").lower().replace("ё", "е")
    have = ", ".join(f"{s.report_date:%d.%m.%Y}" for s in snaps)
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b", t)
    m2 = re.search(r"\b(\d{1,2})\s+(" + "|".join(MONTHS_GEN) + r")(?:\s+(\d{4}))?", t)
    if m or m2:
        day, month, year = ((int(m[1]), int(m[2]), m[3]) if m else (int(m2[1]), MONTHS_GEN[m2[2]], m2[3]))
        year = None if not year else (2000 + int(year) if len(year) == 2 else int(year))
        hits = [i for i, s in enumerate(snaps) if (s.report_date.day, s.report_date.month) == (day, month)
                and (year is None or s.report_date.year == year)]
        if hits:
            return hits[-1], None
        shown = f"{day:02d}.{month:02d}" + (f".{year}" if year else "")
        return None, f"За {shown} выгрузки нет. Есть даты: {have}."
    if "вчера" in t or "прошл" in t or "предыдущ" in t:
        if len(snaps) < 2:
            return None, f"Более ранней выгрузки нет. Есть даты: {have}."
        return len(snaps) - 2, None
    return len(snaps) - 1, None


def split_message(text: str, limit: int = TG_LIMIT) -> list[str]:
    """Режет длинный ответ на сообщения до limit символов по строкам (теги HTML не рвутся:
    каждая строка закрывает свои теги); слишком длинную строку — по предложениям."""
    parts, cur = [], ""
    for line in text.split("\n"):
        pieces = [line]
        if len(line) > limit:
            pieces, buf = [], ""
            for sent in re.split(r"(?<=[.;])\s+", line):
                if len(buf) + len(sent) + 1 > limit and buf:
                    pieces.append(buf)
                    buf = ""
                buf = f"{buf} {sent}".strip()
            pieces.append(buf)
        for piece in pieces:
            if len(cur) + len(piece) + 1 > limit and cur:
                parts.append(cur.rstrip("\n"))
                cur = ""
            cur += piece + "\n"
    if cur.strip():
        parts.append(cur.rstrip("\n"))
    return parts


def mln_tg(kzt: float) -> str:
    """Тенге -> «1 992 млн тг» (меньше миллиона — в тыс тг)."""
    return f"{num(kzt / 1e6)} млн тг" if abs(kzt) >= 1e6 else f"{num(kzt / 1e3)} тыс тг"


def recommend_text(snaps: list, scenario: str = "без изменений", idx: int = -1) -> str:
    """План сделок, прошедших проверку лимитов (до 7), заблокированные с причиной, комментарий."""
    try:
        import compliance as CMP
        import market as M
        import signals as S
        from commentary import make_commentary
    except ImportError as e:
        log.warning("Рекомендации недоступны: %s", e)
        return "Функция рекомендаций недоступна: нет модулей рекомендаций, лимитов или комментария."
    cfg = load_config()
    idx = idx % len(snaps)
    s, ps = snaps[idx], (snaps[idx - 1] if idx > 0 else None)
    sm, psm = build_summary(s), (build_summary(ps) if ps else None)
    base_rate = float(cfg.get("base_rate", 0.0))
    rc = cfg.get("recommendations", {})
    ev = None
    mfile = BASE / rc.get("market_file", "market/universe.xlsx")
    if mfile.exists():
        universe, info = M.load_universe(mfile, cfg)
        settle = M._parse_date(info.get("Дата данных")) or s.report_date
        ev = M.evaluate(universe, s, sm, cfg, settle, base_rate)
        src = str(info.get("Источник") or "").rstrip(". ")
        note = f"Рыночные данные: {settle:%d.%m.%Y}" + (f", {src}" if src else "")
    else:
        note = f"Рыночных данных ({mfile.relative_to(BASE)}) нет — кандидатов на покупку не ищу."
    try:
        ratings = M.read_ratings(INPUT / s.source)
    except Exception:
        ratings = {}
    sig_all = S.build_signals(s, sm, ps, cfg, ev, scenario, ratings, history=snaps[:idx])
    res = CMP.check_trades(s, CMP.plan_from_signals(sig_all, ev, s), cfg, ratings)
    sig = CMP.filter_signals(sig_all, res)

    lines = [f"<b>Рекомендации на {s.report_date:%d.%m.%Y}</b>",
             f"Сценарий ставки: {esc(scenario)}; базовая ставка НБК: {esc(num(base_rate, 2))}%",
             esc(note), "",
             f"<b>План сделок — прошли проверку лимитов ({min(len(res.allowed), 7)}):</b>"]
    if not res.allowed:
        lines.append("Сделок, прошедших проверку, нет.")
    for i, r in enumerate(res.allowed[:7], 1):
        a = sig_all.actions[r["action_index"]] if r["action_index"] < len(sig_all.actions) else {}
        details = []
        if a.get("ytm") is not None and a.get("kind") in ("buy", "replace"):
            details.append(f"YTM {num(a['ytm'], 2)}%, рейтинг {esc(a.get('rating') or '—')}, "
                           f"дюрация {num(a['duration'], 1)} года")
        if a.get("kind") == "reinvest":
            details.append("погашаются " + esc(", ".join(a.get("codes", []))))
        amount = f"{mln_tg(r['amount'])}"
        if r["amount"] < r["planned"] - 1:
            amount += f" (план {mln_tg(r['planned'])}; сокращена до свободных денег)"
        lines.append(f"{i}. <b>{esc(r['label'])}</b> — {amount}" + (f"\n   {'; '.join(details)}" if details else ""))
    if len(res.allowed) > 7:
        lines.append(f"…и еще {len(res.allowed) - 7}")
    if res.blocked:
        lines += ["", f"<b>Заблокированы / не исполнимы ({len(res.blocked)}):</b>"]
        lines += [f"• {esc(b['label'])} — {esc(b['status'])}: {esc(b['reason'])}" for b in res.blocked]
    text = make_commentary(sm, psm, sig, scenario, base_rate, {**cfg, "commentary_mode": "template"})
    lines += ["", "<b>Комментарий аналитика:</b>", esc(text),
              "", "<i>Рекомендации носят информационный характер. Лимиты условные; решение принимает "
                  "управляющий.</i>"]
    return "\n".join(lines)


def _limit_label(r) -> str:
    if r.key == "issuer":
        return f"Эмитент {esc(r.obj)}"
    if r.key == "class":
        return f"Разрешенные классы: «{esc(r.obj)}»"
    return esc(r.name)


def limits_text(snaps: list, idx: int = -1) -> str:
    """Отчет по лимитам: 🔴 нарушения → 🟠 близко → 🟡 внимание → 🟢 в норме → «Что сделать»."""
    try:
        import compliance as CMP
    except ImportError:
        return "Контроль лимитов недоступен: нет модуля compliance.py."
    idx = idx % len(snaps)
    s = snaps[idx]
    cfg = load_config()
    c = CMP.settings(cfg)
    rows = CMP.check_portfolio(s, cfg, history=snaps[:idx])
    dirty = float(CMP.positions(s)["kzt"].sum())
    breach = [r for r in rows if r.status == CMP.STATUS_BREACH]
    near = [r for r in rows if r.status == CMP.STATUS_NEAR]
    watch = [r for r in rows if r.status == CMP.STATUS_OK and r.limit > 0 and r.usage >= c["attention_ratio"]]
    normal = len(rows) - len(breach) - len(near) - len(watch)
    p1 = lambda x: num(x * 100, 1) + "%"      # noqa: E731

    out = [f"<b>Контроль лимитов на {s.report_date:%d.%m.%Y}</b>", ""]
    if breach:
        out.append("🔴 <b>НАРУШЕНИЯ</b>")
        for i, r in enumerate(breach, 1):
            if r.key == "class":
                fact = f"строка «{esc(r.obj)}» не входит в разрешенные классы: {mln_tg(r.kzt)} ({p1(r.value)})"
            else:
                fact = (f"факт {p1(r.value)} при лимите {p1(r.limit)} — превышение "
                        f"{num((r.value - r.limit) * 100, 1)} п.п. ({mln_tg(r.excess_kzt)})")
            left = (r.deadline - s.report_date).days if r.deadline else None
            kind = (f"Тип: {r.kind or 'пассивное нарушение'}"
                    + (f", обнаружено {r.detected:%d.%m.%Y}" if r.detected else "")
                    + (f"; срок устранения {r.deadline:%d.%m.%Y} (осталось {left} дн.)" if r.deadline else ""))
            out.append(f"{i}. <b>{_limit_label(r)}</b>\n   {fact}\n   {kind}")
    else:
        out.append("Нарушений нет ✅")
    if near:
        out += ["", "🟠 <b>БЛИЗКО К ЛИМИТУ</b>"]
        for r in near:
            out.append(f"• <b>{_limit_label(r)}</b>: факт {p1(r.value)} при лимите {p1(r.limit)} "
                       f"(использовано {num(r.usage * 100)}%), запас {mln_tg(max(r.limit * dirty - r.kzt, 0))}")
    if watch:
        out += ["", "🟡 <b>ВНИМАНИЕ</b>"]
        out += [f"• {_limit_label(r)}: {p1(r.value)} из {p1(r.limit)} ({num(r.usage * 100)}% лимита)" for r in watch]
    out += ["", f"🟢 В норме: {normal} {_plural(normal, 'лимит', 'лимита', 'лимитов')}"]

    todo = []
    what = {"issuer": lambda r: f"позицию в эмитенте {esc(r.obj)}", "equity": lambda r: "акции и ETF",
            "usd": lambda r: "активы в долларах США", "unrated": lambda r: "облигации без рейтинга",
            "class": lambda r: f"позиции в строке «{esc(r.obj)}»"}
    for r in breach:
        sells = CMP.suggest_reduction(s, r)
        sell_txt = ", ".join(f"{esc(code)} ({mln_tg(a)})" for code, a in sells)
        line = f"• Сократить {what[r.key](r)} на {mln_tg(r.excess_kzt)}"
        line += f": продать бумаги {sell_txt}" if sell_txt else ""
        if r.key == "unrated":
            line += f"; новые облигации без рейтинга не покупать (мин. рейтинг для покупок — {esc(c['min_rating'])})"
        if r.deadline:
            line += f" — до {r.deadline:%d.%m.%Y}"
        todo.append(line)
    for r in near:
        room = mln_tg(max(r.limit * dirty - r.kzt, 0))
        todo.append(f"• Не наращивать {what[r.key](r)}, запас {room}")
    if todo:
        out += ["", "<b>Что сделать</b>"] + todo
    out += ["", "<i>Лимиты условные; решение принимает управляющий</i>"]
    return "\n".join(out)


def _plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    return few if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else many


# ---------------------------------------------------------------- работа с файлами
def _safe_name(name: str) -> str:
    """Только имя файла, без путей; запрещенные символы — в «_»."""
    n = Path(name or "portfolio.xlsx").name
    n = "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in n).strip() or "portfolio.xlsx"
    return n if not n.startswith(".") else "_" + n


def process_upload(tmp_path: Path, filename: str) -> tuple[Path, list, int, str]:
    """Проверяет файл, кладет его в input/, пересобирает отчет. Возвращает
    (путь к Excel, снимки, индекс даты загруженного файла, предупреждение)."""
    snap = parse_file(tmp_path, load_config())        # бросит исключение, если файл не разобрать
    INPUT.mkdir(exist_ok=True)
    dest = INPUT / filename
    shutil.move(str(tmp_path), dest)
    snaps = load_all()
    dates = [x.report_date for x in snaps]
    idx = dates.index(snap.report_date)
    warn = ""
    if snaps[idx].source != filename:
        warn = (f"⚠️ За {snap.report_date:%d.%m.%Y} в input/ есть другой файл ({snaps[idx].source}); "
                "в отчете используется он — при одинаковой дате берется последний по имени.")
    return build(snaps), snaps, idx, warn


# ---------------------------------------------------------------- обработчики
def _allowed(update: Update) -> bool:
    ids = {x.strip() for x in os.getenv("ALLOWED_USER_IDS", "").split(",") if x.strip()}
    return not ids or (update.effective_user is not None and str(update.effective_user.id) in ids)


async def _deny(update: Update) -> None:
    uid = update.effective_user.id if update.effective_user else "?"
    log.warning("Отказ в доступе пользователю %s", uid)
    await update.effective_message.reply_text(
        f"Доступ к боту ограничен. Ваш Telegram ID: {uid} — передайте его администратору.")


async def _snaps():
    return await asyncio.to_thread(load_all)


async def send_long(update: Update, text: str) -> None:
    for part in split_message(text):
        await update.effective_message.reply_text(part, parse_mode=ParseMode.HTML)


async def answer(update: Update, intent: str, text: str) -> None:
    """Общий ответ для команд и обычных сообщений: intent + дата/сценарий из текста."""
    snaps = await _snaps()
    if not snaps:
        return await send_long(update, dates_text(snaps))
    if intent == "dates":
        return await send_long(update, dates_text(snaps))
    idx, err = resolve_date(text, snaps)
    if err:
        return await update.effective_message.reply_text(err)
    if intent == "limits":
        body = await asyncio.to_thread(limits_text, snaps, idx)
    elif intent == "recommend":
        await update.effective_message.reply_text("Считаю план сделок…")
        body = await asyncio.to_thread(recommend_text, snaps, detect_scenario(text), idx)
    else:
        body = await asyncio.to_thread(summary_text, snaps, idx)
    await send_long(update, body)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return await _deny(update)
    await update.effective_message.reply_text(f"{WELCOME}\n\nКоманды:\n{COMMANDS}")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return await _deny(update)
    await update.effective_message.reply_text(f"Команды:\n{COMMANDS}")


def _cmd(intent: str):
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _allowed(update):
            return await _deny(update)
        await answer(update, intent, " ".join(context.args or []))
    return handler


cmd_summary, cmd_limits, cmd_recommend, cmd_dates = (_cmd("summary"), _cmd("limits"),
                                                     _cmd("recommend"), _cmd("dates"))


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обычное сообщение без команды: намерение — по ключевым словам."""
    if not _allowed(update):
        return await _deny(update)
    text = update.effective_message.text or ""
    intent = detect_intent(text)
    log.info("Текстовый запрос, намерение: %s", intent)
    if intent is None:
        return await update.effective_message.reply_text(
            "Не понял запрос. " + EXAMPLES + "\n\nИли пришлите выгрузку .xls/.xlsx. Все команды — /help.")
    await answer(update, intent, text)


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return await _deny(update)
    msg = update.effective_message
    doc = msg.document
    name = _safe_name(doc.file_name)
    if not name.lower().endswith((".xls", ".xlsx")):
        return await msg.reply_text("Пришлите выгрузку портфеля в формате .xls или .xlsx.")
    if doc.file_size and doc.file_size > MAX_FILE_MB * 1024 * 1024:
        return await msg.reply_text(f"Файл больше {MAX_FILE_MB} МБ — Telegram не дает боту его скачать.")
    await msg.reply_text(f"Получил {name}, разбираю…")
    tmpdir = Path(tempfile.mkdtemp(prefix="portfolio_bot_"))
    tmp = tmpdir / name
    try:
        tg_file = await doc.get_file()
        await tg_file.download_to_drive(custom_path=tmp)
        async with _build_lock:
            path, snaps, idx, warn = await asyncio.to_thread(process_upload, tmp, name)
            text = await asyncio.to_thread(summary_text, snaps, idx)
            data = path.read_bytes()
        await msg.reply_text(text, parse_mode=ParseMode.HTML)
        if warn:
            await msg.reply_text(warn)
        await msg.reply_document(document=data, filename=OUTPUT.name,
                                 caption=f"Сводная по {len(snaps)} датам")
        log.info("Обработан файл %s (дата %s)", name, snaps[idx].report_date)
    except Exception as e:  # бот не должен падать из-за одного файла
        log.warning("Не удалось обработать %s: %s: %s", name, type(e).__name__, e)
        await msg.reply_text(
            "Не получилось разобрать файл. Проверьте, что это выгрузка портфеля: лист «портфель» "
            "со строкой «Код финансового инструмента» и курсом USD.\n"
            f"Причина: {explain_error(e)}.")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update):
        return await _deny(update)
    await update.effective_message.reply_text(f"Я понимаю текст и файлы .xls/.xlsx.\n\n{EXAMPLES}")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Ошибка при обработке обновления: %s: %s", type(context.error).__name__, context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("Что-то пошло не так. Попробуйте еще раз.")
        except Exception:
            pass


def build_app(token: str) -> Application:
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("summary", cmd_summary))
    app.add_handler(CommandHandler("recommend", cmd_recommend))
    app.add_handler(CommandHandler("dates", cmd_dates))
    app.add_handler(CommandHandler("limits", cmd_limits))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(~filters.COMMAND, on_other))
    app.add_error_handler(on_error)
    return app


def main() -> None:
    load_dotenv(BASE / ".env")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Нет TELEGRAM_BOT_TOKEN: создайте файл .env по образцу .env.example")
    if not os.getenv("ALLOWED_USER_IDS", "").strip():
        log.warning("ALLOWED_USER_IDS не задан — бот отвечает любому пользователю Telegram")
    log.info("Запускаю бота…")
    build_app(token).run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
