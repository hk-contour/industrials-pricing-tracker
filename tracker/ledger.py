"""Append-only observation ledger (data/observations.csv). The workbook is rendered from this file."""
from __future__ import annotations

import csv
import hashlib
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "data" / "observations.csv"

BASES = {
    "mom",                 # % change vs prior month
    "yoy",                 # % change vs same month a year earlier
    "since",               # % change since a stated date (basis_detail says which)
    "list_increase",       # announced list-price change taking effect in obs_month
    "price_contribution",  # price component of reported growth for a quarter
    "event",               # price action with no % stated
}


@dataclass
class Observation:
    obs_month: str            # YYYY-MM: the workbook column this lands in
    company: str              # ETN | VRT | SU FP | ABB | MARKET (applies to every sheet)
    products: str             # pipe-separated product keys, or electrical | cooling | all
    basis: str                # one of BASES
    basis_detail: str         # the timeframe in words, e.g. "over prior month", "effective 19-Dec-25"
    pct_low: float | None     # percent, e.g. 2.0 for +2%; negative for decreases
    pct_high: float | None    # same as pct_low when a single number was given
    scope: str                # what the source says the number covers
    source_type: str          # ppi | manufacturer_letter | distributor_notice | earnings | trade_press | industry_report | forum
    source_name: str
    tier: str                 # A | B | C
    url: str
    quote: str                # verbatim supporting text (short)
    published: str = ""       # YYYY-MM-DD if known
    verified: str = "yes"     # yes = quote found in fetched source text / official API; no = unconfirmed
    collected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    id: str = ""

    def __post_init__(self) -> None:
        if self.basis not in BASES:
            raise ValueError(f"unknown basis {self.basis!r}")
        if not self.id:
            key = "|".join(str(x) for x in (self.obs_month, self.company, self.products, self.basis,
                                             self.pct_low, self.pct_high, self.source_name, self.url))
            self.id = hashlib.sha1(key.encode()).hexdigest()[:12]


COLUMNS = [f.name for f in fields(Observation)]


def _num(v: str) -> float | None:
    return float(v) if v not in ("", None) else None


def load() -> list[Observation]:
    if not LEDGER.exists():
        return []
    with LEDGER.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["pct_low"], r["pct_high"] = _num(r["pct_low"]), _num(r["pct_high"])
    return [Observation(**r) for r in rows]


def save(obs: list[Observation]) -> None:
    obs = sorted(obs, key=lambda o: (o.obs_month, o.company, o.source_type, o.products, o.id))
    LEDGER.parent.mkdir(exist_ok=True)
    with LEDGER.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for o in obs:
            row = asdict(o)
            for k in ("pct_low", "pct_high"):
                row[k] = "" if row[k] is None else row[k]
            w.writerow(row)


def upsert(new: list[Observation], replace_source_type: str | None = None) -> tuple[int, int]:
    """Merge observations by id. With replace_source_type, existing rows of that type are
    dropped first (used for PPI, which BLS revises). Returns (added, total)."""
    existing = load()
    if replace_source_type:
        existing = [o for o in existing if o.source_type != replace_source_type]
    by_id = {o.id: o for o in existing}
    before = len(by_id)
    for o in new:
        by_id.setdefault(o.id, o)
    save(list(by_id.values()))
    return len(by_id) - before, len(by_id)
