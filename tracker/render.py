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
from openpyxl.chart import LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import chatter as chatter_mod
from . import estimates as est_mod
from . import levels
from .ledger import COLUMNS, ROOT, Observation

MARK = "pricing-tracker"
ACTUAL_FILL, EST_FILL = "C6EFCE", "FFFF00"   # green = observed price, yellow = model estimate
PLACEHOLDER_FILL = "F8CBAD"                  # orange = estimate still resting on the workbook placeholder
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


def _numfmt(unit: str, v: float) -> str:
    """Excel number format that shows the unit, so the cell itself stays a plain number."""
    if unit == "K per MW":
        return '$#,##0"K/MW"'
    return ('$#,##0.00' if v < 100 else '$#,##0') + f'"/{unit[4:]}"'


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


def row_values(cfg: dict, prices: list, obs: list[Observation], inputs: dict, company: str, row: dict,
               months: list[str], wb_anchor: float | None) -> tuple[dict, dict, dict, str, dict]:
    """One number per month for a product row, in one unit. Shared by the workbook and the dashboard.

    Returns (series, est, observed, unit, values); values[month] = (value, is_observed, how).
     - observed price where there is one
     - otherwise the nearest observed price carried by the model's index, or, for rows with no
       observed price at all, the anchor moved by the model"""
    series = level_series(prices, company, row["product"])
    series = {m: [e for e in es if e["n"] >= cfg["baskets"].get(e["basket"], {}).get("min_items", 1)]
              for m, es in series.items()}
    est = {m: est_mod.estimate(cfg, company, row, m, wb_anchor, inputs, obs) for m in months}
    factor = {m: e["value"] / e["anchor"] for m, e in est.items() if e}
    # One basket sets the row's level in every month, so the level never jumps because a different
    # source happened to be read. It is the first basket in config order with any usable month; other
    # baskets for the same row are supporting price points (shown and counted, not blended in).
    order = {b: i for i, b in enumerate(cfg["baskets"])}
    have = sorted({e["basket"] for es in series.values() for e in es}, key=lambda b: order.get(b, len(order)))
    lead = have[0] if have else None
    observed = {m: e for m in months for e in series.get(m, []) if e["basket"] == lead}
    unit = (f"per {next(iter(observed.values()))['unit']}" if observed
            else next((e["unit"] for e in est.values() if e), ""))
    values: dict[str, tuple[float, bool, str]] = {}
    for m in months:
        if m in observed:
            values[m] = (observed[m]["level"], True, "")
        elif observed:
            prior = [x for x in observed if x < m]
            m0 = max(prior) if prior else min(observed)
            if m in factor and m0 in factor:
                values[m] = (observed[m0]["level"] * factor[m] / factor[m0], False,
                             f"observed {_money(observed[m0]['level'])} {unit} in {_mlabel(m0)}, moved by the model")
        elif est.get(m):
            values[m] = (est[m]["value"], False,
                         f"anchor {_est_money(est[m], 'anchor')} in {_mlabel(est[m]['anchor_month'])} "
                         f"({est[m]['anchor_source']}), moved by the model")
    return series, est, observed, unit, values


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
        chart_rows: list[tuple[int, str, str]] = []
        months = [m for m in month_cols if m <= this_month]
        for r, row in sc["rows"].items():
            r = int(r)
            product_name = ws.cell(row=r, column=3).value
            wb_anchor = ws.cell(row=r, column=anchor_col).value
            wb_anchor = wb_anchor if isinstance(wb_anchor, (int, float)) else None
            series, est, observed, unit, values = row_values(cfg, prices, obs, inputs, company, row, months, wb_anchor)
            if values:
                chart_rows.append((r, str(product_name), "$K per MW" if unit == "K per MW" else f"$ {unit}"))

            for month, col in month_cols.items():
                cell = ws.cell(row=r, column=col)
                ours = cell.comment is not None and cell.comment.text.startswith(MARK)
                text, note = compose(month, company, row, obs, series, cfg)
                cline, cnote = chatter_line(posts, month, company, row)
                val = values.get(month)
                prev = values.get(_prev_month(month))

                if month <= this_month:  # backtest row: leading view next to what was later reported
                    lv = series.get(month, [])
                    reported = [o for o in obs if o.obs_month == month and o.source_type != "ppi"
                                and o.basis not in ANNOUNCED and o.tier != "C"
                                and o.company in (company, "MARKET") and _applies(o, row)]
                    for sid in (row.get("ppi") or [None]):
                        backtest.append([
                            month, company, product_name,
                            round(val[0], 2) if val else None, unit,
                            ("actual" if val[1] else "estimate") if val else None,
                            round((val[0] / prev[0] - 1) * 100, 2) if val and prev else None,
                            "; ".join(f"{_money(e['level'])}/{e['unit']} ({e['price_type']}, n={e['n']})" for e in lv),
                            "; ".join(l[11:] for l in text.split("\n") if l.startswith("Announced: ")),
                            cline[8:] if cline else None,
                            cfg["ppi_series"][sid]["label"] if sid else "no index for this product",
                            ppi.get((sid, month, "mom")), ppi.get((sid, month, "yoy")),
                            "; ".join(f"{_pct(o)} {o.basis_detail} ({o.source_name})"
                                      + ("" if o.verified == "yes" else " [unverified]") for o in reported),
                        ])

                if cell.value not in (None, "") and not ours:
                    stats["kept_manual"] += 1
                    continue
                if not val:
                    if ours:
                        cell.value, cell.comment = None, None
                        cell.fill = PatternFill("solid", fgColor=EST_FILL)
                        stats["cleared"] += 1
                    continue
                v, actual, how = val
                cell.value = round(v, 2) if v < 100 else round(v)
                cell.number_format = _numfmt(unit, v)
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.font = Font(size=10, bold=actual)
                placeholder = (not actual and not observed and est.get(month)
                               and est[month]["anchor_source"] == est_mod.PLACEHOLDER)
                cell.fill = PatternFill("solid", fgColor=ACTUAL_FILL if actual else
                                        PLACEHOLDER_FILL if placeholder else EST_FILL)
                head = "ACTUAL: observed price (source of truth)" if actual else f"ESTIMATE: {how}"
                moves = "" if actual or not est.get(month) else f"Model moves since anchor: {est[month]['parts']}"
                body = "\n".join(x for x in (head, moves, text, cline, note, cnote) if x)
                c = Comment(f"{MARK}\n{body}"[:30000], MARK)
                c.width, c.height = 520, 180
                cell.comment = c
                ws.column_dimensions[get_column_letter(col)].width = 15
                stats["filled"] += 1

        # legend + one trend chart per product, below the table
        if ws.cell(row=3, column=1).value in (None, "") or str(ws.cell(row=3, column=1).value).startswith("Legend:"):
            ws.cell(row=3, column=1).value = (
                "Legend: green bold = observed price (source of truth); yellow = estimate anchored on a published or "
                "observed price; orange = estimate anchored only on this sheet's $K/MW placeholder. Hover a cell for sources.")
            ws.cell(row=3, column=1).font = Font(size=9, italic=True)
        ws._charts = []
        first_col, last_col = min(month_cols.values()), month_cols[months[-1]] if months else None
        top = max(int(k) for k in sc["rows"]) + 6
        for i, (r, name, unit_label) in enumerate(chart_rows if last_col else []):
            ch = LineChart()
            ch.title = f"{name[:44]} ({unit_label})"
            ch.height, ch.width = 7.5, 15.5
            ch.legend = None
            ch.add_data(Reference(ws, min_col=first_col, max_col=last_col, min_row=r, max_row=r),
                        from_rows=True, titles_from_data=False)
            ch.set_categories(Reference(ws, min_col=first_col, max_col=last_col,
                                        min_row=cfg["header_row"], max_row=cfg["header_row"]))
            ch.x_axis.number_format = "mmm-yy"
            ch.x_axis.delete = ch.y_axis.delete = False
            ch.y_axis.number_format = "#,##0"
            ch.y_axis.scaling.min = None
            ch.series[0].marker.symbol = "circle"
            ch.series[0].marker.size = 5
            ch.series[0].smooth = False
            ws.add_chart(ch, f"{'AGM'[i % 3]}{top + (i // 3) * 17}")

    backtest.sort(key=lambda r: (r[1], str(r[2]), r[0]))
    _table(wb, cfg.get("backtest_sheet", "Backtest"),
           ["Month", "Company", "Product", "TRACKER: value", "Unit", "Actual or estimate",
            "TRACKER: % over last month", "Observed price detail", "LEADING: announced price actions",
            "LEADING: online chatter", "REPORTED: BLS index used", "REPORTED: index % over last month",
            "REPORTED: index % over last year", "REPORTED: company / industry commentary"],
           backtest, [9, 9, 38, 12, 11, 11, 12, 40, 50, 50, 22, 12, 12, 60])
    _table(wb, cfg["log_sheet"], COLUMNS,
           [[getattr(o, k) for k in COLUMNS] for o in sorted(obs, key=lambda o: (o.obs_month, o.company, o.source_type))],
           [10, 9, 28, 16, 34, 8, 8, 44, 20, 34, 5, 50, 60, 11, 8, 11, 14])
    ev_cols = ["date", "company", "product", "figure", "basis", "quality", "source", "quote", "url"]
    _table(wb, "Evidence", ev_cols, [[str(e.get(k, "")) for k in ev_cols] for e in cfg.get("evidence", [])],
           [10, 9, 14, 46, 60, 8, 30, 70, 60])
    _table(wb, cfg.get("chatter_sheet", "Chatter"), chatter_mod.COLUMNS,
           [[getattr(p, k) for k in chatter_mod.COLUMNS] for p in sorted(posts, key=lambda p: p.posted, reverse=True)],
           [9, 11, 9, 26, 20, 34, 70, 24, 60, 8, 14])
    _table(wb, cfg.get("prices_sheet", "Price log"), levels.COLUMNS,
           [[getattr(p, k) for k in levels.COLUMNS] for p in prices],
           [9, 9, 12, 24, 22, 20, 12, 8, 8, 11, 14, 44, 5, 60, 11, 14])

    wb.save(out_path or path)
    return stats
