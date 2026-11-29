"""Комментарий инвестиционного аналитика по портфелю: 5–7 предложений на русском.

Режим задается в config.yaml → commentary_mode:
  "template" — текст собирается здесь по шаблонам, без внешних сервисов (по умолчанию);
  "api"      — текст пишет Claude API на основе тех же фактов и шаблонного черновика
               (нужны пакет anthropic и ключ ANTHROPIC_API_KEY). При любой ошибке — снова шаблоны.

Формулировки выбираются по ситуации (рост/снижение, число отклонений, есть ли нарушения),
а среди подходящих — детерминированно по дате и сценарию: один и тот же отчет дает один и тот же
текст, разные даты и сценарии звучат по-разному.
"""
from __future__ import annotations

import json
import logging
import random
from decimal import ROUND_HALF_UP, Decimal

import pandas as pd

from portfolio_core import date_ru, load_config
from signals import KZT, NAME, SHARE, Signals, _row, reinvest_target, top_actions

log = logging.getLogger(__name__)
MINUS = "−"


# ---------------------------------------------------------------- форматирование
def _n(x: float, d: int = 0) -> str:
    """Разряды через пробел, запятая, округление «половина вверх» (6.85 -> 6,9, а не 6,8)."""
    q = Decimal(repr(abs(float(x)))).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)
    s = f"{q:,.{d}f}".replace(",", " ").replace(".", ",")
    return (MINUS if x < 0 and q != 0 else "") + s


def money(kzt: float, signed: bool = False) -> str:
    """1.5e10 -> «15 000 млн тенге»; меньше миллиона — в тыс тенге."""
    v = kzt / 1e6
    s = f"{_n(v)} млн тенге" if abs(v) >= 1 else f"{_n(kzt / 1e3)} тыс тенге"
    return ("+" + s if signed and kzt > 0 else s) if signed else s.lstrip(MINUS)


def pct(x: float, signed: bool = False) -> str:
    """Проценты с одним знаком: 77.12 -> «77,1%»."""
    s = _n(x, 1) + "%"
    return ("+" + s) if signed and round(x, 1) > 0 else s


def pp(x: float, signed: bool = False) -> str:
    if _n(abs(x), 1) == "0,0":
        return "менее 0,1 п.п."
    s = _n(x, 1) + " п.п."
    return ("+" + s) if signed and x > 0 else s.lstrip(MINUS) if not signed else s


def years(x: float | None) -> str:
    return "—" if x is None or pd.isna(x) else f"{_n(x, 1)} года"


def rate(x: float) -> str:
    """Базовая ставка — как объявлена: 15.75 -> «15,75%», 16.0 -> «16%»."""
    return f"{x:.2f}".rstrip("0").rstrip(".").replace(".", ",") + "%"


def range_pct(lo: float, hi: float) -> str:
    return f"{_n(lo, 1)}–{_n(hi, 1)}%"


def _short_rating(t: str) -> str:
    t = str(t or "").strip()
    return t.split(" - ")[-1] if t else "без рейтинга"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]}, а также {items[1]}"
    return "; ".join(items[:-1]) + f"; а также {items[-1]}"


def _plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    return few if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else many


class _Pick:
    """Детерминированный выбор формулировки: зависит от даты, сценария и блока."""

    def __init__(self, seed: str):
        self.seed = seed

    def __call__(self, block: str, variants: list[str]) -> str:
        return random.Random(f"{self.seed}|{block}").choice(variants)


# ---------------------------------------------------------------- блоки
def _results(s_today, s_prev, sig: Signals, pick) -> str | None:
    if s_prev is None or sig.prev_date is None:
        return None
    net = (_row(s_today, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0) * 1000
    prev = (_row(s_prev, "ИТОГО ЧИСТЫЕ АКТИВЫ") or 0) * 1000
    d = net - prev
    dp = d / prev * 100 if prev else 0
    f = {"d": date_ru(sig.report_date), "pd": f"{sig.prev_date:%d.%m.%Y}", "net": money(net),
         "ad": money(abs(d)), "ap": pct(abs(dp)), "sd": money(d, signed=True), "sp": pct(dp, signed=True)}
    if abs(dp) < 0.05:
        v = ["По состоянию на {d} чистые активы портфеля составили {net} и практически не изменились "
             "к {pd} ({sd}, {sp}).",
             "Чистые активы на {d} — {net}; изменение к {pd} несущественно: {sd} ({sp})."]
    elif d > 0:
        v = ["По состоянию на {d} чистые активы портфеля составили {net}, увеличившись к {pd} на {ad} ({ap}).",
             "На {d} чистые активы выросли на {ad} ({ap}) и достигли {net}.",
             "Чистые активы на {d} — {net}, что на {ad} ({ap}) выше уровня {pd}."]
    else:
        v = ["По состоянию на {d} чистые активы портфеля составили {net}, снизившись к {pd} на {ad} ({ap}).",
             "На {d} чистые активы сократились на {ad} ({ap}) — до {net}.",
             "Чистые активы на {d} — {net}, что на {ad} ({ap}) ниже уровня {pd}."]
    return pick("results", v).format(**f)


def _structure(s_today, sig: Signals, pick, with_date: bool) -> str:
    b = (_row(s_today, "Портфель облигаций", SHARE) or 0) * 100
    e = (_row(s_today, "Портфель акций", SHARE) or 0) * 100
    y = (_row(s_today, "Портфель облигаций", "Доходность до погашения") or 0) * 100
    f = {"b": pct(b), "e": pct(e), "y": pct(y), "dur": years(sig.avg_bond_duration)}
    v = ["облигации формируют {b} активов, акции — {e}; средневзвешенная доходность облигаций составляет {y} "
         "при дюрации {dur}.",
         "доля облигаций составляет {b}, акций — {e}; средневзвешенная YTM облигаций — {y}, дюрация — {dur}."]
    if b > 50:
        v.append("в структуре портфеля доминируют облигации ({b}), на акции приходится {e}; облигационная часть "
                 "обеспечивает доходность к погашению {y} при дюрации {dur}.")
    text = pick("structure", v).format(**f)
    return ("По состоянию на " + date_ru(sig.report_date) + " " + text) if with_date else _cap(text)


def _biggest_change(s_today, s_prev, pick) -> str | None:
    if s_prev is None:
        return None
    rows = s_today[s_today["kind"].isin(["item", "item_italic"])
                   & ~s_today[NAME].str.contains("бязательств", case=False)]
    best, name = 0.0, None
    for n in rows[NAME]:
        a, b = (_row(s_prev, n, SHARE) or 0) * 100, (_row(s_today, n, SHARE) or 0) * 100
        if name is None or abs(b - a) > abs(best):
            best, name, fa, fb = b - a, n, a, b
    if name is None:
        return None
    f = {"n": name, "pp": pp(best), "spp": pp(best, signed=True), "a": pct(fa), "b": pct(fb),
         "verb": "выросла" if best > 0 else "снизилась"}
    if abs(best) < 0.05:
        v = ["Структура за период существенно не изменилась: наибольший сдвиг доли — у строки «{n}» ({pp}).",
             "Существенных изменений в структуре нет — максимальное изменение доли («{n}») составило {pp}."]
    else:
        v = ["Сильнее всего изменилась доля строки «{n}»: {a} → {b} ({spp}).",
             "Наибольшее изменение структуры — по строке «{n}», доля которой {verb} с {a} до {b}."]
    return pick("change", v).format(**f)


def _deviations(sig: Signals, pick) -> str:
    devs = sig.deviations
    phrases = [f"доля «{d['name']}» составляет {pct(d['share'])} при целевом диапазоне "
               f"{range_pct(d['lo'], d['hi'])}" for d in devs[:3]]
    if len(devs) > 3:
        phrases[-1] += f" (и еще {len(devs) - 3})"
    if not devs:
        return pick("dev", ["Все строки с целевыми ориентирами находятся в пределах диапазонов.",
                            "Отклонений от целевой структуры нет: доли всех контролируемых строк в пределах "
                            "диапазонов."])
    if len(devs) == 1:
        return pick("dev", ["Вне целевого диапазона одна позиция: {p}.",
                            "Отклонение от целевой структуры: {p}."]).format(p=phrases[0])
    k = len(devs)
    return pick("dev", ["Вне целевых диапазонов находятся {k} {w}: {p}.",
                        "Отклонения от целевой структуры: {p}."]).format(
        k=k, w=_plural(k, "строка", "строки", "строк"), p="; ".join(phrases))


def _action_phrase(a: dict, scenario: str) -> str:
    if a["kind"] == "buy":
        return (f"покупку {a['code']} ({a['issuer']}, {_short_rating(a['rating'])}, YTM {pct(a['ytm'])}, "
                f"дюрация {years(a['duration'])}) на сумму до {money(a['amount'])} — спред "
                f"{pp(a['spread'], signed=True)} к средней доходности класса «{a['klass']}»")
    if a["kind"] == "replace":
        s = (f"замену {a['old_code']} (YTM {pct(a['old_ytm'])}) на {a['code']} (YTM {pct(a['ytm'])}) "
             f"в объеме до {money(a['amount'])}")
        on, nn = a.get("old_notch"), a.get("new_notch")
        if on is not None and nn is not None and nn > on:
            s += f" с понижением рейтинга с {_short_rating(a['old_rating'])} до {_short_rating(a['rating'])}"
        return s
    if a["kind"] == "reinvest":
        codes = ", ".join(a["codes"][:2]) + (" и др." if len(a["codes"]) > 2 else "")
        where = reinvest_target(a, scenario)
        return f"реинвестирование погашений ближайших {a['days']} дней на {money(a['amount'])} ({codes}) {where}"
    if a["kind"] == "repo":
        return (f"наращивание обратного РЕПО с {pct(a['share'])} до {pct(a['goal_pct'])} портфеля "
                f"(+{money(a['amount'])})")
    return ""


def _recommendations(sig: Signals, scenario: str, pick) -> str:
    top = top_actions(sig)
    if not top:
        return pick("rec", ["Новых сигналов на покупку по текущим рыночным данным нет; свободные средства "
                            "целесообразно держать в ликвидных инструментах.",
                            "По текущим рыночным данным бумаг, проходящих фильтры по доходности и рейтингу, нет — "
                            "структуру портфеля сохраняем."])
    items = [_action_phrase(a, scenario) for a in top]
    return pick("rec", ["Среди приоритетных действий выделяем {x}.",
                        "Рекомендуем рассмотреть {x}.",
                        "На ближайший период предлагаем {x}."]).format(x=_join(items))


def _rate(sig: Signals, scenario: str, base_rate: float, pick) -> str:
    f = {"br": rate(base_rate), "dur": years(sig.avg_bond_duration)}
    v = {
        "снижение": [
            "С учетом сценария снижения базовой ставки НБК (сейчас {br}) целесообразно удлинять дюрацию "
            "портфеля выше текущих {dur}, фиксируя доходности в длинных выпусках.",
            "При ожидаемом снижении базовой ставки НБК с текущих {br} целесообразно удлинять дюрацию: длинные "
            "выпуски сильнее выиграют от переоценки."],
        "рост": [
            "В сценарии роста ставки (базовая ставка НБК — {br}) целесообразно сокращать дюрацию и наращивать "
            "РЕПО, чтобы быстрее переразмещать средства по более высоким ставкам.",
            "Учитывая риск повышения базовой ставки НБК (сейчас {br}), целесообразно сокращать дюрацию и "
            "наращивать РЕПО, ограничивая отрицательную переоценку облигаций."],
        "без изменений": [
            "При неизменной базовой ставке НБК ({br}) приоритет доходности: средства целесообразно направлять "
            "в выпуски с наибольшей YTM при допустимом кредитном качестве.",
            "Базовая ставка НБК, по нашему сценарию, сохранится на уровне {br}, поэтому приоритет доходности — "
            "без существенного изменения дюрации ({dur})."],
    }[scenario]
    return pick("rate", v).format(**f)


def _risk_phrase(r: dict) -> str:
    if r["kind"] == "issuer":
        return f"доля эмитента {r['name']} — {pct(r['value'])} при лимите {pct(r['limit'])}"
    if r["kind"] == "class":
        return f"в портфеле есть строка «{r['name']}», не входящая в разрешенные классы ({pct(r['value'])})"
    what = {"unrated": "доля облигаций без рейтинга", "equity": "доля акций и ETF",
            "usd": "доля активов в долларах США"}.get(r["kind"], "доля")
    s = f"{what} — {pct(r['value'])} при лимите {pct(r['limit'])}"
    if r["breach"] and r.get("deadline"):
        s += f" — пассивное нарушение, срок устранения {r['deadline']:%d.%m.%Y}"
    return s


def _risks(sig: Signals, pick) -> str:
    breaches = [_risk_phrase(r) for r in sig.risks if r["breach"]]
    near_iss = [r for r in sig.risks if not r["breach"] and r["kind"] == "issuer"]
    near_other = [_risk_phrase(r) for r in sig.risks if not r["breach"] and r["kind"] != "issuer"]
    near_txt = ""
    if near_iss:
        names = ", ".join(f"{r['name']} ({pct(r['value'])})" for r in near_iss[:3])
        near_txt = f"близко к лимиту на эмитента ({pct(near_iss[0]['limit'])}) подошли {names}"
    if near_other:
        near_txt = "; ".join([x for x in [near_txt] if x] + [f"близко к лимиту {x}" for x in near_other])
    if breaches and near_txt:
        return pick("risk", ["Зафиксированы нарушения лимитов: {b}; кроме того, {n}.",
                             "Требуют внимания нарушения лимитов ({b}); помимо этого, {n}."]).format(
            b="; ".join(breaches), n=near_txt)
    if breaches:
        return pick("risk", ["Зафиксированы нарушения лимитов: {b}.",
                             "Требуют внимания нарушения лимитов: {b}."]).format(b="; ".join(breaches))
    if near_txt:
        return pick("risk", ["Нарушений лимитов нет, однако {n}.",
                             "Лимиты соблюдаются, но {n}."]).format(n=near_txt)
    return pick("risk", ["Нарушений лимитов по эмитентам, рейтингам и валюте нет.",
                         "Лимиты по эмитентам, кредитному качеству и валютной позиции соблюдаются."])


# ---------------------------------------------------------------- сборка
def template_sentences(summary_today: pd.DataFrame, summary_prev: pd.DataFrame | None,
                       signals: Signals, rate_scenario: str, base_rate: float) -> list[str]:
    pick = _Pick(f"{signals.report_date}|{rate_scenario}")
    first = _results(summary_today, summary_prev, signals, pick)
    out = [first,
           _structure(summary_today, signals, pick, with_date=first is None),
           _biggest_change(summary_today, summary_prev, pick),
           _deviations(signals, pick),
           _recommendations(signals, rate_scenario, pick),
           _rate(signals, rate_scenario, base_rate, pick),
           _risks(signals, pick)]
    return [_cap(s).replace("п.п..", "п.п.") for s in out if s]


def _facts(summary_today, summary_prev, sig: Signals, rate_scenario, base_rate) -> dict:
    def clean(x):
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items() if k not in ("score",)}
        if isinstance(x, list):
            return [clean(v) for v in x]
        if isinstance(x, float):
            return None if pd.isna(x) else round(x, 4)
        return x if isinstance(x, (int, str, bool, type(None))) else str(x)
    rows = summary_today[[NAME, KZT, SHARE, "Доходность до погашения", "Дюрация"]].to_dict("records")
    return clean({"report_date": str(sig.report_date), "prev_date": str(sig.prev_date) if sig.prev_date else None,
                  "rate_scenario": rate_scenario, "base_rate_pct": base_rate,
                  "summary_today": rows,
                  "net_assets_prev_kzt_thousands": _row(summary_prev, "ИТОГО ЧИСТЫЕ АКТИВЫ"),
                  "deviations": sig.deviations, "actions": top_actions(sig), "risks": sig.risks})


def _api_commentary(facts: dict, draft: str, cfg: dict) -> str:
    """Режим "api": Claude переписывает черновик в стиле аналитика, не меняя чисел."""
    import anthropic  # опциональная зависимость: pip install anthropic

    api = cfg.get("commentary_api", {})
    client = anthropic.Anthropic()
    response = client.beta.messages.create(
        model=api.get("model", "claude-opus-5-5"),
        max_tokens=int(api.get("max_tokens", 2000)),
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low"},
        system=("Ты — инвестиционный аналитик управляющей компании в Казахстане. Пишешь краткий комментарий "
                "по портфелю для внутреннего отчета: 5–7 предложений, деловой русский язык, без списков и "
                "заголовков. Используй только числа из фактов и черновика, ничего не выдумывай. Числа — с "
                "пробелами между разрядами, проценты — с одним знаком после запятой."),
        messages=[{"role": "user", "content":
                   "Факты (JSON):\n" + json.dumps(facts, ensure_ascii=False) +
                   "\n\nЧерновик по шаблонам (сохрани его содержание и порядок блоков: итоги, структура, "
                   "отклонения, рекомендации, ставка, риски):\n" + draft}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude API отклонил запрос")
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    if not text:
        raise RuntimeError("Claude API вернул пустой ответ")
    return text


def make_commentary(summary_today: pd.DataFrame, summary_prev: pd.DataFrame | None, signals: Signals,
                    rate_scenario: str, base_rate: float, cfg: dict | None = None) -> str:
    """Текст комментария. Режим — cfg["commentary_mode"]: "template" (по умолчанию) или "api"."""
    cfg = cfg if cfg is not None else load_config()
    draft = " ".join(template_sentences(summary_today, summary_prev, signals, rate_scenario, base_rate))
    if cfg.get("commentary_mode", "template") == "api":
        try:
            return _api_commentary(_facts(summary_today, summary_prev, signals, rate_scenario, base_rate),
                                   draft, cfg)
        except Exception as e:  # нет пакета, ключа, сети или отказ — не ломаем страницу
            log.warning("commentary_mode=api: %s — используется шаблон", e)
    return draft
