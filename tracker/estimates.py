"""Estimated prices for rows with no observed price: an anchor level moved by input costs and by
announced price actions. See config/estimates.yaml for the formula and every assumption.

Material prices are stored in data/inputs.csv (one row per material per month).
"""
from __future__ import annotations

import csv
import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .ledger import ROOT, Observation
from .net import urlopen

INPUTS = ROOT / "data" / "inputs.csv"
PLACEHOLDER = "workbook $K/MW placeholder"


def collect_inputs(cfg: dict) -> int:
    """Monthly average of daily closes for each material, from Yahoo Finance. Rewrites data/inputs.csv."""
    rows = []
    for name, m in cfg["estimates"]["materials"].items():
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(m['symbol'])}"
               "?range=3y&interval=1d")
        res = json.load(urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})))["chart"]["result"][0]
        by_month: dict[str, list[float]] = {}
        for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
            if c is not None:
                by_month.setdefault(datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m"), []).append(c)
        if not by_month:
            raise RuntimeError(f"no price data for {name} ({m['symbol']})")
        rows += [{"month": mo, "material": name, "symbol": m["symbol"], "price": round(sum(v) / len(v), 4),
                  "days": len(v)} for mo, v in by_month.items()]
    with INPUTS.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["month", "material", "symbol", "price", "days"])
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["material"], r["month"])))
    return len(rows)


def load_inputs() -> dict[str, dict[str, float]]:
    """{material: {month: price}}"""
    out: dict[str, dict[str, float]] = {}
    if INPUTS.exists():
        with INPUTS.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out.setdefault(r["material"], {})[r["month"]] = float(r["price"])
    return out


def _applies(o: Observation, row: dict) -> bool:
    return bool(set(o.products.split("|")) & {row["product"], row["category"], "all"})


def estimate(cfg: dict, company: str, row: dict, month: str, workbook_anchor: float | None,
             inputs: dict, obs: list[Observation]) -> dict | None:
    """Returns {value, unit, anchor, anchor_month, anchor_source, materials_pct, letters_pct, parts} or None."""
    ec = cfg["estimates"]
    a = ec.get("anchors", {}).get(f"{company}/{row['product']}") or ec.get("anchors", {}).get(row["product"])
    if a:
        unit = "K per MW" if a["unit"] == "K per MW" else f"per {a['unit']}"
        anchor, a_month, source = float(a["price"]), a["month"], a["source"]
    elif workbook_anchor:
        anchor, unit, a_month, source = float(workbook_anchor), "K per MW", ec["anchor_month"], PLACEHOLDER
    else:
        return None

    parts, mat = [], 0.0
    for name, w in ec["weights"].get(row["product"], {}).items():
        series = inputs.get(name, {})
        if w and month in series and a_month in series:
            move = series[month] / series[a_month] - 1
            mat += w * move
            parts.append(f"{name} {move * 100:+.1f}% x {w:.2f}")
    if not parts:
        return None  # no material data for this month yet: do not show a flat, uninformed estimate

    lo, hi = min(a_month, month), max(a_month, month)
    sign = 1 if month >= a_month else -1
    letters, seen = 1.0, set()
    for o in obs:
        if (o.company == company and o.basis == "list_increase" and o.pct_low is not None
                and lo < o.obs_month <= hi and _applies(o, row) and o.id not in ec.get("exclude_letters", [])):
            key = (o.obs_month, o.pct_low, o.pct_high)  # the same letter can be logged from two sources
            if key in seen:
                continue
            seen.add(key)
            mid = (o.pct_low + o.pct_high) / 2 / 100 * ec.get("letter_pass_through", 1.0)
            letters *= (1 + mid) if sign > 0 else 1 / (1 + mid)
            parts.append(f"announced {mid * 100:+.1f}% ({o.obs_month})")
    return {"value": anchor * (1 + mat) * letters, "unit": unit, "anchor": anchor, "anchor_month": a_month,
            "anchor_source": source, "materials_pct": mat * 100, "letters_pct": (letters - 1) * 100,
            "parts": "; ".join(parts)}
