"""Price-level collector: $ per unit from fixed baskets of publicly priced items (config/baskets.yaml),
plus hand-entered quotes. Stored in data/prices.csv, one row per item per month.

Deterministic on purpose: each price is pulled with a regex from text we fetched, so a rerun on the
same page gives the same number and nothing depends on a model reading it.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, fields
from datetime import date
from statistics import median

from .ledger import ROOT
from .net import urlopen
from .notices import UA, _Text, fetch_text

PRICES = ROOT / "data" / "prices.csv"


@dataclass
class Price:
    month: str          # YYYY-MM the price was valid / observed
    company: str        # ETN | VRT | SU FP | ABB | MARKET
    applies_to: str     # pipe-separated companies for MARKET rows, else ""
    product: str        # product key
    basket: str         # basket id, or "quote" for hand-entered
    item: str           # sku / description
    price_usd: float
    size: float         # e.g. 225 (kVA); 1 when the price is already per unit
    unit: str           # kVA | kW | unit | section | ft ...
    unit_price: float   # price_usd / size
    price_type: str     # contract_list | dealer_ask | bid_award | quote
    source_name: str
    tier: str
    url: str
    observed: str       # YYYY-MM-DD the page/document was read or dated
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            key = f"{self.month}|{self.company}|{self.product}|{self.basket}|{self.item}|{self.source_name}"
            self.id = hashlib.sha1(key.encode()).hexdigest()[:12]


COLUMNS = [f.name for f in fields(Price)]


def load() -> list[Price]:
    if not PRICES.exists():
        return []
    with PRICES.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in ("price_usd", "size", "unit_price"):
            r[k] = float(r[k])
    return [Price(**r) for r in rows]


def upsert(new: list[Price]) -> tuple[int, int]:
    """One price per item per month: a later read in the same month replaces the earlier one."""
    by_id = {p.id: p for p in load()}
    before = len(by_id)
    for p in new:
        by_id[p.id] = p
    rows = sorted(by_id.values(), key=lambda p: (p.month, p.company, p.product, p.basket, p.item))
    with PRICES.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(asdict(p) for p in rows)
    return len(by_id) - before, len(by_id)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _price(text: str, pattern: str, sku: str) -> float | None:
    m = re.search(pattern.replace("{sku}", re.escape(sku)), _flat(text))
    return float(m.group(1).replace(",", "")) if m else None


def _wayback(url: str, first_month: str) -> list[tuple[str, str]]:
    """Archived copies of a page, one per month: [(YYYY-MM, html text)]."""
    bare = re.sub(r"^https?://(www\.)?", "", url)
    cdx = (f"https://web.archive.org/cdx/search/cdx?url={bare}&output=json&from={first_month.replace('-', '')}"
           "&collapse=timestamp:6&filter=statuscode:200&limit=60")
    rows = json.loads(urlopen(urllib.request.Request(cdx, headers={"User-Agent": UA})).read() or b"[]")
    out = []
    for r in rows[1:]:
        ts, orig = r[1], r[2]
        html = urlopen(urllib.request.Request(f"https://web.archive.org/web/{ts}id_/{orig}",
                                              headers={"User-Agent": UA})).read().decode("utf-8", "replace")
        p = _Text()
        p.feed(html)
        out.append((f"{ts[:4]}-{ts[4:6]}", "\n".join(p.parts)))
    return out


def _paged(url: str, max_pages: int) -> str:
    """A listing spread over numbered pages ({n} in the url): read pages until one is missing."""
    parts = []
    for n in range(1, max_pages + 1):
        try:
            parts.append(fetch_text(url.replace("{n}", str(n))))
        except urllib.error.HTTPError as e:
            if e.code == 404 and parts:
                break
            raise
    return "\n".join(parts)


def collect(cfg: dict, first_month: str, backfill: bool = False) -> list[Price]:
    today = date.today()
    out: list[Price] = []
    cache: dict[str, str] = {}
    for bid, b in cfg["baskets"].items():
        for it in b["items"]:
            url, pattern = it.get("url", b.get("url")), it.get("pattern", b.get("pattern"))
            reads: list[tuple[str, str, str]] = []  # (month, observed date, text)
            try:
                if url not in cache:
                    time.sleep(0.5)  # be polite: several baskets read many pages from one dealer
                    cache[url] = _paged(url, b.get("max_pages", 40)) if "{n}" in url else fetch_text(url)
                reads.append((b.get("as_of", today.strftime("%Y-%m")),
                              f"{b['as_of']}-01" if b.get("as_of") else today.isoformat(), cache[url]))
            except Exception as e:
                print(f"  ! {bid}/{it['sku']}: {type(e).__name__}: {str(e)[:100]}")
            if backfill and b.get("wayback"):
                try:
                    reads += [(m, f"{m}-15", t) for m, t in _wayback(url, first_month)
                              if m != today.strftime("%Y-%m")]
                except Exception as e:
                    print(f"  ! {bid}/{it['sku']} archive: {type(e).__name__}: {str(e)[:100]}")
            for month, observed, text in reads:
                price = _price(text, pattern, it["sku"])
                if price is None:
                    print(f"  ! {bid}/{it['sku']} {month}: price pattern not found (page layout changed?)")
                    continue
                out.append(Price(month=month, company=b["company"], applies_to="|".join(b.get("applies_to", [])),
                                 product=b["product"], basket=bid, item=it["sku"], price_usd=price,
                                 size=float(it["size"]), unit=b["unit"], unit_price=round(price / it["size"], 2),
                                 price_type=b["price_type"], source_name=b["source"], tier=b["tier"],
                                 url=url, observed=observed))
    return out


def summarise(prices: list[Price]) -> dict[tuple[str, str, str, str], dict]:
    """{(month, company, product, basket): {level, n, unit, price_type, source, url, items}}.
    MARKET baskets are expanded to each company in applies_to."""
    groups: dict[tuple[str, str, str, str], list[Price]] = {}
    for p in prices:
        companies = p.applies_to.split("|") if p.company == "MARKET" and p.applies_to else [p.company]
        for c in companies:
            groups.setdefault((p.month, c, p.product, p.basket), []).append(p)
    out = {}
    for key, ps in groups.items():
        out[key] = {"level": median(p.unit_price for p in ps), "n": len(ps), "unit": ps[0].unit,
                    "price_type": ps[0].price_type, "source": ps[0].source_name, "url": ps[0].url,
                    "generic": ps[0].company == "MARKET",
                    "items": "; ".join(f"{p.item} ${p.price_usd:,.0f}" for p in ps)}
    return out
