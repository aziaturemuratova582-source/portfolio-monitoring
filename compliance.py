"""Контроль лимитов (compliance). Без Streamlit.

Лимиты УСЛОВНЫЕ — config.yaml → compliance. В реальности устанавливаются нормативами АРРФР,
правилами фонда и инвестиционной декларацией. Все доли — от итого грязных активов.

check_portfolio(snapshot) — текущий портфель: факт, статус, пассивные нарушения со сроком устранения.
check_trades(snapshot, plan) — план сделок: структура ПОСЛЕ каждой сделки; сделка, которая создает
    превышение лимита (или усиливает уже имеющееся), — «активное нарушение, сделка запрещена».

Модель денег для плана: покупки оплачиваются из строки «Деньги»; погашения и продажи пополняют ее.
Если денег не хватает, сделка сокращается до доступной суммы. Итого грязные активы не меняются.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from portfolio_core import BOND_CATS, EQUITY, Snapshot, load_config

SECURITY_CATS = EQUITY + BOND_CATS + ["Структурные ноты"]
RATED_CATS = BOND_CATS + ["Структурные ноты"]      # для них считаем «без рейтинга»
LINE_CATS = ["Деньги", "Дебиторская Задолженность", "Депозиты", "Прочие активы (доля)"]
CASH = "Деньги"
NO_RATING_NEEDED = {"Обратное РЕПО", "Депозиты", CASH}   # для новых покупок рейтинг не проверяем
EPS = 1e-9

STATUS_OK, STATUS_NEAR, STATUS_BREACH = "OK", "близко к лимиту", "нарушение"
PASSIVE = "пассивное нарушение"
ACTIVE = "активное нарушение, сделка запрещена"


# ---------------------------------------------------------------- эмитенты
def issuer_key(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().upper()


def short_issuer(s) -> str:
    """«АО "КЖК"» -> «КЖК»; убирает организационно-правовую форму и пояснения в скобках."""
    t = re.sub(r"\(.*?\)", "", str(s or ""))
    t = re.sub(r"^(АКЦИОНЕРНОЕ ОБЩЕСТВО|ЧАСТНАЯ КОМПАНИЯ|ТОО|АО|AO|JSC)\s+", "", t.strip(), flags=re.I)
    t = re.sub(r"\s+(JSC|АО|LTD\.?|PLC|B\.V\.)$", "", t.strip(), flags=re.I)
    t = t.strip().strip('"«»').replace('""', '"').strip()
    if t.count('"') % 2:                      # «НК "ҚТЖ» после обрезки — убираем непарные кавычки
        t = t.replace('"', "")
    if t.isupper() and " " in t and len(t) > 12 and re.search("[А-ЯЁ]", t):
        t = t[0] + t[1:].lower()              # «ЕВРАЗИЙСКИЙ БАНК РАЗВИТИЯ» -> «Евразийский банк развития»
    return t.strip() or str(s)


# ---------------------------------------------------------------- настройки
def settings(cfg: dict | None = None) -> dict:
    c = dict((cfg if cfg is not None else load_config()).get("compliance", {}))
    c.setdefault("max_issuer_share", 0.10)
    c.setdefault("issuer_exempt", ["THE REPUBLIC OF KAZAKHSTAN"])
    c.setdefault("max_equity_share", 0.20)
    c.setdefault("max_usd_share", 0.30)
    c.setdefault("min_rating", "BB")
    c.setdefault("max_unrated_share", 0.40)
    c.setdefault("allowed_classes", None)        # None — не проверять
    c.setdefault("passive_breach_days", 30)
    c.setdefault("near_limit_ratio", 0.9)
    c.setdefault("attention_ratio", 0.8)     # «внимание» — от 80% лимита
    return c


def _notch(rating):
    from market import rating_notch          # market импортирует portfolio_core, не compliance
    return rating_notch(rating)


def _ratings_for(snap: Snapshot, ratings: dict | None) -> dict:
    if ratings is not None:
        return ratings
    try:
        from build_report import INPUT
        from market import read_ratings
        return read_ratings(INPUT / snap.source)
    except Exception:
        return {}


# ---------------------------------------------------------------- позиции и метрики
def positions(snap: Snapshot, ratings: dict | None = None) -> pd.DataFrame:
    """Активы портфеля построчно: бумаги, РЕПО и строки «Деньги», ДЗ, депозиты, доли.
    Сумма kzt = итого грязные активы."""
    r = _ratings_for(snap, ratings)
    inst = snap.instruments
    inst = inst[~inst["category"].str.startswith("Обязательства")]
    pos = pd.DataFrame({"code": inst["code"].astype(str), "issuer": inst["issuer"].fillna(""),
                        "category": inst["category"], "currency": inst["currency"].fillna(""),
                        "kzt": inst["kzt"].astype(float)})
    pos["rating"] = pos["code"].map(lambda x: r.get(x, ""))
    lines = [{"code": k, "issuer": "", "category": k, "currency": "", "kzt": float(v), "rating": ""}
             for k, v in snap.lines.items() if k in LINE_CATS and v]
    pos = pd.concat([pos, pd.DataFrame(lines)], ignore_index=True)
    pos["ikey"] = pos["issuer"].map(issuer_key)
    pos["notch"] = pos["rating"].map(_notch)
    return pos


@dataclass
class LimitRow:
    key: str                  # issuer | equity | usd | unrated | class
    name: str                 # название лимита
    obj: str                  # объект: эмитент, строка сводной или «портфель»
    value: float              # факт, доля 0..1
    limit: float              # лимит, доля 0..1 (для class — 0)
    status: str               # OK | близко к лимиту | нарушение
    kzt: float = 0.0          # сумма объекта, тенге
    excess_kzt: float = 0.0   # сколько нужно сократить, тенге
    kind: str = ""            # «пассивное нарушение» для нарушений портфеля
    detected: date | None = None
    deadline: date | None = None

    @property
    def usage(self) -> float:
        """Использовано лимита: факт / лимит (для запретов классов — 0 или бесконечность)."""
        if self.limit > 0:
            return self.value / self.limit
        return float("inf") if self.status == STATUS_BREACH else 0.0


def _status(value: float, limit: float, near: float) -> str:
    if value > limit + EPS:
        return STATUS_BREACH
    return STATUS_NEAR if limit > 0 and value >= near * limit - EPS else STATUS_OK


def evaluate_limits(pos: pd.DataFrame, c: dict) -> list[LimitRow]:
    """Все лимиты по позициям. Для эмитентов — строка по крупнейшему эмитенту и по каждому
    эмитенту, использовавшему от attention_ratio (80%) лимита и выше."""
    dirty = float(pos["kzt"].sum())
    if dirty <= 0:
        return []
    near = c["near_limit_ratio"]
    out = []

    sec = pos[pos["category"].isin(SECURITY_CATS)]
    exempt = {issuer_key(x) for x in c["issuer_exempt"]}
    by_iss = sec[~sec["ikey"].isin(exempt) & (sec["ikey"] != "")].groupby("ikey")["kzt"].sum()
    by_iss = by_iss.sort_values(ascending=False)
    L = c["max_issuer_share"]
    for i, (ik, v) in enumerate(by_iss.items()):
        share = v / dirty
        st = _status(share, L, near)
        watch = L > 0 and share >= c["attention_ratio"] * L - EPS
        if i == 0 or st != STATUS_OK or watch:
            out.append(LimitRow("issuer", "Доля одного эмитента", short_issuer(ik), share, L, st, v,
                                max(v - L * dirty, 0.0)))
        if not watch and i > 0:
            break

    for key, name, mask, L in [
        ("equity", "Доля акций и ETF", pos["category"].isin(EQUITY), c["max_equity_share"]),
        ("usd", "Доля активов в долларах США", pos["currency"] == "USD", c["max_usd_share"]),
        ("unrated", "Доля облигаций без рейтинга",
         pos["category"].isin(RATED_CATS) & pos["notch"].isna(), c["max_unrated_share"]),
    ]:
        v = float(pos.loc[mask, "kzt"].sum())
        out.append(LimitRow(key, name, "портфель", v / dirty, L, _status(v / dirty, L, near), v,
                            max(v - L * dirty, 0.0)))

    allowed = c.get("allowed_classes")
    if allowed:
        held = pos[pos["kzt"] > 0].groupby("category")["kzt"].sum()
        bad = held[~held.index.isin(allowed)]
        for cat, v in bad.items():
            out.append(LimitRow("class", "Разрешенные классы активов", cat, v / dirty, 0.0, STATUS_BREACH, v, v))
        if bad.empty:
            out.append(LimitRow("class", "Разрешенные классы активов", "все строки разрешены", 0.0, 0.0,
                                STATUS_OK))
    return out


def suggest_reduction(snapshot: Snapshot, row: LimitRow, ratings: dict | None = None,
                      max_items: int = 4) -> list[tuple[str, float]]:
    """Какие бумаги продать, чтобы снять нарушение: крупнейшие позиции, попадающие под лимит,
    пока сумма не покроет превышение. Возвращает [(код, сумма продажи, тенге)]."""
    pos = positions(snapshot, ratings)
    if row.key == "issuer":
        mask = (pos["issuer"].map(short_issuer) == row.obj) & pos["category"].isin(SECURITY_CATS)
    elif row.key == "equity":
        mask = pos["category"].isin(EQUITY)
    elif row.key == "usd":
        mask = pos["currency"] == "USD"
    elif row.key == "unrated":
        mask = pos["category"].isin(RATED_CATS) & pos["notch"].isna()
    elif row.key == "class":
        mask = pos["category"] == row.obj
    else:
        return []
    need, out = row.excess_kzt, []
    for _, p in pos[mask].sort_values("kzt", ascending=False).iterrows():
        if need <= 1 or len(out) >= max_items:
            break
        take = min(float(p["kzt"]), need)
        out.append((p["code"], take))
        need -= take
    return out


# ---------------------------------------------------------------- портфель
def check_portfolio(snapshot: Snapshot, cfg: dict | None = None, ratings: dict | None = None,
                    history: list[Snapshot] | None = None) -> list[LimitRow]:
    """Лимиты текущего портфеля. Нарушения — «пассивное нарушение»: дата обнаружения — первая дата
    непрерывного нарушения в history (более ранние выгрузки), иначе дата отчета; срок устранения —
    дата обнаружения + passive_breach_days."""
    c = settings(cfg)
    rows = evaluate_limits(positions(snapshot, ratings), c)
    earlier = sorted([h for h in (history or []) if h.report_date < snapshot.report_date],
                     key=lambda h: h.report_date, reverse=True)
    past = []
    for h in earlier:
        try:
            past.append((h.report_date, {(r.key, r.obj) for r in evaluate_limits(positions(h), c)
                                         if r.status == STATUS_BREACH}))
        except Exception:
            break
    for r in rows:
        if r.status != STATUS_BREACH:
            continue
        first = snapshot.report_date
        for d, breaches in past:                # идем назад, пока нарушение было
            if (r.key, r.obj) in breaches:
                first = d
            else:
                break
        r.kind, r.detected = PASSIVE, first
        r.deadline = first + timedelta(days=int(c["passive_breach_days"]))
    return rows


# ---------------------------------------------------------------- план сделок
def plan_from_signals(sig, evaluated: pd.DataFrame | None, snapshot: Snapshot) -> list[dict]:
    """План ребалансировки из действий страницы «Рекомендации» (signals.Signals.actions).
    Каждая сделка: {id, action_index, label, sell/mature (источник денег), buy (что покупаем)}."""
    from signals import reinvest_target

    info = {}
    if evaluated is not None and not evaluated.empty:
        info = {r["code"]: r for _, r in evaluated.iterrows()}
    inst = snapshot.instruments

    def buy_leg(code, amount, category=None):
        if code == "Обратное РЕПО":
            return {"code": "Обратное РЕПО", "issuer": "", "category": "Обратное РЕПО", "currency": "KZT",
                    "rating": "", "amount": amount}
        u = info.get(code)
        if u is None:
            return None
        return {"code": code, "issuer": u["issuer"], "category": category or u["klass"],
                "currency": u["currency"], "rating": u["rating"], "amount": amount}

    plan = []
    for i, a in enumerate(sig.actions):
        t = {"id": len(plan) + 1, "action_index": i, "kind": a["kind"], "amount": float(a["amount"])}
        if a["kind"] == "buy":
            t["label"] = f"Купить {a['code']}"
            t["buy"] = buy_leg(a["code"], a["amount"])
        elif a["kind"] == "replace":
            t["label"] = f"Заменить {a['old_code']} на {a['code']}"
            t["sell"] = {"code": a["old_code"], "amount": float(a["amount"])}
            t["buy"] = buy_leg(a["code"], a["amount"])
        elif a["kind"] == "reinvest":
            where = reinvest_target(a, sig.scenario)
            t["mature"] = list(a["codes"])          # погашение произойдет в любом случае
            if where.startswith("в обратное РЕПО"):
                t["label"] = "Погашения → обратное РЕПО"
                t["buy"] = buy_leg("Обратное РЕПО", a["amount"])
            elif a.get("target_code") and where == f"в {a['target_code']}":
                t["label"] = f"Погашения → {a['target_code']}"
                t["buy"] = buy_leg(a["target_code"], a["amount"])
            else:
                t["label"] = "Погашения → деньги (бумага не выбрана)"
                t["buy"] = None
        elif a["kind"] == "repo":
            t["label"] = "Нарастить обратное РЕПО"
            t["buy"] = buy_leg("Обратное РЕПО", a["amount"])
        else:
            continue
        if t.get("buy") is None and a["kind"] in ("buy", "replace"):
            t["buy"] = None
            t["error"] = "нет рыночных данных по бумаге"
        plan.append(t)
    # погашения не зависят от решения — их деньги доступны с начала плана
    plan.sort(key=lambda t: 0 if t.get("mature") else 1)
    for n, t in enumerate(plan, 1):
        t["id"] = n
    return plan


@dataclass
class TradeResult:
    rows: list[dict] = field(default_factory=list)          # по сделке: статус, причина, суммы
    before: list[LimitRow] = field(default_factory=list)    # лимиты до сделок
    after: list[LimitRow] = field(default_factory=list)     # лимиты после разрешенных сделок
    cash_before: float = 0.0
    cash_after: float = 0.0

    @property
    def allowed(self) -> list[dict]:
        return [r for r in self.rows if r["allowed"]]

    @property
    def blocked(self) -> list[dict]:
        return [r for r in self.rows if not r["allowed"]]


def _metric_map(rows: list[LimitRow]) -> dict:
    return {(r.key, r.obj): r for r in rows}


def _issuer_value(pos: pd.DataFrame, ikey: str) -> float:
    d = pos["kzt"].sum()
    return float(pos.loc[(pos["ikey"] == ikey) & pos["category"].isin(SECURITY_CATS), "kzt"].sum() / d)


def _created_breaches(before: list[LimitRow], after: list[LimitRow], pos_b, pos_a, buy) -> list[str]:
    """Превышения, которые создает или усиливает сделка."""
    mb, out = _metric_map(before), []
    for r in after:
        if r.status != STATUS_BREACH:
            continue
        prev = mb.get((r.key, r.obj))
        if r.key == "class":
            if prev is None or r.value > prev.value + EPS:
                out.append(f"строка «{r.obj}» не входит в разрешенные классы активов")
            continue
        prev_val = prev.value if prev else (_issuer_value(pos_b, issuer_key(buy["issuer"]))
                                            if r.key == "issuer" else 0.0)
        if r.value > prev_val + EPS:
            what = {"issuer": f"эмитент {r.obj}", "equity": "доля акций и ETF",
                    "usd": "доля активов в долларах США", "unrated": "доля облигаций без рейтинга"}[r.key]
            was = "" if prev_val <= r.limit + EPS else " (лимит уже нарушен — сделка усиливает нарушение)"
            out.append(f"{what}: {r.value * 100:.1f}% после сделки при лимите {r.limit * 100:.1f}%{was}"
                       .replace(".", ","))
    return out


def check_trades(snapshot: Snapshot, plan: list[dict], cfg: dict | None = None,
                 ratings: dict | None = None) -> TradeResult:
    """Последовательно применяет сделки плана и проверяет лимиты после каждой."""
    c = settings(cfg)
    min_notch = _notch(c["min_rating"])
    pos = positions(snapshot, ratings)
    res = TradeResult(before=evaluate_limits(pos, c))
    res.cash_before = float(pos.loc[pos["category"] == CASH, "kzt"].sum())
    allowed_cls = c.get("allowed_classes")

    def add_cash(p, amount):
        if (p["category"] == CASH).any():
            p.loc[p["category"] == CASH, "kzt"] += amount
            return p
        row = {"code": CASH, "issuer": "", "category": CASH, "currency": "", "kzt": amount, "rating": "",
               "ikey": "", "notch": None}
        return pd.concat([p, pd.DataFrame([row])], ignore_index=True)

    for t in plan:
        row = {"id": t["id"], "action_index": t["action_index"], "label": t["label"], "kind": t["kind"],
               "planned": t["amount"], "amount": 0.0, "allowed": True, "status": "разрешена", "reason": ""}
        # 1) погашения — происходят независимо от решения
        if t.get("mature"):
            m = pos["code"].isin(t["mature"]) & pos["category"].isin(SECURITY_CATS)
            freed = float(pos.loc[m, "kzt"].sum())
            pos = add_cash(pos[~m].copy(), freed)
        work = pos.copy()
        # 2) продажа (замена)
        if t.get("sell"):
            s = t["sell"]
            idx = work.index[work["code"] == s["code"]]
            if len(idx):
                have = float(work.loc[idx, "kzt"].sum())
                sold = min(s["amount"], have)
                work.loc[idx, "kzt"] *= (have - sold) / have if have else 0
                work = add_cash(work, sold)
        buy = t.get("buy")
        if t.get("error"):
            row.update(allowed=False, status="не исполнима", reason=t["error"])
        elif buy is None:
            row.update(status="разрешена", reason="средства остаются в деньгах до выбора бумаги",
                       amount=t["amount"])
            pos = work
        else:
            cash = float(work.loc[work["category"] == CASH, "kzt"].sum())
            amount = min(buy["amount"], max(cash, 0.0))
            reasons = []
            if buy["category"] not in NO_RATING_NEEDED and buy["category"] in RATED_CATS:
                n = _notch(buy["rating"])
                if n is None:
                    reasons.append(f"у бумаги нет кредитного рейтинга (для новых покупок нужен не ниже "
                                   f"{c['min_rating']})")
                elif n > min_notch:
                    reasons.append(f"рейтинг {buy['rating']} ниже минимального {c['min_rating']} для новых покупок")
            if allowed_cls and buy["category"] not in allowed_cls:
                reasons.append(f"строка «{buy['category']}» не входит в разрешенные классы активов")
            if amount <= 0:
                row.update(allowed=False, status="не исполнима", reason="нет свободных денег")
            elif reasons:
                row.update(allowed=False, status=ACTIVE, reason="; ".join(reasons))
            else:
                after = work.copy()
                after.loc[after["category"] == CASH, "kzt"] -= amount
                new = {"code": buy["code"], "issuer": buy["issuer"], "category": buy["category"],
                       "currency": buy["currency"], "kzt": amount, "rating": buy["rating"],
                       "ikey": issuer_key(buy["issuer"]), "notch": _notch(buy["rating"])}
                after = pd.concat([after, pd.DataFrame([new])], ignore_index=True)
                created = _created_breaches(evaluate_limits(work, c), evaluate_limits(after, c), work, after, buy)
                if created:
                    row.update(allowed=False, status=ACTIVE, reason="; ".join(created))
                else:
                    row["amount"] = amount
                    if amount < buy["amount"] - 1:
                        row["status"] = "разрешена (сокращена до свободных денег)"
                        row["reason"] = f"денег хватает на {amount / 1e6:,.0f} млн тенге".replace(",", " ")
                    pos = after
        res.rows.append(row)
    res.after = evaluate_limits(pos, c)
    res.cash_after = float(pos.loc[pos["category"] == CASH, "kzt"].sum())
    return res


def filter_signals(sig, result: TradeResult):
    """Signals только с разрешенными сделками (суммы — исполнимые). Погашения без бумаги остаются."""
    from dataclasses import replace as dc_replace
    keep = []
    by_action = {r["action_index"]: r for r in result.rows}
    for i, a in enumerate(sig.actions):
        r = by_action.get(i)
        if r is None:
            keep.append(a)
        elif r["allowed"]:
            keep.append({**a, "amount": r["amount"] or a["amount"]})
    return dc_replace(sig, actions=keep)
