"""Сигналы для комментария аналитика: отклонения от целевых долей, действия (покупка, замена,
реинвестирование погашений, РЕПО) с суммами и нарушения лимитов. Без Streamlit.

Цели — config.yaml → targets, recommendations; лимиты — compliance (через compliance.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from market import prioritize, rating_notch
import compliance as CMP
from compliance import issuer_key, short_issuer  # noqa: F401  (используются и снаружи)
from portfolio_core import BOND_CATS, EQUITY, Snapshot

NAME, KZT, SHARE = "Код финансового инструмента", "Текущая стоимость, тыс тенге", "Доля в портфеле %"
SECURITY_CATS = EQUITY + BOND_CATS + ["Структурные ноты"]


@dataclass
class Signals:
    report_date: date
    prev_date: date | None
    dirty_kzt: float
    avg_bond_duration: float | None
    scenario: str = "без изменений"
    deviations: list[dict] = field(default_factory=list)   # вне целевых диапазонов
    actions: list[dict] = field(default_factory=list)      # отсортированы по важности
    risks: list[dict] = field(default_factory=list)        # нарушения и «близко к лимиту»


def _row(summary: pd.DataFrame | None, name: str, col: str = KZT):
    if summary is None:
        return None
    hit = summary.loc[summary[NAME] == name, col]
    return None if hit.empty or pd.isna(hit.iloc[0]) else float(hit.iloc[0])


def build_signals(snap: Snapshot, summary: pd.DataFrame, prev_snap: Snapshot | None,
                  cfg: dict, evaluated: pd.DataFrame | None, scenario: str,
                  ratings: dict[str, str] | None = None, history: list[Snapshot] | None = None) -> Signals:
    """history — более ранние выгрузки: по ним определяется дата обнаружения пассивного нарушения."""
    rc, targets = cfg.get("recommendations", {}), cfg.get("targets", {})
    lim = CMP.settings(cfg)
    dirty = (_row(summary, "ИТОГО ГРЯЗНЫЕ АКТИВЫ") or 0) * 1000
    avg_dur = _row(summary, "Портфель облигаций", "Дюрация")
    sig = Signals(snap.report_date, prev_snap.report_date if prev_snap else None, dirty, avg_dur, scenario)
    if not dirty:
        return sig
    share = lambda name: (_row(summary, name, SHARE) or 0.0) * 100            # noqa: E731

    # ---- отклонения от целевых диапазонов
    for name, (lo, hi) in targets.items():
        s = share(name)
        if s < lo or s > hi:
            gap = (lo - s if s < lo else s - hi) / 100 * dirty
            sig.deviations.append({"name": name, "share": s, "lo": lo, "hi": hi,
                                   "side": "below" if s < lo else "above", "gap_kzt": gap})
    sig.deviations.sort(key=lambda d: -d["gap_kzt"])

    # ---- экспозиции по эмитентам (для лимитов и для размера покупок)
    inst = snap.instruments.copy()
    sec = inst[inst["category"].isin(SECURITY_CATS)].copy()
    sec["ikey"] = sec["issuer"].map(issuer_key)
    by_issuer = sec.groupby("ikey")["kzt"].sum()
    exempt = {issuer_key(x) for x in lim["issuer_exempt"]}
    issuer_cap = lim["max_issuer_share"] * dirty

    # ---- действия
    actions = []
    buy_cap = rc.get("max_single_buy_pct", 2.0) / 100 * dirty
    min_spread = float(rc.get("min_spread_pp", 1.0))
    horizon = snap.report_date + timedelta(days=int(rc.get("reinvest_horizon_days", 90)))
    cands = pd.DataFrame()
    if evaluated is not None and not evaluated.empty:
        cands = prioritize(evaluated[evaluated["candidate"]], scenario, avg_dur)
    used_holdings = set()
    for _, c in cands.iterrows():
        k = c["klass"]
        ik = issuer_key(c["issuer"])
        headroom = float("inf") if ik in exempt else max(issuer_cap - by_issuer.get(ik, 0.0), 0.0)
        base = {"code": c["code"], "issuer": short_issuer(c["issuer"]), "issuer_full": c["issuer"],
                "currency": c["currency"], "klass": k, "rating": c["rating"],
                "ytm": c["ytm"], "duration": c["duration"], "spread": c["spread"],
                "priority": bool(c.get("priority", False))}
        if k in targets:
            lo, hi = targets[k]
            mid = (lo + hi) / 2
            room = (mid - share(k)) / 100 * dirty
        else:
            room = 0.01 * dirty                 # класса нет в целях — пилотная позиция 1%
        if room > 0:
            amt = min(room, buy_cap, headroom)
            if amt > 0:
                actions.append({**base, "kind": "buy", "amount": amt})
                continue
        # класс уже на цели — ищем замену внутри класса с той же валютой
        h = inst[(inst["category"] == k) & (inst["currency"] == c["currency"]) & inst["ytm"].notna()
                 & inst["maturity"].map(lambda m: m is not None and m > horizon)
                 & ~inst["code"].isin(used_holdings)]
        if h.empty:
            continue
        worst = h.loc[h["ytm"].idxmin()]
        if c["ytm"] - worst["ytm"] >= min_spread:
            used_holdings.add(worst["code"])
            old_rt = (ratings or {}).get(worst["code"], "")
            actions.append({**base, "kind": "replace", "amount": min(float(worst["kzt"]), buy_cap, headroom),
                            "old_code": worst["code"], "old_ytm": float(worst["ytm"]),
                            "old_rating": old_rt, "old_notch": rating_notch(old_rt),
                            "new_notch": rating_notch(c["rating"])})

    mat = inst[inst["category"].isin(BOND_CATS + ["Структурные ноты"])
               & inst["maturity"].map(lambda m: m is not None and snap.report_date <= m <= horizon)]
    if not mat.empty:
        top = cands.iloc[0] if not cands.empty else None
        actions.append({"kind": "reinvest", "amount": float(mat["kzt"].sum()),
                        "codes": list(mat.sort_values("kzt", ascending=False)["code"]),
                        "days": (horizon - snap.report_date).days,
                        "target_code": None if top is None else top["code"],
                        "target_priority": bool(top is not None and top.get("priority", False))})

    if scenario == "рост" and "Обратное РЕПО" in targets:
        lo, hi = targets["Обратное РЕПО"]
        goal = (lo + hi) / 2
        add = (goal - share("Обратное РЕПО")) / 100 * dirty
        if add > 0:
            actions.append({"kind": "repo", "amount": add, "goal_pct": goal, "share": share("Обратное РЕПО")})

    # Вес действия под сценарий: при росте ставки длинные покупки без приоритета (вес 0) идут в конец,
    # при снижении — РЕПО. Комментарий берет первые 2–3 действия.
    weight = {"рост": {"repo": 4, "reinvest": 3, "buy": 0, "replace": 0},
              "снижение": {"buy": 2, "replace": 2, "reinvest": 2, "repo": 0},
              "без изменений": {"buy": 2, "replace": 2, "reinvest": 2, "repo": 0}}[scenario]
    for a in actions:
        a["score"] = weight.get(a["kind"], 0) + (1 if a.get("priority") else 0)
    sig.actions = sorted(actions, key=lambda a: (-a["score"], -a["amount"]))

    # ---- лимиты: та же проверка, что на странице «Контроль лимитов»
    for r in CMP.check_portfolio(snap, cfg, ratings, history=history):
        if r.status != CMP.STATUS_OK:
            sig.risks.append({"kind": r.key, "breach": r.status == CMP.STATUS_BREACH, "name": r.obj,
                              "value": r.value * 100, "limit": r.limit * 100, "excess_kzt": r.excess_kzt,
                              "deadline": r.deadline})
    return sig


def reinvest_target(a: dict, scenario: str) -> str:
    """Куда направить погашения: в лучшую бумагу, если она подходит сценарию, иначе — по сценарию."""
    if a.get("target_code") and (scenario == "без изменений" or a.get("target_priority")):
        return f"в {a['target_code']}"
    return {"рост": "в обратное РЕПО и короткие выпуски",
            "снижение": "в длинные ГЦБ и корпоративные выпуски с дюрацией выше средней",
            "без изменений": "в выпуски с наибольшей доходностью при допустимом рейтинге"}.get(scenario, "")


def top_actions(sig: Signals, n: int = 3, min_n: int = 2) -> list[dict]:
    """Главные действия: сначала подходящие сценарию (score > 0); остальные — только чтобы набрать min_n."""
    good = [a for a in sig.actions if a["score"] > 0][:n]
    rest = [a for a in sig.actions if a["score"] <= 0]
    return good + rest[:max(min_n - len(good), 0)]
