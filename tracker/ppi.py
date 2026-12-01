"""BLS Producer Price Index collector: the hard, monthly, revisable backbone of the tracker.

Uses the public BLS API (no key: 25 requests/day, plenty for one monthly call).
Set BLS_API_KEY to raise limits. Emits a m/m and a y/y observation per series per month.
"""
from __future__ import annotations

import json
import os
import urllib.request

from .net import urlopen
from .ledger import Observation

API = "https://api.bls.gov/publicAPI/v2/timeseries/data/"


def fetch(series_ids: list[str], start_year: int, end_year: int) -> dict[str, dict[str, float]]:
    """Returns {series_id: {"YYYY-MM": index_value}}."""
    body = {"seriesid": series_ids, "startyear": str(start_year), "endyear": str(end_year)}
    if os.environ.get("BLS_API_KEY"):
        body["registrationkey"] = os.environ["BLS_API_KEY"]
    req = urllib.request.Request(API, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urlopen(req) as resp:
        data = json.load(resp)
    if data.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS API: {data.get('status')} {data.get('message')}")
    out: dict[str, dict[str, float]] = {}
    for s in data["Results"]["series"]:
        pts = {}
        for d in s["data"]:
            if d["period"].startswith("M") and d["period"] != "M13" and d["value"] not in ("-", ""):
                pts[f"{d['year']}-{d['period'][1:]}"] = float(d["value"])
        out[s["seriesID"]] = pts
    missing = [s for s in series_ids if not out.get(s)]
    if missing:
        raise RuntimeError(f"BLS returned no data for {missing}; check config/products.yaml")
    return out


def _prev(month: str, back: int) -> str:
    y, m = map(int, month.split("-"))
    idx = y * 12 + (m - 1) - back
    return f"{idx // 12}-{idx % 12 + 1:02d}"


def _label(month: str) -> str:
    names = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    y, m = month.split("-")
    return f"{names[int(m) - 1]}-{y[2:]}"


def collect(cfg: dict, first_month: str, last_month: str) -> list[Observation]:
    series_cfg = cfg["ppi_series"]
    y0, y1 = int(first_month[:4]) - 1, int(last_month[:4])
    data = fetch(list(series_cfg), y0, y1)
    obs: list[Observation] = []
    for sid, pts in data.items():
        meta = series_cfg[sid]
        for month, val in sorted(pts.items()):
            if not (first_month <= month <= last_month):
                continue
            for basis, back, words in (("mom", 1, "over prior month"), ("yoy", 12, "over prior year")):
                ref = _prev(month, back)
                if ref not in pts:
                    continue
                pct = round((val / pts[ref] - 1) * 100, 2)
                obs.append(Observation(
                    obs_month=month, company="MARKET", products=f"ppi:{sid}", basis=basis,
                    basis_detail=f"{words} ({_label(month)} vs {_label(ref)})",
                    pct_low=pct, pct_high=pct, scope=meta["title"],
                    source_type="ppi", source_name=f"BLS {meta['label']} ({sid})", tier="A",
                    url=f"https://fred.stlouisfed.org/series/{sid}",
                    quote=f"index {val} vs {pts[ref]}", verified="yes",
                ))
    return obs
