"""Ledgers -> one self-contained dashboard page (dashboard/index.html).

Same numbers as the workbook (render.row_values), plus for every month of every product row:
the price points behind it, how many independent sources they come from, a confidence level,
the formula when the number is modelled, and the announced actions, forum posts and government
index readings for that month. dashboard/template.html holds the page; this fills its data slot.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime

from openpyxl import load_workbook

from . import estimates as est_mod
from . import render as R
from .ledger import ROOT

TEMPLATE = ROOT / "dashboard" / "template.html"
SLOT = "/*TRACKER_DATA*/null"
LEVELS = ["proxy", "indirect", "thin", "moderate", "strong"]  # index = confidence score 0..4


def _gap(a: str, b: str) -> int:
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[5:]) - int(a[5:])


def _level(cc: dict, n: int, sources: int, kind: str) -> int:
    if n >= cc["strong"]["points"] and sources >= cc["strong"]["sources"]:
        return 4
    if n >= cc["moderate"]["points"] and sources >= cc["moderate"]["sources"]:
        return 3
    if n >= 1:
        return 2
    return 0 if kind == "placeholder" else 1


def build(cfg: dict, obs: list, prices: list, posts: list) -> dict:
    dc = cfg["dashboard"]
    cc, window = dc["confidence"], dc["confidence"]["window_months"]
    ec = cfg["estimates"]
    wb = load_workbook(ROOT / cfg["workbook"])
    inputs = est_mod.load_inputs()
    this_month = date.today().strftime("%Y-%m")
    evidence = cfg.get("evidence", [])
    excluded = set(ec.get("exclude_letters", []))
    ppi = {(o.products[4:], o.obs_month, o.basis): o.pct_low for o in obs if o.source_type == "ppi"}
    actions = [o for o in obs if o.basis in R.ANNOUNCED and o.tier != "C"]
    act_idx = {o.id: i for i, o in enumerate(actions)}
    price_idx = {p.id: i for i, p in enumerate(prices)}

    rows, months_all = [], []
    for sheet, sc in cfg["sheets"].items():
        ws, company = wb[sheet], sc["company"]
        months = sorted(c.value.strftime("%Y-%m") for c in ws[cfg["header_row"]]
                        if isinstance(c.value, datetime) and c.value.strftime("%Y-%m") <= this_month)
        months_all = months_all or months
        for r, row in sc["rows"].items():
            r = int(r)
            wb_anchor = ws.cell(row=r, column=ec["workbook_anchor_column"]).value
            wb_anchor = wb_anchor if isinstance(wb_anchor, (int, float)) else None
            series, est, observed, unit, values = R.row_values(cfg, prices, obs, inputs, company, row, months, wb_anchor)
            if not values:
                continue
            mine = [p for p in prices if p.product == row["product"] and company in
                    (p.applies_to.split("|") if p.company == "MARKET" and p.applies_to else [p.company])]
            refs = [i for i, e in enumerate(evidence) if e["product"] == row["product"]
                    and e["company"] in (company, "MARKET")]
            a_cfg = ec.get("anchors", {}).get(f"{company}/{row['product']}") or ec.get("anchors", {}).get(row["product"])
            cells = []
            for m in months:
                if m not in values:
                    continue
                v, actual, _ = values[m]
                kind = ("observed" if actual else "carried" if observed else
                        "placeholder" if est[m]["anchor_source"] == est_mod.PLACEHOLDER else "anchor")
                # price points valid this month: each item's latest read within the window
                latest: dict[str, object] = {}
                for p in mine:
                    if p.month <= m and _gap(p.month, m) <= window:
                        k = f"{p.item}|{p.source_name}"
                        if k not in latest or p.month > latest[k].month:
                            latest[k] = p
                pts = [[price_idx[p.id], 1 if p.month == m else 0] for p in latest.values()]
                evs = [i for i in refs if len(str(evidence[i]["date"])) == 7 and evidence[i]["quality"] != "X"
                       and str(evidence[i]["date"]) <= m and _gap(str(evidence[i]["date"]), m) <= window]
                srcs = {p.source_name for p in latest.values()} | {evidence[i]["source"] for i in evs}
                n = len(pts) + len(evs)
                how: dict = {"kind": kind}
                e = est.get(m)
                if kind == "observed":
                    o = observed[m]
                    how.update(n=o["n"], fresh=o["fresh"], price_type=o["price_type"],
                               basket=cfg["baskets"].get(o["basket"], {}).get("label", o["basket"]))
                elif kind == "carried":
                    prior = [x for x in observed if x < m]
                    m0 = max(prior) if prior else min(observed)
                    how.update(base_month=m0, base=round(observed[m0]["level"], 2),
                               index_m=round(e["value"] / e["anchor"], 4),
                               index_base=round(est[m0]["value"] / est[m0]["anchor"], 4),
                               index_from=e["anchor_month"], parts=e["parts"])
                else:
                    how.update(anchor=e["anchor"], anchor_month=e["anchor_month"], anchor_source=e["anchor_source"],
                               anchor_url=(a_cfg or {}).get("url", ""), materials_pct=round(e["materials_pct"], 2),
                               letters_pct=round(e["letters_pct"], 2), parts=e["parts"])
                cells.append({
                    "m": m, "v": round(v, 2) if v < 100 else round(v), "kind": kind,
                    "lvl": _level(cc, n, len(srcs), kind), "n": n, "s": len(srcs), "p": pts, "e": evs, "how": how,
                    "a": [act_idx[o.id] for o in actions if o.obs_month == m and o.company == company and R._applies(o, row)],
                    "c": [i for i, p in enumerate(posts) if p.month == m and p.company in (company, "MARKET")
                          and set(p.products.split("|")) & {row["product"], row["category"], "all"}],
                    "ppi": [[sid, ppi.get((sid, m, "mom")), ppi.get((sid, m, "yoy"))] for sid in row.get("ppi") or []
                            if ppi.get((sid, m, "mom")) is not None],
                })
            rows.append({"id": f"{company}|{row['product']}", "company": company, "product": row["product"],
                         "category": row["category"], "name": str(ws.cell(row=r, column=3).value),
                         "portfolio": str(ws.cell(row=r, column=4).value or ""),
                         "unit": "$K per MW" if unit == "K per MW" else f"$ {unit}",
                         "ppi": row.get("ppi") or [], "refs": refs, "cells": cells})

    # government index rebuilt from monthly % changes, first month = 100 (industry view backtest line)
    ppi_index = {}
    for sid in cfg["ppi_series"]:
        level, line = 100.0, []
        for i, m in enumerate(months_all):
            mom = ppi.get((sid, m, "mom"))
            if i and mom is None:
                break
            level = level * (1 + mom / 100) if i else 100.0
            line.append([m, round(level, 2)])
        ppi_index[sid] = line

    mat = {name: {"label": d["label"], "latest": inputs.get(name, {}).get(months_all[-1]),
                  "month": months_all[-1]} for name, d in ec["materials"].items()}
    other = [o for o in obs if o.source_type != "ppi" and o.basis not in R.ANNOUNCED]
    return {
        "title": dc["title"], "built": date.today().isoformat(), "months": months_all,
        "thresholds": cc, "levels": LEVELS, "companies": dc["company_names"], "products": dc["product_labels"],
        "platforms": dc["platforms"], "rows": rows,
        "prices": [{"month": p.month, "item": p.item, "price": p.price_usd, "size": p.size, "unit": p.unit,
                    "unit_price": p.unit_price, "type": p.price_type, "source": p.source_name, "url": p.url.replace("{n}", "1"),
                    "read": p.observed} for p in prices],
        "evidence": [{k: str(e.get(k, "")) for k in ("date", "company", "product", "figure", "basis", "quality",
                                                      "source", "quote", "url")} for e in evidence],
        "actions": [{"month": o.obs_month, "company": o.company, "pct": R._pct(o), "detail": o.basis_detail,
                     "scope": o.scope, "type": o.source_type.replace("_", " "), "source": o.source_name, "url": o.url,
                     "quote": o.quote, "verified": o.verified == "yes", "applied": o.basis == "list_increase"
                     and o.pct_low is not None and o.id not in excluded, "excluded": o.id in excluded} for o in actions],
        "posts": [{"posted": p.posted, "company": p.company, "signal": p.signal.replace("_", " "), "value": p.value,
                   "quote": p.quote, "source": p.source, "url": p.url, "verified": p.verified == "yes"} for p in posts],
        "ppi_series": {k: v for k, v in cfg["ppi_series"].items()}, "ppi_index": ppi_index,
        "ppi_through": max((o.obs_month for o in obs if o.source_type == "ppi"), default=""),
        "materials": mat, "weights": ec["weights"],
        "counts": {"prices": len(prices), "evidence": len(evidence), "actions": len(actions), "posts": len(posts),
                   "ppi": sum(1 for o in obs if o.source_type == "ppi"), "other": len(other),
                   "reddit": bool(os.environ.get("REDDIT_CLIENT_ID") and os.environ.get("REDDIT_CLIENT_SECRET"))},
    }


def write(cfg: dict, obs: list, prices: list, posts: list) -> dict:
    data = build(cfg, obs, prices, posts)
    html = TEMPLATE.read_text(encoding="utf-8")
    if SLOT not in html:
        raise RuntimeError(f"{TEMPLATE} has no {SLOT} slot")
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    out = ROOT / cfg["dashboard"]["out"]
    out.write_text(html.replace(SLOT, payload), encoding="utf-8")
    levels = [0] * 5
    for r in data["rows"]:
        for c in r["cells"]:
            levels[c["lvl"]] += 1
    return {"rows": len(data["rows"]), "cells": sum(levels), "by_level": dict(zip(LEVELS, levels)),
            "bytes": out.stat().st_size, "out": str(out.relative_to(ROOT))}
