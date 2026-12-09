"""python -m tracker <command>

  levels    read this month's $ per unit prices for the baskets in config/baskets.yaml
  quote     add a $ per unit price by hand (expert call, RFQ, forwarded quote)
  inputs    refresh copper / aluminium / steel prices that drive the estimates
  chatter   collect forum / Reddit posts about prices, quotes and lead times (needs an Anthropic key)
  notices   collect announced price actions: letters / notices / commentary (needs an Anthropic key)
  ppi       refresh BLS producer-price data (reported series, used for the Backtest sheet)
  render    write everything into the workbook
  dashboard build the interactive page (dashboard/index.html) from the same data
  refresh   levels + inputs + ppi + notices + chatter + render + dashboard  (what the scheduled job runs)
  add       append one % observation by hand
"""
from __future__ import annotations

import argparse
import os
from datetime import date, datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv
from openpyxl import load_workbook

from . import chatter, dashboard, estimates, ledger, levels, ppi, render
from .ledger import ROOT, Observation

load_dotenv(ROOT / ".env", override=True)  # override: an empty exported key must not shadow .env


def load_cfg() -> dict:
    cfg = yaml.safe_load((ROOT / "config" / "products.yaml").read_text())
    cfg.update(yaml.safe_load((ROOT / "config" / "sources.yaml").read_text()))
    cfg.update(yaml.safe_load((ROOT / "config" / "baskets.yaml").read_text()))
    cfg.update(yaml.safe_load((ROOT / "config" / "chatter.yaml").read_text()))
    cfg.update(yaml.safe_load((ROOT / "config" / "estimates.yaml").read_text()))
    cfg.update(yaml.safe_load((ROOT / "config" / "dashboard.yaml").read_text()))
    return cfg


def month_range(cfg: dict) -> tuple[str, str]:
    """First workbook month through the current month (capped at the last workbook column)."""
    wb = load_workbook(ROOT / cfg["workbook"], read_only=True)
    ws = wb[next(iter(cfg["sheets"]))]
    months = sorted(c.value.strftime("%Y-%m") for c in next(ws.iter_rows(min_row=cfg["header_row"],
                    max_row=cfg["header_row"])) if isinstance(c.value, datetime))
    return months[0], min(months[-1], date.today().strftime("%Y-%m"))


def product_keys(cfg: dict) -> list[str]:
    return sorted({r["product"] for s in cfg["sheets"].values() for r in s["rows"].values()})


def cmd_ppi(cfg, args):
    first, last = month_range(cfg)
    obs = ppi.collect(cfg, first, last)
    added, total = ledger.upsert(obs, replace_source_type="ppi")
    latest = max(o.obs_month for o in obs)
    print(f"ppi: {len(obs)} observations through {latest} (ledger now {total} rows)")


def cmd_notices(cfg, args):
    from . import notices
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        print("notices: skipped, no ANTHROPIC_API_KEY in .env or environment")
        return
    first, last = month_range(cfg)
    if args.since:
        first = max(first, args.since)
    today = date.today()
    period = {"month": today.strftime("%B"), "year": today.year, "quarter": f"Q{(today.month - 1) // 3 + 1}",
              "first": first, "last": last}
    obs = notices.collect(cfg, product_keys(cfg), (first, last), period, do_search=not args.no_search)
    added, total = ledger.upsert(obs)
    print(f"notices: {len(obs)} extracted, {added} new (ledger now {total} rows)")


def cmd_levels(cfg, args):
    first, _ = month_range(cfg)
    got = levels.collect(cfg, first, backfill=getattr(args, "backfill", False))
    added, total = levels.upsert(got)
    print(f"levels: {len(got)} prices read, {added} new (price log now {total} rows)")


def cmd_quote(cfg, args):
    size = args.size or 1.0
    p = levels.Price(month=args.month, company=args.company, applies_to="", product=args.product, basket="quote",
                     item=args.item or args.source, price_usd=args.price, size=size, unit=args.unit,
                     unit_price=round(args.price / size, 2), price_type="quote", source_name=args.source,
                     tier=args.tier, url=args.url, observed=date.today().isoformat())
    added, total = levels.upsert([p])
    print(f"quote: {'added' if added else 'replaced'} ${p.unit_price:,.2f} per {p.unit} (price log now {total} rows)")


def cmd_inputs(cfg, args):
    print(f"inputs: {estimates.collect_inputs(cfg)} monthly material prices saved")


def cmd_chatter(cfg, args):
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        print("chatter: skipped, no ANTHROPIC_API_KEY in .env or environment")
        return
    got = chatter.collect(cfg, product_keys(cfg), month_range(cfg))
    print(f"chatter: {len(got)} posts extracted (chatter log now {len(chatter.load())} rows)")


def cmd_render(cfg, args):
    stats = render.render(cfg, ledger.load(), levels.load(), chatter.load(),
                          Path(args.out) if getattr(args, "out", None) else None)
    print(f"render: {stats}")


def cmd_dashboard(cfg, args):
    print(f"dashboard: {dashboard.write(cfg, ledger.load(), levels.load(), chatter.load())}")


def cmd_refresh(cfg, args):
    cmd_levels(cfg, args)
    cmd_inputs(cfg, args)
    cmd_ppi(cfg, args)
    cmd_notices(cfg, args)
    cmd_chatter(cfg, args)
    cmd_render(cfg, args)
    cmd_dashboard(cfg, args)


def cmd_add(cfg, args):
    o = Observation(obs_month=args.month, company=args.company, products=args.products, basis=args.basis,
                    basis_detail=args.detail, pct_low=args.low, pct_high=args.high if args.high is not None else args.low,
                    scope=args.scope, source_type=args.type, source_name=args.source, tier=args.tier,
                    url=args.url, quote=args.quote, published=args.published, verified=args.verified)
    added, total = ledger.upsert([o])
    print(f"add: {'added' if added else 'already present'} {o.id} (ledger now {total} rows)")


def main() -> None:
    p = argparse.ArgumentParser(prog="tracker", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ppi")
    sub.add_parser("chatter")
    sub.add_parser("inputs")
    sub.add_parser("levels").add_argument("--backfill", action="store_true",
                                          help="also read archived monthly snapshots of pages marked wayback")
    q = sub.add_parser("quote")
    q.add_argument("--month", required=True, help="YYYY-MM"); q.add_argument("--company", required=True)
    q.add_argument("--product", required=True, help="product key from config/products.yaml")
    q.add_argument("--price", required=True, type=float, help="price in USD")
    q.add_argument("--size", type=float, help="divide price by this (e.g. 1250 for a 1,250 kVA unit); omit if already per unit")
    q.add_argument("--unit", required=True, help="kVA | kW | section | unit | ft ...")
    q.add_argument("--source", required=True); q.add_argument("--item", default="")
    q.add_argument("--tier", default="B", choices=["A", "B", "C"]); q.add_argument("--url", default="")
    for name in ("notices", "refresh"):
        s = sub.add_parser(name)
        s.add_argument("--since", help="only keep observations from this YYYY-MM onward")
        s.add_argument("--no-search", action="store_true", help="only the fixed pages, skip web search discovery")
        s.add_argument("--out", help="write the workbook to this path instead of in place")
    sub.add_parser("render").add_argument("--out")
    sub.add_parser("dashboard")
    a = sub.add_parser("add")
    a.add_argument("--month", required=True); a.add_argument("--company", required=True)
    a.add_argument("--products", required=True, help="pipe-separated product keys, or electrical|cooling|all")
    a.add_argument("--basis", required=True, choices=sorted(ledger.BASES))
    a.add_argument("--detail", required=True, help='timeframe in words, e.g. "effective 19-Dec-25"')
    a.add_argument("--low", type=float); a.add_argument("--high", type=float)
    a.add_argument("--scope", default=""); a.add_argument("--type", default="manufacturer_letter")
    a.add_argument("--source", required=True); a.add_argument("--tier", default="A", choices=["A", "B", "C"])
    a.add_argument("--url", default=""); a.add_argument("--quote", default="")
    a.add_argument("--published", default=""); a.add_argument("--verified", default="yes", choices=["yes", "no"])
    args = p.parse_args()
    {"chatter": cmd_chatter, "inputs": cmd_inputs, "levels": cmd_levels, "quote": cmd_quote, "ppi": cmd_ppi, "notices": cmd_notices, "render": cmd_render, "dashboard": cmd_dashboard, "refresh": cmd_refresh, "add": cmd_add}[args.cmd](load_cfg(), args)


if __name__ == "__main__":
    main()
