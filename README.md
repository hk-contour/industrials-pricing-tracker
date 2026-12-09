# Industrials pricing tracker

Tracks data-centre electrical and cooling product pricing for ETN, VRT, SU FP and ABB in
`workbook/Industrials pricing tracker.xlsx`, and keeps it refreshed.

The yellow month cells hold the **leading** view. Reported data sits on a separate tab so the
leading view can be scored against it.

| Where | What |
|---|---|
| Month cells | One number per month in one unit per row, e.g. `$37.35/kVA` or `$202K/MW`. **Green bold = observed price (source of truth); yellow = model estimate.** Hover for sources and how it was built. |
| Charts | One trend line per product under the table on each company tab. |
| `Backtest` tab | Per product and month: leading level, its change, announced actions, next to the BLS producer price index and company-reported pricing. |
| `Price log` tab | Every $ price behind the cells. |
| `Pricing log` tab | Every % statement (letters, notices, index readings, results commentary). |

## Leading sources

1. **Price baskets** (`config/baskets.yaml`): fixed sets of publicly priced items read each month and
   expressed in $ per unit. Prices are pulled by pattern from the fetched page, so reruns are reproducible.
   Pages marked `wayback: true` are also back-filled from archived monthly snapshots.
2. **Your own quotes**: expert calls, RFQs, forwarded quotes. This is the only source for rows with no
   public price (MV/LV switchgear line-ups, CDUs, cold plates, rear-door units).
3. **Announced price actions** (`config/sources.yaml`): manufacturer letters and distributor notices,
   published ahead of their effective date. Claude extracts them and each quote is checked against the page.

4. **Online chatter** (`config/chatter.yaml`): first-hand forum posts about prices, quotes, discounting,
   lead times and shortages. Shown as a `Chatter (n=..)` line in the cell, listed on the `Chatter` tab, and
   placed next to reported data on the `Backtest` tab. Open forums are found by search and read directly;
   Reddit is read through its own API once `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET` are in `.env`
   (free "script" app at reddit.com/prefs/apps). Run with `python -m tracker chatter`.

5. **Model estimates** (`config/estimates.yaml`): where no price was observed in a month, the cell shows
   `Est. $202K per MW (anchor $180K per MW Nov-25; materials +9.1%, announced +3%)`. The anchor is the
   workbook's own "Indicative $K/MW" column (or a per-unit reference where one is configured), moved by
   copper, aluminium and steel prices and by the company's announced list-price changes. The material
   weights are assumptions to tune against the `Backtest` tab. Replace the placeholder $K/MW values in the
   workbook with your cost-stack numbers and the estimates follow on the next render.

   Anchors backed by a published figure are listed with their source in `config/estimates.yaml`; every price
   point found is on the `Evidence` tab. Orange cells are estimates still resting on a placeholder.

Reported series used only for the backtest: BLS producer price indices and company results commentary.

## Run it

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                       # ANTHROPIC_API_KEY, for the notices step only
.venv/bin/python -m tracker refresh        # levels + ppi + notices + render
.venv/bin/python -m tracker levels --backfill   # baskets, plus archived history
.venv/bin/python -m tracker render
```

Add a quote by hand (lands in the cell as `$137,037 per MW, quote (Expert call, ex-VRT)`):

```bash
.venv/bin/python -m tracker quote --month 2026-11 --company VRT --product cdu \
  --price 185000 --size 1.35 --unit MW --source "Expert call, ex-VRT"
```

Product keys are in `config/products.yaml`.

## Changing things

- **New basket or item:** add it to `config/baskets.yaml` (URL, a pattern that captures the price, the item's size).
- **New company or product row:** `sheets:` in `config/products.yaml`.
- **New letter source or search:** `config/sources.yaml`. `model:` there controls extraction cost.

## How levels are calculated

- Level = median $ per unit across the basket, using each item's latest read within six months, so the
  level does not jump when a different subset of items is read.
- Change = average move of the items read this month against each item's own previous read.
- A basket with `min_items` shows nothing until that many items have a price.

## Scheduled refresh

`.github/workflows/refresh.yml` runs on the 1st and 17th of each month and commits the updated data and
workbook. Add `ANTHROPIC_API_KEY` as a repository secret.

## Known limits

- Baskets are proxies. The pad-mount transformer basket is one dealer's generic units, not Eaton or
  Schneider product. The Schneider UPS basket is 160-225 kVA units, not 1.0-1.5 MVA modules.
- Contract catalogues are dated documents: they give one month until a newer edition is added.
- Many reseller sites refuse scripted reads, and no public price was found for switchgear line-ups or
  liquid cooling.
- Cells written by the tracker are replaced on each render; cells you type yourself are kept.

## Dashboard

`python -m tracker dashboard` builds `dashboard/index.html`, a single self-contained page with the same numbers as
the workbook (`refresh` runs it as its last step). It adds:

- an industry view (OEMs compared within one product category, indexed) and an OEM view (one company across its products)
- a confidence colour per month, based on how many direct price points sit behind the number and from how many
  independent sources; thresholds are in `config/dashboard.yaml`
- a source panel for every number: each price point with its platform and link, the count of prices, the formula
  where the number is modelled, and that month's announced changes, forum posts and government index reading

Edit the page in `dashboard/template.html`; `index.html` is overwritten on every build.
