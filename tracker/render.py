"""Ledgers -> workbook.

Yellow month cells hold the LEADING view for each product row:
  * price levels in $ per unit (public baskets and hand-entered quotes), with the change since the
    previous observation of the same items
  * announced price actions (manufacturer letters / notices) taking effect that month

Reported data (BLS producer price indices, company-reported price contribution, industry reports)
is kept out of the cells and written to the 'Backtest' sheet next to the leading series, so the
leading view can be scored against what was later reported.

Cells you type into by hand are left alone: the renderer only overwrites cells that are empty
or that it wrote itself (marked with a note starting 'pricing-tracker').
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from statistics import mean, median

from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from . import chatter as chatter_mod
from . import estimates as est_mod
from . import levels
from .ledger import COLUMNS, ROOT, Observation

MARK = "pricing-tracker"
ANNOUNCED = {"list_increase", "event"}
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _mlabel(month: str) -> str:
    return f"{MONTHS[int(month[5:]) - 1]}-{month[2:4]}"


def _signed(v: float) -> str:
    return "0%" if abs(v) < 0.05 else f"{v:+.1f}%".replace(".0%", "%")


def _pct(o: Observation) -> str:
    if o.pct_low is None:
        return "price change (% not stated)"
    if o.pct_low == o.pct_high:
        return _signed(o.pct_low)
    return f"{_signed(o.pct_low).rstrip('%')} to {_signed(o.pct_high)}"


def _applies(o: Observation, row: dict) -> bool:
    return bool(set(o.products.split("|")) & {row["product"], row["category"], "all"})


def _prev_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def _est_money(est: dict, key: str = "value") -> str:
    v = est[key]
    return f"${v:,.0f}K per MW" if est["unit"] == "K per MW" else f"${v:,.0f} {est['unit']}"


def _money(v: float) -> str:
    return f"${v:,.0f}" if v >= 100 else f"${v:,.2f}"


# ---------- leading view ----------

CARRY_MONTHS = 6  # a listed price is taken as still valid for this long if the item was not re-read


def _gap(a: str, b: str) -> int:
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[5:]) - int(a[5:])


def level_series(prices: list[levels.Price], company: str, product: str) -> dict[str, list[dict]]:
    """{month: [ {basket, level, n, fresh, unit, price_type, source, url, items, change, vs} ]} for one row.

    level  = median $ per unit across the basket, using each item's latest read within CARRY_MONTHS,
             so the level does not jump just because a different subset of items was read that month.
    change = average move of the items read this month against each item's own previous read.
    A month appears only if at least one item was actually read in it."""
    hist: dict[str, dict[str, dict[str, levels.Price]]] = defaultdict(lambda: defaultdict(dict))
    for p in prices:
        owners = p.applies_to.split("|") if p.company == "MARKET" and p.applies_to else [p.company]
        if company in owners and p.product == product:
            hist[p.basket][f"{p.item}|{p.source_name}"][p.month] = p
    out: dict[str, list[dict]] = defaultdict(list)
    for basket, items in hist.items():
        for month in sorted({m for h in items.values() for m in h}):
            current, moves, priors = [], [], []
            for h in items.values():
                past = sorted(m for m in h if m <= month and _gap(m, month) <= CARRY_MONTHS)
                if not past:
                    continue
                current.append(h[past[-1]])
                earlier = sorted(m for m in h if m < month)
                if month in h and earlier:
                    moves.append(h[month].unit_price / h[earlier[-1]].unit_price)
                    priors.append(earlier[-1])
            fresh = sum(1 for p in current if p.month == month)
            vs = None
            if priors:
                lo, hi = min(priors), max(priors)
                vs = _mlabel(lo) if lo == hi else f"{_mlabel(lo)} to {_mlabel(hi)}"
            out[month].append({
                "basket": basket, "level": median(p.unit_price for p in current), "n": len(current), "fresh": fresh,
                "unit": current[0].unit, "price_type": current[0].price_type, "source": current[0].source_name,
                "url": current[0].url,
                "items": "; ".join(f"{p.item} {_money(p.price_usd)} ({_mlabel(p.month)})" for p in current),
                "change": (mean(moves) - 1) * 100 if moves else None, "vs": vs})
    return out


def compose(month: str, company: str, row: dict, obs: list[Observation], series: dict, cfg: dict) -> tuple[str, str]:
    lines, notes = [], []
    for e in series.get(month, []):
        label = "quote" if e["basket"] == "quote" else cfg["baskets"].get(e["basket"], {}).get("label", e["basket"])
        kind = e["price_type"].replace("_", " ")
        txt = f"{_money(e['level'])} per {e['unit']}, {kind}"
        if e["change"] is not None:
            txt += f", {_signed(e['change'])} vs {e['vs']}"
        n = f"n={e['n']}" if e["fresh"] == e["n"] else f"n={e['n']}, {e['fresh']} read this month"
        who = e["source"] if e["basket"] == "quote" else f"{label}, {n}"
        lines.append(f"{txt} ({who})")
        notes.append(f"{e['source']}: {e['items']} | {e['url']}")
    announced = sorted((o for o in obs if o.obs_month == month and o.company == company and o.tier != "C"
                        and o.basis in ANNOUNCED and _applies(o, row)), key=lambda o: (o.tier, o.pct_low is None))
    has_pct = any(o.pct_low is not None for o in announced)
    seen = set()
    for o in announced:
        key = (o.pct_low, o.pct_high) if o.pct_low is not None else o.basis_detail[:18]
        if key in seen or (o.pct_low is None and has_pct):
            continue
        seen.add(key)
        flag = "" if o.verified == "yes" else " [unverified]"
        lines.append(f"Announced: {_pct(o)} {o.basis_detail} ({o.source_type.replace('_', ' ')}){flag}")
        notes.append(f"{o.source_name}: \"{o.quote}\" | scope: {o.scope} | {o.url}")
    return "\n".join(lines), "\n".join(notes)


# ---------- sheets ----------

def _table(wb, name: str, header: list[str], rows: list[list], widths: list[int]) -> None:
    if name in wb.sheetnames:
        del wb[name]
    ws = wb.create_sheet(name)
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    for r in rows:
        ws.append(r)
    ws.freeze_panes = "A2"
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def chatter_line(posts: list, month: str, company: str, row: dict) -> tuple[str, str]:
    """One cell line summarising that month's forum posts for a product row, plus the note text."""
    hits = [p for p in posts if p.month == month and p.company in (company, "MARKET")
            and set(p.products.split("|")) & {row["product"], row["category"], "all"}]
    if not hits:
        return "", ""
    counts: dict[str, int] = defaultdict(int)
    for p in hits:
        counts[p.signal] += 1
    parts = ", ".join(f"{k.replace('_', ' ')} x{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
    eg = next((p for p in hits if p.value), None)
    line = f"Chatter (n={len(hits)}): {parts}" + (f"; e.g. \"{eg.value}\" ({eg.source})" if eg else "")
    note = "\n".join(f"{p.posted} {p.source} [{p.signal}{'' if p.verified == 'yes' else ', unverified'}]: "
                     f"\"{p.quote}\" | {p.url}" for p in hits)
    return line, note


def render(cfg: dict, obs: list[Observation], prices: list[levels.Price], posts: list | None = None,
           out_path: Path | None = None) -> dict:
    posts = posts or []
    path = ROOT / cfg["workbook"]
    wb = load_workbook(path)
    stats = {"filled": 0, "kept_manual": 0, "cleared": 0}
    this_month = date.today().strftime("%Y-%m")
    inputs = est_mod.load_inputs()
    anchor_col = cfg["estimates"]["workbook_anchor_column"]
    backtest: list[list] = []
    ppi = {(o.products[4:], o.obs_month, o.basis): o.pct_low for o in obs if o.source_type == "ppi"}

    for sheet_name, sc in cfg["sheets"].items():
        ws = wb[sheet_name]
        company = sc["company"]
        month_cols = {c.value.strftime("%Y-%m"): c.column for c in ws[cfg["header_row"]]
                      if isinstance(c.value, datetime)}
        for r, row in sc["rows"].items():
            series = level_series(prices, company, row["product"])
            series = {m: [e for e in es if e["n"] >= cfg["baskets"].get(e["basket"], {}).get("min_items", 1)]
                      for m, es in series.items()}
            product_name = ws.cell(row=int(r), column=3).value
            for month, col in month_cols.items():
                cell = ws.cell(row=int(r), column=col)
                ours = cell.comment is not None and cell.comment.text.startswith(MARK)
                text, note = compose(month, company, row, obs, series, cfg)
                est = est_prev = None
                if month <= this_month:
                    wb_anchor = ws.cell(row=int(r), column=anchor_col).value
                    wb_anchor = wb_anchor if isinstance(wb_anchor, (int, float)) else None
                    est = est_mod.estimate(cfg, company, row, month, wb_anchor, inputs, obs)
                    est_prev = est_mod.estimate(cfg, company, row, _prev_month(month), wb_anchor, inputs, obs)
                if est and not series.get(month):  # no observed price this month: show the estimate
                    eline = (f"Est. {_est_money(est)} (anchor {_est_money(est, 'anchor')} {_mlabel(est['anchor_month'])}; "
                             f"materials {_signed(est['materials_pct'])}, announced {_signed(est['letters_pct'])})")
                    enote = f"ESTIMATE, not an observed price. Anchor: {est['anchor_source']}. Moves: {est['parts']}"
                    text, note = "\n".join(x for x in (eline, text) if x), "\n".join(x for x in (enote, note) if x)
                cline, cnote = chatter_line(posts, month, company, row)
                if cline:
                    text, note = "\n".join(x for x in (text, cline) if x), "\n".join(x for x in (note, cnote) if x)

                if month <= this_month:  # backtest row: leading view next to what was later reported
                    lv = series.get(month, [])
                    reported = [o for o in obs if o.obs_month == month and o.source_type != "ppi"
                                and o.basis not in ANNOUNCED and o.tier != "C"
                                and o.company in (company, "MARKET") and _applies(o, row)]
                    for sid in (row.get("ppi") or [None]):
                      backtest.append([
                        month, company, product_name,
                        "; ".join(f"{_money(e['level'])}/{e['unit']} ({e['price_type']}, n={e['n']})" for e in lv),
                        next((round(e["change"], 2) for e in lv if e["change"] is not None), None),
                        "; ".join(l[11:] for l in text.split("\n") if l.startswith("Announced: ")),
                        cline[8:] if cline else None,
                        _est_money(est) if est else None,
                        round((est["value"] / est_prev["value"] - 1) * 100, 2) if est and est_prev else None,
                        cfg["ppi_series"][sid]["label"] if sid else "no index for this product",
                        ppi.get((sid, month, "mom")), ppi.get((sid, month, "yoy")),
                        "; ".join(f"{_pct(o)} {o.basis_detail} ({o.source_name})"
                                  + ("" if o.verified == "yes" else " [unverified]") for o in reported),
                    ])

                if cell.value not in (None, "") and not ours:
                    stats["kept_manual"] += 1
                    continue
                if not text:
                    if ours:
                        cell.value, cell.comment = None, None
                        stats["cleared"] += 1
                    continue
                cell.value = text
                cell.number_format = "@"
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                cell.font = Font(size=9)
                c = Comment(f"{MARK}\n{note}"[:30000], MARK)
                c.width, c.height = 520, 160
                cell.comment = c
                ws.column_dimensions[get_column_letter(col)].width = 46
                stats["filled"] += 1

    backtest.sort(key=lambda r: (r[1], str(r[2]), r[0]))
    _table(wb, cfg.get("backtest_sheet", "Backtest"),
           ["Month", "Company", "Product", "LEADING: price level", "LEADING: level change vs prior obs, %",
            "LEADING: announced price actions", "LEADING: online chatter", "LEADING: model estimate", "LEADING: estimate % over last month", "REPORTED: BLS index used", "REPORTED: index % over last month",
            "REPORTED: index % over last year", "REPORTED: company / industry commentary"],
           backtest, [9, 9, 38, 40, 14, 50, 50, 20, 12, 22, 12, 12, 60])
    _table(wb, cfg["log_sheet"], COLUMNS,
           [[getattr(o, k) for k in COLUMNS] for o in sorted(obs, key=lambda o: (o.obs_month, o.company, o.source_type))],
           [10, 9, 28, 16, 34, 8, 8, 44, 20, 34, 5, 50, 60, 11, 8, 11, 14])
    _table(wb, cfg.get("chatter_sheet", "Chatter"), chatter_mod.COLUMNS,
           [[getattr(p, k) for k in chatter_mod.COLUMNS] for p in sorted(posts, key=lambda p: p.posted, reverse=True)],
           [9, 11, 9, 26, 20, 34, 70, 24, 60, 8, 14])
    _table(wb, cfg.get("prices_sheet", "Price log"), levels.COLUMNS,
           [[getattr(p, k) for k in levels.COLUMNS] for p in prices],
           [9, 9, 12, 24, 22, 20, 12, 8, 8, 11, 14, 44, 5, 60, 11, 14])

    wb.save(out_path or path)
    return stats
