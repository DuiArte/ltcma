"""Build the GBM stock-portfolio tracker page -> docs/portfolio.html.

Source: 'Copy of Carteras DBE 2.xlsx' sheet 'DBE Acciones' (GBM stock holdings
only -- FX positions and non-GBM bank cash are excluded by design). Source Excel
is never modified. A MXN / USD currency toggle converts at the latest USDMXN rate.
Refresh: update the Excel, re-run this script.

CONFIDENTIALITY MODEL
    SCALE is applied to SHARE COUNTS, once, at the source (see `latest["shares"]`).
    Every downstream formula then stays internally consistent -- value = shares*price,
    P/L = value - cost, weights and percentages unchanged -- while the displayed peso
    magnitudes are not the real amounts.

    What is public and exact, by design: per-share prices, % returns, weights.
    What is scaled: every peso aggregate (cost, market value, P/L).

    Two rules follow, both enforced by the guard block just before the write:
      1. Scale ONCE, at the source. Never `*SCALE` inside an f-string -- the sibling
         attribute in that same f-string will still be raw. That exact mistake put the
         real book in the `data-s` sort attributes for three weeks (c5ae501 -> eb2b196).
         Attributes (`data-s`, `data-mxn`, title, embedded JSON) are public surface.
      2. Never name the factor on the page -- that hands the reader the inverse. Write
         "scaled by a fixed constant".
    NOTE: this repo is public, so `SCALE` is readable in source regardless. The scaling
    deters casual reading; it is not a security boundary. Do not publish anything whose
    exposure would actually matter.

COST BASIS AND REALIZED P&L -- the private ledger sidecar is authoritative
    `real_numbers/realized_ledger_*.json` (never committed) carries a moving-average,
    ALL-IN (fee-inclusive), split-adjusted walk of every fill, reconciled to the broker's
    own `Imp X Cto` to the cent. The build FAILS if it is absent: the in-script
    approximations it replaced were materially wrong, and shipping those silently is
    worse than not building.

    Cost basis is all-in everywhere -- realized and unrealized share one convention. The
    broker's `Costo promedio` is gross of fees and understates the outlay. Held cost is
    per-ticker over the 22 OPEN positions (not the 9 realized rows -- AMAT closed out).
    Assert on the full-precision values; the 2-dp figures sum a cent high.

    Realized rows are split SEGMENTS, not tickers: a pre-split fill cannot share a
    per-share average with post-split ones. Interaction folds into Stock, so Stock + FX
    == Total and (AvgSell - AvgCost) x Shares reproduces it. Both are asserted.

CROSS-CHECK MERGE (`_SELL_SRC` / `_BUY_SRC`)
    An independent merge of the raw GBM "Historial de Transacciones" exports. It is NOT
    the source of any published number -- it exists so two separate merges of the same
    CSVs must agree on the fill set, and as a freshness canary against the sidecar's
    `as_of`. Neither merge is trustworthy alone; the agreement is.

    GBM re-exports the same fills under shifted value dates, so exports OVERLAP and
    CONTRADICT each other -- a glob+union silently double-counts. Each export owns a
    disjoint calendar slice. Genuine same-second partial fills exist, so no tuple-dedup
    is safe. Guards abort on a fill claimed twice, on the same ticker/shares/price two
    dates <=5 days apart, and on any fill-count disagreement with the sidecar.

SNAPSHOT BLOCK (removed 2026-10-06)
    The cost-basis Snapshot tiles + Realized/Unrealized/Combined banners duplicated
    the Performance panel on a different denominator. Performance (peak capital) is
    the only headline block; do not reintroduce a second one.
"""
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
import yahoo_session as ys              # honest Yahoo transport, no browser impersonation (2026-10-23)
import plotly.graph_objects as go
from glossary import NAV, ccy_badge
from design_system import CSS_LINKS, axis_formats, assert_no_entities
from design_system import hero, credits_footer          # 2026-11-10 remake: image hero + its credit
from design_system import hero_for, credits_for, note   # wave r3: the page's own photograph; note()
from design_system import themed   # 2026-11-10 wave r2: dark mode (head boot + colour tokens)
from design_system import TINT, TEAL as _DS_TEAL, GRIDLN as _GRIDLN, BP_SM   # 2026-11-10: entries chart (palette tokens)

import paths
FXA = paths.cuser("Downloads", "fx_attribution_2026-05-26", "code")  # lot-history DATA cache only
# (legacy fxa_section/make_section renderer removed 2026-06-15: the FX Attribution
#  panel is now rebuilt inline from the same cost-basis source as the holdings table.)

XLSX = paths.cuser("Downloads", "Copy of Carteras DBE 2.xlsx")
DATA = paths.DATA_S
DOCS = paths.DOCS_S
SCALE = 1.8                       # holdings scaling constant (obfuscation)
FILTER_ANOMALIES = True           # drop rows with impossible returns (bad data)
INK, BLUE, GOLD, GREEN = "#111111", "#0a2540", "#6b7280", "#0a5d3a"
RED, GREY = "#7c2d12", "#888888"

# latest USDMXN rate for the currency toggle
sig = pd.read_csv(f"{DATA}/signals_fred.csv", index_col=0)
RATE = float(pd.to_numeric(sig["USDMXN"], errors="coerce").dropna().iloc[-1])

# Chart chrome follows the site design system (17_build_site.py -> style.css):
# Inter for labels, JetBrains Mono for every NUMBER (axis ticks + hover), the same
# split the `.asof` / `.mv` stamps use. The old "IBM Plex Sans" family was never
# loaded by any page -- the font <link> only pulls Spectral / Inter / JetBrains Mono
# -- so the charts silently fell back to the generic sans while the surrounding page
# rendered in Inter. Aligning it here is the whole "match the newer charts" delta;
# every other page already ships the Inter LAYOUT.
SANS = "Inter, system-ui, -apple-system, sans-serif"
MONO = "'JetBrains Mono', ui-monospace, 'SF Mono', Menlo, Consolas, monospace"
LAYOUT = dict(template="plotly_white",
              font=dict(family=SANS, size=12, color=INK),
              title_font=dict(color=INK, size=15, family=SANS), dragmode=False,
              margin=dict(l=64, r=24, t=52, b=46),
              paper_bgcolor="white", plot_bgcolor="white",
              hoverlabel=dict(font=dict(family=MONO, size=11, color=INK),
                              bgcolor="rgba(255,255,255,.97)",
                              bordercolor="#d4d4d4", align="left"),
              xaxis=dict(gridcolor="#e5e5e5", tickfont=dict(family=MONO, size=11)),
              yaxis=dict(gridcolor="#e5e5e5", tickfont=dict(family=MONO, size=11)))

def div(fig, name):
    fig = axis_formats(assert_no_entities(fig))
    fig.update_layout(**LAYOUT)
    fig.update_xaxes(fixedrange=True)
    fig.update_yaxes(fixedrange=True)
    return fig.to_html(full_html=False, include_plotlyjs=False, div_id=name,
                       config={"displayModeBar": False, "scrollZoom": False,
                               "doubleClick": False, "showAxisDragHandles": False, "responsive": True})

# --- number formatting (normalized across the page) ---
def fmt(x, dec=0):
    return f"{x:,.{dec}f}"

def fmt_sh(x):                            # share counts: always integer display
    """Share count: always rounded to a whole share for display. The underlying
    JSON DATA blob keeps full precision; only the rendered string rounds."""
    return f"{round(x):,d}"

def fmts(x, dec=0):                       # signed
    return f"{x:+,.{dec}f}"

def cval(mxn, dec=0, signed=False):
    """A currency-aware figure carrying both MXN and USD, toggled by JS."""
    f = fmts if signed else fmt
    return (f'<span class="cval" data-mxn="{f(mxn, dec)}" '
            f'data-usd="{f(mxn / RATE, dec)}">{f(mxn, dec)}</span>')


def cval_usd(mxn, usd, dec=0, signed=False):
    """A figure whose dollar side is NOT the peso amount at today's rate: a cost at each fill's OWN rate, or a
    P/L measured in dollars. usd=None prints a dash: the dollar view has no such leg (FX P/L). Introduced
    2026-12-02, when the Holdings USD columns were all cval() -- peso cost / today's rate -- so Value/Cost in
    dollars reproduced the PESO return (HD: +20.6% read in USD vs its true +4.75%)."""
    f = fmts if signed else fmt
    u = "&mdash;" if usd is None else f(usd, dec)
    return f'<span class="cval" data-mxn="{f(mxn, dec)}" data-usd="{u}">{f(mxn, dec)}</span>'

# Map portfolio tickers to yfinance symbols — BMV (.MX) listings, MXN-native.
TICKER_MAP = {
    "BA": "BA.MX", "GLD": "GLD.MX", "GOOGL": "GOOGL.MX",
    "IBM": "IBM.MX", "LLY": "LLY.MX", "ORCL": "ORCL.MX", "UBER": "UBER.MX",
    "META": "META.MX", "MSFT": "MSFT.MX", "QQQ": "QQQ.MX", "SOXX": "SOXX.MX",
    "VGT": "VGT.MX", "VUG": "VUG.MX", "GMEXICO B": "GMEXICOB.MX",
    "MCHI": "MCHI.MX", "ASTS": "ASTS.MX", "XLE": "XLE.MX",
    "NVDA": "NVDA.MX", "RKLB": "RKLB.MX",
    # "CCJ N" has no Yahoo .MX listing -> priced from the broker column (fallback below).
    # AMZN/JPM/MA/LMT/MELI N/AMAT are CLOSED positions (last: AMZN+MA 2026-07-27,
    # JPM 2026-07-28) -- removed 2026-08-05.
}

# ---------- broker source of truth: GBM "Detalle de Portafolio" export ----------
# Carlos's authoritative position file in Downloads. Supersedes the (stale) Excel
# for the *current* snapshot: real share counts, broker cost basis, and the GBMF2
# cash sleeve. Sections are single-column header rows; the equity book = "Mercado
# de Capitales Nacional" + "Mercado de Capitales Global (SIC)". The "GBMF2 BM" line
# under "Fondos de Inversion Deuda" is the equity-sleeve cash (Rule 3 — settled MXN
# parks here between trades; it is the cash account for the equity book).
import csv as _csv, re as _re2, glob as _g2
def _bmoney(x):
    s = _re2.sub(r"[^0-9.\-]", "", str(x)); return float(s) if s else 0.0
# Snapshot search spans BOTH the raw Downloads drop AND the canonical archive
# (Rule 4: Documents\GBM_Account_Archive\portfolio_snapshots is where ingested
# snapshots live; new ones may exist ONLY there). Bug fixed 2026-06-10: globbing
# Downloads alone left the live site marking Jun-1 positions while Jun-3/Jun-5
# snapshots sat in the archive (stale shares, missing buys).
_SNAP_DIRS = (paths.cuser("Downloads"),
              paths.cuser("Documents", "GBM_Account_Archive", "portfolio_snapshots"))
def load_broker_snapshot():
    def _ts(p):                                          # the 13-digit Unix-ms stamp, ignoring " (1)" etc.
        m = _re2.search(r"(\d{13})", os.path.basename(p))
        return int(m.group(1)) if m else 0
    files = []
    for d in _SNAP_DIRS:
        files += _g2.glob(d + "/GBM_Homebroker_Detalle_de_Portafolio_*.csv")
    # ms-stamped originals only: the archive's date-alias copies (_morning/_close)
    # duplicate ms-stamped files, and only the ms stamp orders reliably.
    files = sorted({f for f in files if _ts(f)}, key=_ts)
    if not files:
        return None, None, None

    def _parse(path):
        sect = None; eq = []; cash = None; efec24 = 0.0
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            for parts in _csv.reader(fh):
                if not parts:
                    continue
                if len(parts) == 1:                     # section header row
                    sect = parts[0].strip(); continue
                if parts[0].strip() == "Emisora/Fondo":  # column header row
                    continue
                name = parts[0].replace("*", "").strip()
                if sect in ("Mercado de Capitales Nacional", "Mercado de Capitales Global (SIC)"):
                    eq.append({"ticker": name, "Títulos": _bmoney(parts[1]),
                               "Costo promedio": _bmoney(parts[2]),
                               "Precio mercado": _bmoney(parts[3]),
                               "valor_broker": _bmoney(parts[5]), "imp_cto_broker": _bmoney(parts[9])})
                elif name == "GBMF2 BM":
                    cash = _bmoney(parts[5])            # Valor mercado of the cash sleeve
                elif name.upper().startswith("EFEC") and "24" in name:
                    efec24 = _bmoney(parts[5])          # T+1 settlement lag (negative = unsettled buys)
        return eq, cash, efec24

    # newest-first; accept the first snapshot that actually carries equity rows
    # (funds/cash-only exports must not blank the holdings table)
    for path in reversed(files):
        try:
            eq, cash, efec24 = _parse(path)
        except OSError:
            continue
        if eq:
            snap_date = pd.to_datetime(_ts(path), unit="ms")
            return pd.DataFrame(eq), cash, efec24, snap_date
    return None, None, 0.0, None

# ---------- load & clean ----------
df = pd.read_excel(XLSX, "DBE Acciones", header=0)
for c in ["Títulos", "Costo promedio", "Precio mercado"]:
    df[c] = pd.to_numeric(df[c], errors="coerce")
df["Fecha"] = pd.to_datetime(df["Fecha"])
df["ticker"] = df["Emisora/Fondo"].astype(str).str.replace(" *", "", regex=False).str.strip()
df = df.dropna(subset=["Títulos", "Costo promedio", "Precio mercado"])
df["px_excel"] = df["Precio mercado"].astype(float)  # raw Excel MXN price, kept for the Yahoo-unpriceable fallback

# ---------- Yahoo-sourced market prices (historical + live) ----------
# Every (date, holding) market price comes from Yahoo Finance via the BMV (.MX)
# listing; the Excel supplies only share counts and cost basis. Falls back to the
# Excel price for any ticker Yahoo can't price.
_lo = (df["Fecha"].min() - pd.Timedelta(days=70)).strftime("%Y-%m-%d")  # cover exec blotter
_syms = sorted({TICKER_MAP[t] for t in df["ticker"].unique() if t in TICKER_MAP})
try:
    _hist = yf.download(_syms, start=_lo, interval="1d",
                        auto_adjust=True, progress=False, session=ys.SESSION)["Close"]
    if isinstance(_hist, pd.Series):
        _hist = _hist.to_frame(name=_syms[0])
    if getattr(_hist.index, "tz", None) is not None:
        _hist.index = _hist.index.tz_localize(None)
    _hist = _hist.sort_index().ffill()

    def _asof_px(row):
        yt = TICKER_MAP.get(row["ticker"])
        if yt and yt in _hist.columns:
            s = _hist[yt].dropna()
            s = s[s.index <= row["Fecha"]]
            if len(s):
                return float(s.iloc[-1])
        return row["Precio mercado"]
    df["Precio mercado"] = df.apply(_asof_px, axis=1)
    print(f"  historical prices from Yahoo: {len(_syms)} tickers since {_lo}")
except Exception as e:
    print(f"  Yahoo historical pricing failed ({e}) -- using Excel prices")

# x1.8 scaling on share counts -> every downstream formula stays consistent
df["shares"] = df["Títulos"] * SCALE
df["value"] = df["shares"] * df["Precio mercado"]
df["cost"] = df["shares"] * df["Costo promedio"]
df["pm"] = df["value"] - df["cost"]
df["ret"] = df["Precio mercado"] / df["Costo promedio"] - 1

# filter obvious data errors (e.g. unadjusted stock-split rows) by default
bad_dates = set()
if FILTER_ANOMALIES:
    bad = df[(df["ret"] < -0.60) | (df["ret"] > 3.0)]
    for _, b in bad.iterrows():
        print(f"  filtered anomaly: {b['ticker']} {b['Fecha'].date()} "
              f"ret={b['ret']*100:.0f}% (likely unadjusted split)")
    bad_dates = set(bad["Fecha"])
    df = df.drop(bad.index)

# ---------- daily portfolio value (Excel positions = truth, Yahoo prices) ----------
# Positions come from the Excel snapshots (the source of truth) forward-filled to
# daily; sells are inferred where a position drops between snapshots. The series is
# back-extended to the first stock execution via the GBM blotter (reverse-walked
# from the first snapshot). Each day is priced from Yahoo (BMV .MX) and the cost
# basis uses the Excel average cost.
import glob as _glob
_MES = dict(ene=1, feb=2, mar=3, abr=4, may=5, jun=6, jul=7, ago=8, sep=9, oct=10, nov=11, dic=12)
def _money(x):
    import re as _re
    s = _re.sub(r"[^0-9.\-]", "", str(x)); return float(s) if s else 0.0

# parse stock executions (buys/sells) from the Liquidacion blotter CSVs
_exrows = []
for _f in sorted(_glob.glob(paths.cuser("Downloads") + "/GBM Transacciones Liquidacion*.csv")):
    try:
        _e = pd.read_csv(_f, dtype=str, keep_default_na=False)
        for _, _r in _e.iterrows():
            _d = str(_r.get("Descripción", ""))
            if "Acciones" not in _d:
                continue
            _t = str(_r["Emisora"]).replace(" *", "").strip()
            _p = str(_r["Fecha"]).split("/")
            _dt = pd.Timestamp(int(_p[2]), _MES[_p[1].lower()[:3]], int(_p[0]))
            _sh = _money(_r["Títulos"])
            _exrows.append((_t, _dt, _sh if "Compra" in _d else -_sh))
    except Exception:
        pass
_ex = pd.DataFrame(_exrows, columns=["ticker", "date", "sh"])

# Excel snapshots: positions + per-snapshot average cost (both truth)
import glob as _glob
BASELINE = 10_000_000.0          # starting capital (MXN)
_snap = df.pivot_table(index="Fecha", columns="ticker", values="Títulos", aggfunc="sum").fillna(0.0).sort_index()
_csnap = df.pivot_table(index="Fecha", columns="ticker", values="Costo promedio", aggfunc="last").sort_index()
_first = _snap.index.min()
_daily = pd.date_range(_first.normalize(), pd.Timestamp.today().normalize(), freq="D")
_pos = _snap.reindex(_daily).ffill().fillna(0.0)         # positions truth; sells = drops
_acd = _csnap.reindex(_daily).ffill()                    # avg cost as-of each date (truth)
_px  = _hist.reindex(_daily).ffill() if "_hist" in dir() else pd.DataFrame(index=_daily)
# screen the DAILY price series for isolated bad prints (e.g. the unadjusted split
# ticks VGT/VUG 2026-04-21, ret -86%/-82%) that the snapshot-row anomaly filter does
# NOT reach: a one-day spike/dip that reverts is replaced with the prior valid price,
# so it can never inject a phantom dip-and-recover into the equity curve. A genuine
# split or trend shifts the level permanently (the next day does NOT revert) and is
# left untouched.
def _despike(s, tol=0.35):
    v = s.astype(float).copy(); prev = v.shift(1); nxt = v.shift(-1)
    isolated = ((v - prev) * (v - nxt)) > 0                  # local extremum (above/below both)
    bad = isolated & ((v / prev - 1).abs() > tol) & ((v / nxt - 1).abs() > tol)
    v[bad.fillna(False)] = float("nan")
    return v.ffill()
if not _px.empty:
    _px = _px.apply(_despike).ffill()

# split reconciliation: a BMV (.MX) split re-bases the Yahoo price on the split day,
# but the Excel snapshot share count only catches up at the NEXT snapshot (e.g. VGT 8:1
# and VUG 6:1: price re-based 2026-04-20, shares not until 04-24). In that gap the curve
# multiplied pre-split shares by post-split prices and the MV cratered ~8x then snapped
# back. Put price, shares and avg-cost on one continuous (post-split) basis -- but ONLY
# when a price re-basing is CONFIRMED by a matching reciprocal share jump, so a genuine
# one-day crash (price down, shares unchanged) is left completely alone.
def _cumfac(s, lo=0.55, hi=1.80):
    v = s.astype(float); fac = [1.0] * len(v); f = 1.0
    for i in range(len(v) - 1, 0, -1):
        a, b = v.iloc[i - 1], v.iloc[i]
        if pd.notna(a) and pd.notna(b) and a > 0 and b > 0:
            r = b / a
            if r < lo or r > hi:
                f *= r
        fac[i - 1] = f
    return pd.Series(fac, index=v.index)
for _tk in _pos.columns:
    _yt = TICKER_MAP.get(_tk)
    if not (_yt and _yt in _px.columns) or _tk not in _acd.columns:
        continue
    # The split signal is the AVERAGE COST series: it only re-bases at a split (a sell
    # leaves avg cost unchanged; a buy nudges it). Share counts are NOT a reliable signal
    # -- a routine half-position sell (816->416) looks just like a 1:2 split. Confirm the
    # split by requiring the Yahoo PRICE to re-base by the SAME factor (a genuine crash
    # moves price but not avg cost, so price/cost factors disagree -> left untouched).
    _af = _cumfac(_acd[_tk]); _pf = _cumfac(_px[_yt])
    _af0, _pf0 = float(_af.iloc[0]), float(_pf.iloc[0])
    if abs(_af0 - 1) > 0.1 and abs(_pf0 - 1) > 0.1 and abs(_pf0 / _af0 - 1) < 0.15:
        _px[_yt]  = _px[_yt]  * _pf      # prices -> continuous post-split basis
        _acd[_tk] = _acd[_tk] * _af      # avg cost -> continuous post-split basis
        _pos[_tk] = _pos[_tk] / _af      # shares move inverse to avg cost (cost invariant)
        print(f"  split-reconciled {_tk}: factor x{_af0:.4f} (price x{_pf0:.4f})")

_epx = df.pivot_table(index="Fecha", columns="ticker", values="px_excel", aggfunc="last").reindex(_daily).ffill()  # Excel MXN price fallback (e.g. CCJ N)

# trade markers: RETIRED SOURCE -- `data/blotter_clean.csv` (2026-08-12).
# That file is written by make_blotter.py from a HARDCODED list of `Downloads/*.csv`
# exports that was last extended in May, so it froze at 2026-05-19 and the chart lost
# every trade for the following three months: the 18-Jun trim batch, the 16-Jul MELI
# closeout and the ORCL/LLY opens, the 24-Jul LMT closeout, and the 27/28-Jul
# AMZN/MA/JPM exits. Markers are now merged from the same canonical, guard-protected
# GBM_Account_Archive export universe that the realized-P&L section walks (`_MK_SRC`),
# so the ledger and the chart can never again disagree about which fills exist.
# The build happens after that section, where `_ledger_rows` and the export paths are
# defined; `_first` (curve start) is captured here for its window filter.
_MK_WINDOW_START = _first

# daily market value and invested cost (scaled), then unrealized P&L
_mv = pd.Series(0.0, index=_daily)
_ic = pd.Series(0.0, index=_daily)
for _tk in _pos.columns:
    _yt = TICKER_MAP.get(_tk)
    if _yt and _yt in _px.columns:
        _mv += _pos[_tk] * SCALE * _px[_yt].ffill().fillna(0.0)
    elif _tk in _epx.columns:
        _mv += _pos[_tk] * SCALE * _epx[_tk].fillna(0.0)        # Yahoo-unpriceable -> Excel price
    if _tk in _acd.columns:
        _ic += _pos[_tk] * SCALE * _acd[_tk].ffill().fillna(0.0)
_unreal = _mv - _ic

# realized P&L: positions dropping between snapshots, valued at Yahoo on the drop date
_realized = pd.Series(0.0, index=_snap.index)
_sn = list(_snap.index)
for _i in range(1, len(_sn)):
    _d1 = _sn[_i]
    for _tk in _snap.columns:
        _drop = float(_snap.loc[_sn[_i-1], _tk] - _snap.loc[_d1, _tk])
        if _drop > 0:
            _yt = TICKER_MAP.get(_tk)
            if _yt and _yt in _px.columns and _d1 in _px.index and pd.notna(_px.loc[_d1, _yt]):
                _spx = float(_px.loc[_d1, _yt])
            elif _tk in _epx.columns and _d1 in _epx.index and pd.notna(_epx.loc[_d1, _tk]):
                _spx = float(_epx.loc[_d1, _tk])
            else:
                _spx = 0.0
            _avc = float(_acd.loc[_d1, _tk]) if (_tk in _acd.columns and pd.notna(_acd.loc[_d1, _tk])) else 0.0
            _realized.loc[_d1] += _drop * SCALE * (_spx - _avc)
_cumreal = _realized.cumsum().reindex(_daily).ffill().fillna(0.0)

equity = _mv                              # market value (mark-to-market)
balance = _ic                             # cost basis (capital invested)
ts = pd.DataFrame({"value": equity, "equity": equity, "balance": balance})
ts = ts[ts["equity"] > 0]
dates = ts.index
print(f"  equity/balance: {len(ts)} days | baseline {BASELINE:,.0f} | "
      f"equity {equity.iloc[-1]:,.0f} balance {balance.iloc[-1]:,.0f}")

# ---------- latest snapshot: BROKER source of truth (with LIVE pricing override) ----------
# The current holdings, cost basis, and cash come from the GBM "Detalle de
# Portafolio" export (authoritative), NOT the stale Excel. The Excel still drives
# the historical curve above; the broker file drives every headline KPI and the
# holdings table so the numbers match the account exactly.
_bdf, BROKER_CASH, BROKER_EFEC24, _bsnap = load_broker_snapshot()

# ---------- position sidecar: the walked book supersedes a stale broker cut ----------
# The newest "Detalle de Portafolio" is 2026-08-05. Eleven fills happened after it (7 buys,
# 4 sells incl. the MSFT/META/ORCL closes), so marking that cut to today's prices publishes
# a seven-week-old book with fresh prices on it -- realized understated by 106,855 MXN and a
# position missing. Nothing ABORTED on that: the freshness guard below compares this file's
# own merge against the sidecar, and both were pinned to the same August exports, so it was
# checking stale against stale.
#
# The fix is to feed the walk, not to loosen a guard. `position_latest.json` carries the
# 2026-09-21 holdings from the blotter walk that reconciles to Portfolio_REAL_2026-09-21.xlsx
# at 0.00 MXN. Two dates are kept DISTINCT and both are published:
#   as_of       2026-09-21  what the book holds  (walked forward from the blotter)
#   recon_asof  2026-08-05  last INDEPENDENT confirmation of those share counts (20/20)
# Conflating them would be the real error: a walk reconciled against itself proves nothing,
# so an undocumented trade after 2026-08-05 is undetectable by construction until a new
# broker export lands. That limitation is rendered on the page, not buried here.
RECON_ASOF = _bsnap.strftime("%Y-%m-%d") if _bsnap is not None else None
_POSF = paths.cuser("Documents", "CarlosDuarteWebsite", "real_numbers", "position_latest.json")
try:
    _ps = json.loads(Path(_POSF).read_text(encoding="utf-8"))
    _pas = pd.to_datetime(_ps["as_of"])
    if _bsnap is None or _pas > _bsnap:
        _bdf = pd.DataFrame([{"ticker": r["ticker"], "Títulos": r["shares"],
                              "Costo promedio": r["avg_cost_mxn"],
                              "Precio mercado": r["last_mark_mxn"],
                              "valor_broker": r["mv_mxn"],
                              "imp_cto_broker": r["allin_cost_mxn"]}
                             for r in _ps["positions"]])
        print(f"  positions: walk sidecar {_ps['as_of']} supersedes the broker cut "
              f"{RECON_ASOF} ({len(_bdf)} positions; share recon anchor stays {_ps['recon_asof']})")
        _bsnap = _pas
        RECON_ASOF = _ps["recon_asof"]
    else:
        print(f"  positions: broker cut {RECON_ASOF} is newer than the walk sidecar -- keeping it")
except FileNotFoundError:
    print(f"  positions: no walk sidecar ({_POSF}) -> broker cut {RECON_ASOF}")

# ---------- external-flow adjustment for the $10M-recycled-base KPIs ----------
# Standing rule (jun03_to_jun05.md, Rules 1-6): deposits into the GBMF2 cash
# sleeve are CAPITAL ADDITIONS, never P&L. The raw F2 balance after the
# 2026-06-05 +$19M external deposit would otherwise read as fabricated
# "realized" in  realized = cost + cash - base.  The recycled-book cash is:
#   F2 balance + EFEC 24HRS (T+1 settlement lag, negative = buys not yet
#   drawn from F2) - cumulative external deposits dated <= snapshot date.
# Ledger lives OUTSIDE this public repo (real peso amounts are private).
# Whether the $10M base itself should grow by these deposits is an open
# Carlos decision; until then external flows are excluded, not re-based.
_EXT_FLOWS = paths.cuser("Documents", "CarlosDuarteWebsite", "real_numbers", "external_flows.json")
_ext_dep = 0.0
try:
    _ef = json.loads(Path(_EXT_FLOWS).read_text())
    for _f in _ef.get("flows", []):
        if _bsnap is None or pd.to_datetime(_f["date"]) <= _bsnap:
            _ext_dep += float(_f["amount_mxn"])
    if _ext_dep:
        print(f"  external-flows ledger: excluding {_ext_dep:,.2f} MXN of deposits "
              f"from the recycled cash sleeve ({len(_ef.get('flows', []))} entries)")
except FileNotFoundError:
    print(f"  (warn: no external-flows ledger at {_EXT_FLOWS} — raw F2 balance feeds KPIs; "
          f"a deposit would read as fake realized P/L)")
except Exception as _efe:
    print(f"  (warn: external-flows ledger unreadable ({_efe}) — raw F2 balance feeds KPIs)")
BROKER_CASH_RECYCLED = (BROKER_CASH or 0.0) + (BROKER_EFEC24 or 0.0) - _ext_dep
if _bdf is None or _bdf.empty:
    raise SystemExit("FATAL: no GBM Detalle de Portafolio CSV found in Downloads — cannot build canonical snapshot")
# ---------- private ledger sidecar: realized P&L + all-in held cost basis ----------
# Never committed (CarlosDuarteWebsite is not a git tree). Fail rather than fall back:
# the in-script approximations it replaces are materially wrong, and silently shipping
# them is worse than not building. Realized-side checks live with the realized section.
import glob as _rg
import re as _re_tk
def _norm_ticker(n):
    """Broker name -> ledger key: 'MELI N' -> MELI, 'GMEXICO B' -> GMEXICOB."""
    return _re_tk.sub(r"\s+[*N]$", "", str(n).strip()).replace(" ", "")
_RLDIR = paths.cuser("Documents", "CarlosDuarteWebsite", "real_numbers")
_rlf = sorted(_rg.glob(os.path.join(_RLDIR, "realized_ledger_*.json")))
if not _rlf:
    raise SystemExit(f"realized ledger sidecar missing under {_RLDIR} -- refusing to "
                     "publish the approximate snapshot-basis figures")
_rl = json.loads(Path(_rlf[-1]).read_text(encoding="utf-8"))

# Stock splits AFTER the walk (2026-11-05: SOXX 3:1). position_latest.json and the ledger carry
# the walk's PRE-split share counts, while the rolled sidecar marks at the POST-split .MX quote;
# multiplying the two would publish a phantom -67% on the name. 29_peak_rollforward.py records
# every split it applied in the sidecar (`splits`); the same factor is applied here to the
# share counts, cost total unchanged. A split dated on/before the walk is already in its units.
try:
    _spk = json.loads(Path(paths.cuser("Documents", "CarlosDuarteWebsite", "real_numbers",
                                       "peak_sidecar.json")).read_text(encoding="utf-8"))
except FileNotFoundError:
    _spk = {}
for _st, _sl in (_spk.get("splits") or {}).items():
    for _sx in _sl:
        if _bsnap is not None and pd.Timestamp(_sx["ex"]) <= _bsnap:
            continue
        _f = float(_sx["factor"])
        _m = _bdf["ticker"].map(_norm_ticker) == _st
        _bdf.loc[_m, "Títulos"] = _bdf.loc[_m, "Títulos"] * _f
        _bdf.loc[_m, "Costo promedio"] = _bdf.loc[_m, "Costo promedio"] / _f
        _rl["per_ticker_held_shares"][_st] = float(_rl["per_ticker_held_shares"][_st]) * _f
        print(f"  split: {_st} {_f:g}:1 ex {_sx['ex']} applied to the walk's share count "
              f"(-> {_rl['per_ticker_held_shares'][_st]:g} sh, cost unchanged)")

latest = _bdf.copy()
latest["shares"] = latest["Títulos"] * SCALE

# Cost basis is ALL-IN (includes buy-side commission + tax). The broker's `Costo
# promedio` is gross of fees, so shares x Costo promedio understates what was actually
# paid. Assert on the full-precision values: the 2-dp per-ticker figures sum a cent high.
_held = _rl["per_ticker_held_allin_cost_mxn"]
assert abs(sum(_held.values()) - _rl["equity_allin_cost_basis_mxn_exact"]) < 1e-6, \
    "held all-in cost does not sum to the sidecar total"
if not (len(_held) == _rl["held_positions_count"] == len(latest)):
    raise SystemExit(f"held positions disagree: sidecar {len(_held)} / "
                     f"declared {_rl['held_positions_count']} / snapshot {len(latest)}")
_kmap = latest["ticker"].map(_norm_ticker)
_miss, _extra = sorted(set(_kmap) - set(_held)), sorted(set(_held) - set(_kmap))
if _miss or _extra:
    raise SystemExit(f"held-cost ticker mismatch -- snapshot-only {_miss}, sidecar-only {_extra}")
# Share counts, not just the ticker SET. Between 2026-07-10 and 2026-07-24 five positions
# were added to while the sidecar kept its old share counts; the set, the count and the
# cost sum all still agreed, so every guard passed and the site published a cost basis
# understated by 36.8% for two weeks. A per-ticker total cost is only meaningful against
# the share count it was walked for.
_shr = _rl.get("per_ticker_held_shares")
if not _shr:
    raise SystemExit("sidecar has no per_ticker_held_shares -- regenerate it with "
                     "build_ledger.py; a cost total without its share count is unverifiable")
_sdrift = {t: (float(s), float(_shr[k]))
           for t, k, s in zip(latest["ticker"], _kmap, latest["Títulos"])
           if abs(float(s) - float(_shr.get(k, -1))) > 1e-6}
if _sdrift:
    raise SystemExit("held-cost SHARE mismatch (snapshot vs sidecar) -- the sidecar's "
                     f"cost basis is for different position sizes: {_sdrift}")
latest["cost"] = _kmap.map(_held).astype(float) * SCALE
# Keep the rendered identity Cost = Avg Cost x Shares by carrying the per-share all-in.
latest["Costo promedio"] = latest["cost"] / latest["shares"]
print(f"  held cost: all-in basis from sidecar ({len(_held)} positions), "
      f"buy fees {_rl['held_cost_checks']['sum_buy_fees']:,.2f} over broker gross")

latest["value"] = latest["shares"] * latest["Precio mercado"]   # broker mark; live-overridden below
latest["pm"] = latest["value"] - latest["cost"]
latest["ret"] = latest["pm"] / latest["cost"]
latest["px_excel"] = latest["Precio mercado"].astype(float)     # broker price = Yahoo-unpriceable fallback
asof_excel = _bsnap.strftime("%Y-%m-%d")
print(f"  broker snapshot: {len(latest)} equity positions @ {asof_excel} | GBMF2 cash {BROKER_CASH:,.2f}")

# (TICKER_MAP defined above — BMV .MX listings)

# refresh USDMXN to the live rate (falls back to FRED rate if yfinance fails)
try:
    fx_live = float(yf.Ticker("MXN=X", session=ys.SESSION).history(period="2d")["Close"].iloc[-1])
except Exception:
    fx_live = RATE
RATE = fx_live          # used by cval() for the MXN/USD toggle

# ---------- marks: EVERY holding, one source per page (2026-09-30) ----------
# Carlos: "los valores de arriba estan congelados". Six of 21 holdings (AAPL, HD, WMT,
# COST, CCJ, GMEXICOB -- 14.9% of MV) had NOT been re-marked since 2026-09-23: the
# first five are simply absent from TICKER_MAP, and GMEXICOB is keyed "GMEXICO B" there
# while the walk names it "GMEXICOB". Every run silently kept the broker's 09-23 mark,
# the other 15 moved, so the total drifted a little and looked alive. Measured on the
# published history: those six prices identical across all 6 refreshes, the rest never.
#
# Order of precedence, keyed by a NORMALISED ticker so the naming variants cannot miss:
#   1. the rolled peak sidecar's per-position mark (29_peak_rollforward.py, same run) --
#      the SAME mark the Performance block uses, so the page carries one market value
#   2. the BMV .MX quote (SIC)            3. the US listing x live USDMXN
# 2/3 are computed anyway and cross-check 1: a sidecar mark more than 5% off the quote
# is not trusted for that name.
def _nk(t):
    t = str(t).strip()
    return (t[:-2] if t.endswith(" N") else t).replace(" ", "")

_TM = {_nk(k): v for k, v in TICKER_MAP.items()}
_HELD = {_nk(t) for t in latest["ticker"]}
MARK, MARK_SRC = {}, {}
priced_at = None
live_px = {}
try:
    _mx = sorted({_TM[k] for k in _HELD if k in _TM})
    _us = sorted(k for k in _HELD if k not in _TM and k != "GMEXICOB")
    ld = yf.download(_mx + _us, period="5d", interval="1d",
                     auto_adjust=True, progress=False, session=ys.SESSION)["Close"]
    if isinstance(ld, pd.Series):
        ld = ld.to_frame(name=(_mx + _us)[0])
    live_px = {c: float(ld[c].dropna().iloc[-1]) for c in ld.columns if ld[c].dropna().size}
    priced_at = ld.dropna(how="all").index[-1].strftime("%Y-%m-%d")
    for k in _HELD:
        if k in _TM and _TM[k] in live_px:
            MARK[k], MARK_SRC[k] = live_px[_TM[k]], ".MX"
        elif k in live_px:
            MARK[k], MARK_SRC[k] = live_px[k] * fx_live, "US x FX"
except Exception as e:
    print(f"  market quotes failed: {e}")

_PKF0 = paths.cuser("Documents", "CarlosDuarteWebsite", "real_numbers", "peak_sidecar.json")
try:
    _pk0 = json.loads(Path(_PKF0).read_text(encoding="utf-8"))
    if priced_at is None or _pk0["as_of"] >= priced_at:
        for p in _pk0["positions"]:
            k, m = _nk(p["ticker"]), float(p["px_mxn"])
            if k not in _HELD:
                continue
            q = MARK.get(k)
            if q and abs(m / q - 1) > 0.05:
                print(f"  WARN mark {k}: sidecar {m:,.2f} vs quote {q:,.2f} "
                      f"({m/q-1:+.1%}) -- keeping the quote")
                continue
            MARK[k], MARK_SRC[k] = m, "sidecar"
        priced_at = max(priced_at or "", _pk0["as_of"])
        # One rate per page: the sidecar's curve, tiles and USD returns use its fx_today. A
        # second live fetch here returned the PREVIOUS bar once on 2026-10-21 (18.42 vs 18.67,
        # -1.4% on every USD figure for one build), so the sidecar rate wins when it is current.
        if abs(float(_pk0["fx_today"]) / fx_live - 1) > 0.002:
            print(f"  WARN live USDMXN {fx_live:.4f} != sidecar {_pk0['fx_today']:.4f} -- using the sidecar's")
        fx_live = RATE = float(_pk0["fx_today"])
    else:
        print(f"  WARN peak sidecar {_pk0['as_of']} older than quotes {priced_at} -- "
              f"holdings marked from quotes")
except FileNotFoundError:
    pass

for idx, row in latest.iterrows():
    k = _nk(row["ticker"])
    if k in MARK:
        latest.loc[idx, "Precio mercado"] = MARK[k]
latest["value"] = latest["shares"] * latest["Precio mercado"]
latest["pm"] = latest["value"] - latest["cost"]
latest["ret"] = latest["pm"] / latest["cost"]
MARKS_STALE = sorted(_HELD - set(MARK))
_srcs = pd.Series(MARK_SRC).value_counts().to_dict()
print(f"  marked {len(MARK)}/{len(_HELD)} holdings @ {priced_at} USDMXN {fx_live:.2f} "
      f"| sources {_srcs}" + (f" | NOT MARKED (broker price kept): {MARKS_STALE}"
                              if MARKS_STALE else ""))

tot_val = latest["value"].sum()
tot_cost = latest["cost"].sum()
latest["weight"] = latest["value"] / tot_val
latest = latest.sort_values("value", ascending=False)
port_ret = tot_val / tot_cost - 1
asof = priced_at or asof_excel

# ---------- FX attribution: refresh x_now + per-ticker unrealized buckets ----------
# Cached realized lots (from 2026-05-26 GBM snapshot) are kept as-is; unrealized
# buckets are recomputed against today's USD prices + live USDMXN. Tickers may
# lag the latest portfolio by N days when positions change.
ATTR = json.loads((Path(FXA) / "_cache" / "attribution_data.json").read_text())
try:
    ATTR_DATE = pd.to_datetime(priced_at).strftime("%Y-%m-%d")
except Exception:
    ATTR_DATE = pd.Timestamp.today().strftime("%Y-%m-%d")
ATTR["x_now"] = float(fx_live)
ATTR["as_of"] = ATTR_DATE

POS_KEY = {"GMEXICOB": "GMEXICO B", "CCJ": "CCJ N", "MELI": "MELI N"}

# ---------- reconcile FX-attribution rows against the live broker snapshot ----------
# attribution_data.json is frozen at its build date and only carries the tickers held
# then. Holdings, by contrast, is rebuilt live from the latest GBM "Detalle de
# Portafolio", so a position opened after the cache was built (e.g. ASTS) silently
# never reaches this panel, and share-count changes (e.g. GOOGL/MSFT adds) go stale.
# Rather than hand-maintain a ticker list, derive inclusion dynamically: every holding
# in the broker snapshot gets an attribution row, with shares + open MXN cost taken
# straight from the broker file. Tickers with no cached lot history inherit the
# portfolio-blended buy-FX (the same proxy run_attribution.py uses for no-tx names).
# The per-row recompute loop below then fills the USD/FX/interaction buckets live.
INV_POS = {v: k for k, v in POS_KEY.items()}           # broker name -> cache ticker
PORT_XBUY = float(ATTR.get("port_xbuy") or fx_live)
_attr_by_tk = {r["ticker"]: r for r in ATTR["rows"]}
for _, b in _bdf.iterrows():
    bname = str(b["ticker"]).strip()                   # e.g. "ASTS", "GOOGL", "GMEXICO B"
    if _nk(bname) not in MARK:
        continue                                       # no mark at all — can't price
    ctk = INV_POS.get(bname, bname)                    # cache-style ticker, e.g. "GMEXICOB"
    shares_raw = float(b["Títulos"])
    mxn_cost_raw = float(b["imp_cto_broker"])          # Imp X Cto. = Títulos x Costo promedio
    native = ctk == "GMEXICOB"                          # only GMEXICO B is peso-native (no FX leg)
    row = _attr_by_tk.get(ctk)
    if row is None:                                    # position opened after the cache was built
        row = dict(ticker=ctk, shares=shares_raw, method="approx_no_tx",
                   native=native, approx=True,
                   realized=dict(stock=0.0, fx=0.0, interaction=0.0, pnl=0.0,
                                 mxn_cost=0.0, x_buy=None, x_val=None),
                   unrealized=dict(stock=0.0, fx=0.0, interaction=0.0, pnl=0.0,
                                   mxn_cost=mxn_cost_raw,
                                   x_buy=(1.0 if native else PORT_XBUY),
                                   x_val=float(fx_live)))
        ATTR["rows"].append(row)
        _attr_by_tk[ctk] = row
        print(f"  FXA: added missing holding {ctk} "
              f"({shares_raw:g} sh, MXN cost {mxn_cost_raw:,.0f})")
    elif abs(float(row.get("shares") or 0.0) - shares_raw) > 1e-6:   # share count drifted
        print(f"  FXA: refreshed {ctk} shares {row['shares']:g} -> {shares_raw:g}")
        row["shares"] = shares_raw
        row["unrealized"]["mxn_cost"] = mxn_cost_raw

# Exact purchase FX from the walk (2026-10-21). The lot cache above froze on 2026-05-26 and
# new names inherit a blended proxy, so every lot bought since then carried the summer rate
# (~17.2-17.4) as its buy FX. After the 13/16-Oct buys at 18.3-18.4 that credited the open
# book with a peso gain it never had: FX leg +1,126,733 shown vs +817,019 exact (scaled).
# The peak sidecar walks every fill at its own day's rate (cost_usd), the same input as the
# dual-currency returns, so x_buy = cost_mxn / cost_usd is the position's true blended rate.
_PKX = {_nk(p["ticker"]): p for p in (_pk0.get("positions", []) if "_pk0" in globals() else [])
        if not p.get("native") and p.get("cost_usd")}
_nx = 0
for r in ATTR["rows"]:
    p = _PKX.get(_nk(POS_KEY.get(r["ticker"], r["ticker"])))
    if r["native"] or p is None or abs(float(r.get("shares") or 0.0) - p["shares"]) > 1e-6:
        continue
    r["unrealized"]["x_buy"] = p["cost_mxn"] / p["cost_usd"]
    r["unrealized"]["mxn_cost"] = p["cost_mxn"]
    r["approx"] = False
    _nx += 1
print(f"  FXA: exact per-fill buy FX from the peak sidecar for {_nx}/{len(ATTR['rows'])} rows")

for r in ATTR["rows"]:
    pos_tk = POS_KEY.get(r["ticker"], r["ticker"])
    u = r["unrealized"]
    if r["native"]:
        new_mxn_px = MARK.get(_nk(pos_tk))
        if new_mxn_px:
            u["stock"] = r["shares"] * new_mxn_px - u["mxn_cost"]
            u["pnl"] = u["stock"]
            u["x_val"] = 1.0
        continue
    new_mxn_px = MARK.get(_nk(pos_tk))       # same mark as the holdings row (was
    if new_mxn_px is None:                    # TICKER_MAP-only: 6 names never re-marked)
        continue
    new_usd_px = new_mxn_px / fx_live
    x_buy = u.get("x_buy")
    mxn_cost = u.get("mxn_cost") or 0.0
    if not x_buy or mxn_cost == 0:
        continue
    usd_cost = mxn_cost / x_buy
    usd_val_now = r["shares"] * new_usd_px
    u["x_val"] = float(fx_live)
    u["stock"] = x_buy * (usd_val_now - usd_cost)
    u["fx"] = usd_cost * (fx_live - x_buy)
    u["interaction"] = (usd_val_now - usd_cost) * (fx_live - x_buy)
    u["pnl"] = u["stock"] + u["fx"] + u["interaction"]

# ---------- per-holding Stock/FX decomposition for the cost-basis table ----------
# Reuse the canonical FX-attribution unrealized buckets (Stock + FX + Interaction,
# computed above) as the holdings table's Stock/FX columns. Interaction is folded
# into Stock (the table shows two legs + total, matching the offline dashboard).
# ATTR values are REAL (unscaled); the holdings table is x1.8-scaled, so each leg
# is scaled here. Stock+FX reconciles exactly to each row's P/M.
DECOMP = {}
for r in ATTR["rows"]:
    btk = POS_KEY.get(r["ticker"], r["ticker"])          # cache ticker -> broker name
    u = r["unrealized"]
    # keyed by BOTH names: since position_latest.json supersedes the broker cut, holdings
    # say "CCJ" while POS_KEY maps to "CCJ N", so CCJ's FX leg was silently dropped.
    for _k in {btk, r["ticker"]}:
        DECOMP[_k] = dict(fx=float(u.get("fx") or 0.0) * SCALE,
                          inter=float(u.get("interaction") or 0.0) * SCALE,
                          native=bool(r.get("native")), approx=bool(r.get("approx")))

# FX is the canonical decomposed leg (from the attribution buckets); Stock is the
# residual Total − FX, so each row and the total reconcile to the cent (absorbs the
# tiny Imp×Cto vs shares×avg-cost broker rounding into Stock, where it is negligible).
fx_tot = sum(d["fx"] for tk, d in DECOMP.items()
             if not d["native"] and tk in set(latest["ticker"]))
stock_tot = float(tot_val - tot_cost) - fx_tot
stock_pct = stock_tot / tot_cost * 100.0 if tot_cost else 0.0
fx_pct    = fx_tot / tot_cost * 100.0 if tot_cost else 0.0
print(f"  decomposition: stock {stock_tot:,.0f} ({stock_pct:+.2f}%) | "
      f"fx {fx_tot:,.0f} ({fx_pct:+.2f}%) | reconcile {stock_tot+fx_tot:,.0f} vs P/L {tot_val-tot_cost:,.0f}")

# ---------- FX Attribution panel: rebuilt from the SAME source as the holdings table ----------
# The legacy ms.build_section() renderer was scrapped (2026-06-15 coherence fix): it
# carried its own Realized/Unrealized + "Normal/FX-Impact" framing, a frozen lot cache,
# and a separate currency toggle that fought the new cost-basis model. This panel is
# the canonical 3-way split (Stock + FX + Interaction) of the SAME unrealized P/L shown
# in the Holdings table, so it reconciles to the cent and uses the page's cval() MXN/USD
# toggle and x1.8 scaling uniformly. Stock = Total − FX − Interaction (residual absorbs
# the negligible Imp×Cto-vs-shares×avg-cost broker rounding).
def _cl(v): return "pos" if v >= 0 else "neg"
def build_fxa():
    body = ""
    T_st = T_fx = T_in = 0.0
    for _, r in latest.iterrows():
        tk = r["ticker"]; total = float(r["pm"]); cost = float(r["cost"]) or 1.0
        d = DECOMP.get(tk); is_usd = bool(d) and not d["native"]
        fx = d["fx"] if is_usd else 0.0
        inter = d["inter"] if is_usd else 0.0
        stock = total - fx - inter
        T_st += stock; T_fx += fx; T_in += inter
        appx = " <span class='muted' title='purchase FX estimated (no trade ledger)'>&asymp;</span>" if (d and d.get("approx")) else ""
        em = "<span class='muted'>&mdash;</span>"
        fxc  = f"<span class='{_cl(fx)}'>{cval(fx, signed=True)}</span>" if is_usd else em
        inc  = f"<span class='{_cl(inter)}'>{cval(inter, signed=True)}</span>" if is_usd else em
        body += (f"<tr><td data-s='{tk}'>{tk}{appx}</td>"
                 f"<td data-s='{stock:.2f}' class='n {_cl(stock)}'>{cval(stock, signed=True)}</td>"
                 f"<td data-s='{fx:.2f}' class='n'>{fxc}</td>"
                 f"<td data-s='{inter:.2f}' class='n'>{inc}</td>"
                 f"<td data-s='{total:.2f}' class='n {_cl(total)}'>{cval(total, signed=True)}</td>"
                 f"<td data-s='{total/cost:.6f}' class='n {_cl(total)}'>{total/cost*100:+.2f}%</td></tr>")
    g_tot = T_st + T_fx + T_in
    foot = (f"<tr class='fxa-tot'><td>Portfolio (unrealized)</td>"
            f"<td class='n {_cl(T_st)}'>{cval(T_st, signed=True)}</td>"
            f"<td class='n {_cl(T_fx)}'>{cval(T_fx, signed=True)}</td>"
            f"<td class='n {_cl(T_in)}'>{cval(T_in, signed=True)}</td>"
            f"<td class='n {_cl(g_tot)}'>{cval(g_tot, signed=True)}</td>"
            f"<td class='n {_cl(g_tot)}'>{g_tot/tot_cost*100:+.2f}%</td></tr>")
    return f"""<section class="block" id="fxa-root"><h2>FX Attribution</h2>
<style>#fxa-root table.ptable .n{{text-align:right;font-variant-numeric:tabular-nums}}
#fxa-root tr.fxa-tot td{{font-weight:700;border-top:2px solid #d8d5cf;background:#fbfaf8}}</style>
<p class="note">For each US-dollar holding the unrealized peso P/L splits into
<b>Stock</b> (US price move at the buy-date exchange rate), <b>FX</b> (the peso's
move on the original cost) and a small <b>Interaction</b> cross term. The three sum
exactly to Total = market value &minus; cost &mdash; the same Total (and the same
FX) as the Holdings table, which folds Interaction into its Stock column. Peso-native
holdings (GMEXICO&nbsp;B) carry no FX leg. This is the PESO investor's split: values follow the
currency toggle (in dollars, the same peso amounts at today's rate) and are scaled; the percentages are
exact peso returns. A holding's dollar return, on its cost at each purchase's own rate, is in the Holdings table.
<span class="muted">&asymp; = purchase FX estimated (no trade ticket).</span></p>
<div class="tile" style="padding:0 16px 8px;overflow-x:auto;-webkit-overflow-scrolling:touch">
<table class="ptable" style="min-width:560px"><thead><tr>
<th>Holding</th><th>Stock P/L</th><th>FX P/L</th><th>Interaction</th><th>Total P/L</th><th>Peso return</th>
</tr></thead><tbody>{body}{foot}</tbody></table></div>
<p class="note" style="margin-top:.8rem">Net FX impact this period: <b><span class="cval" data-mxn="{fmts(T_fx)} MXN"
data-usd="{fmts(T_fx / RATE)} USD">{fmts(T_fx)} MXN</span></b>
({T_fx/tot_cost*100:+.2f}% of cost) &mdash; a stronger peso is a drag on dollar holdings.</p>
</section>"""
fxa_section = build_fxa()

# ---------- canonical equity-book accounting (recycled $10M base + MXN money-fund sleeve) ----------
# Source of truth: the broker "Detalle de Portafolio" snapshot (positions + cost
# basis + GBMF2 cash), re-priced live from Yahoo. The book is measured against a
# fixed $10M MXN base with capital recycled through it (Rule 1).
#
#   Total value    = equity market value + MXN money-fund cash sleeve       (Rule 3)
#   Unrealized P/L = market value - broker cost basis              (live mark)
#   Realized  P/L  = (cost basis + cash) - $10M base               (capital recovered
#                                                                    beyond the base)
#   Total Return   = (Total value - base) / base
#
# This decomposition is BLOTTER-FREE on purpose. The previous model defined
# realized = (snapshot cost basis) - (blotter net-invested), which fabricated
# profit whenever the broker's shares disagreed with the blotter — e.g. XLE
# (shares with no recorded trade) booked its entire cost basis as "realized"
# (the XLE anti-pattern, Rule 2). Undocumented adds are buys: they raise cost
# basis only, never P/L.
CAPITAL = BASELINE * SCALE                          # 10M real x1.8 = 18M (scaled display)
# RETIRED 2026-06-15 (Carlos pivot). Everything from here through the sidecar block is
# computed and then THROWN AWAY by the "curve re-frame" below, which reassigns
# ts["total"] / ts["realized_pool"] to market value / cost basis. None of it reaches the
# page. Kept only so the recycled-base curve can be revived.
#
# It is also WRONG, and it prints numbers alarming enough to send a reader chasing a bug
# that does not exist on the site (it did exactly that, 2026-07-09). Two defects:
#   1. BROKER_CASH_RECYCLED = F2 + EFEC24 - deposits assumes the deposit still SITS in
#      F2. The 2026-06-05 external deposit was redeployed into GBMGUBL/GBMDOL, so
#      subtracting it removes the money twice -> the cash sleeve goes NEGATIVE, and
#      _real_now then reads as a large phantom "realized loss".
#   2. tot_cost is shares x `Costo promedio`, which is GROSS of fees. The identity
#      realized = cost + cash - base needs the ALL-IN cost basis.
# Before reviving, take both from the private ledger sidecar (realized_ledger_*.json:
# `cash_recycled_mxn`, `equity_allin_cost_basis_mxn`), whose flow-immune definition never
# touches F2 at all:  cash = BASELINE - all_in_buys + net_sells.
GBMF2_CASH = BROKER_CASH_RECYCLED * SCALE           # equity-sleeve cash, scaled to match
_unr_now   = float(tot_val - tot_cost)              # unrealized = MV - cost basis
_real_now  = float(tot_cost + GBMF2_CASH - CAPITAL) # BROKEN (see above) -- unused
_total_now = float(tot_val + GBMF2_CASH)            # BROKEN (see above) -- unused
_idle_now  = GBMF2_CASH
print(f"  [retired base-curve block, not published] cost {tot_cost:,.0f} | "
      f"MV {tot_val:,.0f} | unrealized {_unr_now:,.0f}"
      + ("  ** cash sleeve negative: F2-minus-deposits is broken, see comment **"
         if BROKER_CASH_RECYCLED < 0 else ""))

# historical curve: BLOTTER-FREE, flow-immune decomposition (fixes the XLE anti-pattern).
# The recycled-$10M base splits into deployed cost basis + idle GBMF2 cash, so the cash
# sleeve at any date is the residual  cash_t = CAPITAL - cost_basis_t. Total book value is
# therefore  equity MV + cash sleeve = CAPITAL + (MV - cost) + realized.  A buy (cost up,
# MV up) and an UNDOCUMENTED add (cost up, MV up) both net to ZERO on the total line, so
# reallocations between the cash and equity sleeves no longer read as +/-20-40% phantom
# "performance" swings. Realized P/L is the snapshot position-drops valued at Yahoo
# (_cumreal), NEVER the blotter: it was the blotter-vs-snapshot disagreement (shares the
# broker holds with no recorded trade) that injected the spurious jumps into the old curve.
# The endpoint is pinned to the canonical broker KPIs so the chart matches the headline.
_unr_series  = _unreal.reindex(ts.index).ffill().fillna(0.0).astype(float)    # MV - cost basis, daily
_real_series = _cumreal.reindex(ts.index).ffill().fillna(0.0).astype(float)   # realized from snapshot drops
_unr_series.iloc[-1]  = _unr_now                    # canonical unrealized at the live point
_real_series.iloc[-1] = _real_now                   # canonical realized   at the live point
ts["realized_pool"] = CAPITAL + _real_series        # capital + locked-in realized
ts["total"] = ts["realized_pool"] + _unr_series     # total book value (flow-immune)
dates = ts.index

# ---------- authoritative offline sidecar override (broker-book curve) ----------
# The private clean-rebuilder (real_curve_generator.py) emits a per-date JSON sidecar
# carrying the LEDGER-reconciled, flow-immune equity-only curve of the REAL broker book
# (equity_only_mxn = base + realized_pnl_cum + unrealized_pnl). When that sidecar is
# present, it REPLACES the Excel/Yahoo-derived curve above so the public chart matches
# the offline Portfolio_REAL_equity_only curve to the cent, re-scaled by the same x1.8
# obfuscation constant used everywhere else on this page. Falls back GRACEFULLY to the
# computed curve if the sidecar is absent or unreadable (the daily refresh never breaks).
# The headline KPI tiles stay live-broker-priced (untouched) — the snapshot-spine curve
# and the daily KPI carry an inherent ~2pt price-source gap by design.
_SIDECAR = paths.cuser("Documents", "CarlosDuarteWebsite", "real_numbers", "real_curve_series.json")
try:
    _sc = json.loads(Path(_SIDECAR).read_text())
    _scpts = _sc.get("points", [])
    if _scpts:
        _base = float(_sc.get("base_mxn", BASELINE))
        _sidx = pd.to_datetime([p["date"] for p in _scpts])
        _stot = pd.Series([float(p["equity_only_mxn"]) for p in _scpts], index=_sidx).sort_index()
        _srea = pd.Series([_base + float(p["realized_pnl_cum"]) for p in _scpts], index=_sidx).sort_index()
        # forward-fill each snapshot value across the daily grid, back-fill the head, scale x1.8
        ts["total"] = (_stot.reindex(ts.index, method="ffill").bfill() * SCALE)
        ts["realized_pool"] = (_srea.reindex(ts.index, method="ffill").bfill() * SCALE)
        print(f"  curve: read offline sidecar (as_of {_sc.get('as_of')}, {len(_scpts)} pts) "
              f"-> DISCARDED by the curve re-frame below (retired 2026-06-15)")
    else:
        print("  curve: sidecar present but has no points -> keeping computed curve")
except FileNotFoundError:
    print(f"  curve: no sidecar ({_SIDECAR}) -> keeping computed (Excel/Yahoo) curve")
except Exception as _scerr:
    print(f"  curve: sidecar read failed ({_scerr}) -> keeping computed curve")

# ---------- curve re-frame v2 (2026-09-22): the peak-base walk supersedes everything ----
# Carlos pivot 2026-06-15 dropped the fixed-base curve for Market Value vs Cost Basis,
# computed here from the Excel spine priced through Yahoo. That computation is now
# RETIRED as a published series for two reasons:
#
#   1. It disagrees with the book. The Yahoo/Excel spine reconstructs positions from
#      snapshot diffs; the blotter walk reconstructs them from the fills themselves and
#      ties to Portfolio_REAL_2026-09-21.xlsx at 0.00 MXN. When two series disagree, the
#      one that reconciles to the broker wins.
#   2. Its USD line was a lie of convenience -- the whole MXN curve divided by ONE rate,
#      today's. A dollar book does not work that way: every purchase converted at its own
#      rate, so the USD cost basis carries the history of the peso (FX_ATTRIBUTION, and
#      adenda 4: one order even flips sign between currencies). The curve below carries a
#      genuine USD series built from the per-fill FX, not a division.
#
# `peak_sidecar.json` is private (real pesos) and is produced by
# portfolio_updates/site_peakbase_2026-09-22/_build/peak_curves.py behind a 19-guard
# battery. If it is missing the build FAILS rather than silently republishing the old
# curve: shipping a series that disagrees with the book is worse than not shipping.
_PKF = paths.cuser("Documents", "CarlosDuarteWebsite", "real_numbers", "peak_sidecar.json")
try:
    PK = json.loads(Path(_PKF).read_text(encoding="utf-8"))
except FileNotFoundError:
    raise SystemExit(f"peak sidecar missing at {_PKF} -- refusing to publish the retired "
                     "Excel/Yahoo curve, which disagrees with the reconciled book")
_pc = pd.DataFrame(PK["curve"])
_pc["d"] = pd.to_datetime(_pc["d"])
_pc = _pc.set_index("d").sort_index()
ts = pd.DataFrame({
    "total":              _pc["mv_mxn"].astype(float) * SCALE,
    "realized_pool":      _pc["cost_mxn"].astype(float) * SCALE,
    "total_usd":          _pc["mv_usd"].astype(float) * SCALE,
    "realized_pool_usd":  _pc["cost_usd"].astype(float) * SCALE,
})
ts["equity"], ts["balance"] = ts["total"], ts["realized_pool"]
dates = ts.index
_MK_WINDOW_START = dates.min()          # the walk starts at the FIRST fill, so no marker
                                        # is orphaned off the head of the curve any more
print(f"  curve: peak-base sidecar ({PK['as_of']}, {len(_pc)} days) | "
      f"base USD {PK['base_usd']:,.2f} / MXN {PK['base_mxn']:,.2f} | "
      f"sidecar P&L/peak {PK['mwrr_usd']*100:.2f}% USD (retired from the page 2026-10-07; "
      f"MWRR is now the IRR, money_weighted.py) | "
      f"TWRR {PK['twrr_usd']*100:.2f}% USD")
# The sidecar chain (mxn_peak -> peak_curves -> guards -> make_site_sidecar) is MANUAL and
# hand-dated; daily_refresh.ps1 never touches it. So the Performance block freezes at the
# sidecar's as_of while the tiles above are marked live. The page stamps that date
# honestly; this line makes the lag visible in the refresh log instead of on Carlos's phone.
_pk_lag = int(np.busday_count(PK["as_of"], pd.Timestamp.today().strftime("%Y-%m-%d")))
if _pk_lag > 1:
    print(f"  WARN peak sidecar STALE: Performance block as of {PK['as_of']}, "
          f"{_pk_lag} business days behind -- rerun site_peakbase chain (WEBSITE_DEPLOY.md)")

# No approved-peak guard any more (2026-10-30, Carlos): the page no longer publishes the peak.
# The book is DCA'd weekly, so a new peak is routine, and since 2026-10-07 no figure divides by it
# (MWRR = IRR, TWRR chain-linked). The sidecar still carries the derived peak; 29 asserts it
# equals the anchor's.

# ---------- per-holding return: it is NOT the same number in both currencies ----------
# The page used one `ret` under a currency toggle, which quietly asserted that a holding's
# return is currency-invariant. It is not. MXN cost is what the pesos bought; USD cost is
# that same purchase at the rate of ITS OWN fill, so the two returns differ by the peso's
# move since entry. On this book the spread runs to 1.84 pp (NVDA: +15.38% USD vs +13.55%
# MXN) and UBER CHANGES SIGN between currencies -- the one place where the reporting
# currency changes the conclusion rather than the magnitude (FX_ATTRIBUTION adenda 4).
# GMEXICOB is peso-quoted: its USD column is a presentation conversion, not exposure.
_RET_BY_TK = {p["ticker"]: p for p in PK.get("positions", [])}
_RET_FLIP = sorted(t for t, p in _RET_BY_TK.items()
                   if not p["native"] and (p["ret_usd"] > 0) != (p["ret_mxn"] > 0))
_RET_GAP = max(((abs(p["ret_usd"] - p["ret_mxn"]), t) for t, p in _RET_BY_TK.items()
                if not p["native"]), default=(0.0, ""))
print(f"  per-holding returns: dual-currency for {len(_RET_BY_TK)} positions | widest gap "
      f"{_RET_GAP[1]} {_RET_GAP[0]*100:.2f} pp | sign flips: {', '.join(_RET_FLIP) or 'none'}")


def _ret_cell(tk, fallback):
    """Return cell that re-reads itself when the currency toggle flips."""
    p = _RET_BY_TK.get(tk)
    if not p:
        return f"{fallback*100:+.2f}%"
    return (f'<span class="cval" data-mxn="{p["ret_mxn"]*100:+.2f}%" '
            f'data-usd="{p["ret_usd"]*100:+.2f}%">{p["ret_mxn"]*100:+.2f}%</span>')



# ---------- charts ----------
# 1. market value vs cost basis (gap = unrealized P&L) -- built further down, next to
#    the ledger merge that feeds its buy/sell markers (search `_MK_SRC`). Everything it
#    needs from here (`ts`, `dates`) is final at this point and is not touched again.

# 1b. drawdown of the time-weighted index (%), range-linked to the value chart
# 2026-10-01: this was drawn on MARKET VALUE (`ts["total"].cummax()`), and market value
# falls whenever the book SELLS. The 2026-09-23 sales took it to -60% "below peak" and the
# June sales to -50% -- a chart that told a stranger the book had lost 60% when it had
# moved cash out. A drawdown is a statement about RETURNS, so it is drawn on the
# time-weighted index (flows removed), the same series the TWRR chart and tiles use.
_twi = {c: (1.0 + _pc[f"twr_{c}"].astype(float)) for c in ("usd", "mxn")}
_dd = {c: (_twi[c] / _twi[c].cummax() - 1.0) * 100.0 for c in _twi}
_ddpct = _dd["usd"]
# Drawdown was drawn in RED, the same token the holdings table spends on a negative
# return. One colour doing two semantic jobs on one page teaches the reader nothing; a
# drawdown chart is ALREADY entirely negative, so the colour carries no information at
# all. Navy, like every other series about this book.
# 2026-11-10 (Carlos: "se pueda segmentar entre mxn y usd, no que los dos esten encimados"): ONE currency at a time.
# Both traces exist; the page's MXN | USD switch shows one (meta = its currency, VIS below). Same style for both.
f1b = go.Figure()
for _c in ("mxn", "usd"):
    f1b.add_scatter(x=dates, y=_dd[_c], mode="lines", name=_c.upper(), meta=_c, visible=(_c == "mxn"),
                    line=dict(color=BLUE, width=1.6), fill="tozeroy",
                    fillcolor=TINT["navy"],
                    hovertemplate="%{x|%d %b %Y} \u00b7 %{y:.2f}%<extra>" + _c.upper() + "</extra>")
_F1B_T = "Drawdown of the decisions (time-weighted, flows removed)"
_F1B_Y = "below prior high, {} (%)"     # the currency shown is named on the y-axis (VIS / TTL below)
f1b.update_layout(title=_F1B_T, yaxis_title=_F1B_Y.format("MXN"), height=260, showlegend=False)
print(f"  drawdown (TWR, flows removed): max {_dd['usd'].min():.2f}% USD / "
      f"{_dd['mxn'].min():.2f}% MXN  (market-value 'drawdown' would read "
      f"{(ts['total'] / ts['total'].cummax() - 1).min() * 100:.2f}%)")

# 2. per-holding return vs portfolio -- NOT currency-independent, see _ret_cell above.
# Bars were coloured green/red by sign. The sign is already given three times over --
# by which side of zero the bar sits on, by the leading +/- in the label, and by the
# sort order -- so the colour was redundant, and it burned the one channel left for
# saying something the reader cannot otherwise see: whether the holding beat the book.
# That is what it encodes now. Navy = ahead of the portfolio, grey = behind it.
#
# The bars, their labels and the reference line all restyle on the currency toggle
# (PFR_* in the JS below), because the ranking itself changes: measured in dollars a
# holding can sit on the other side of the portfolio line from where pesos put it.
_rt = lambda tk, cur: _RET_BY_TK.get(tk, {}).get(f"ret_{cur}", float("nan"))
_PORT = {c: (sum(_RET_BY_TK[t][f"mv_{c}"] for t in _RET_BY_TK)
             / sum(_RET_BY_TK[t][f"cost_{c}"] for t in _RET_BY_TK) - 1.0)
         for c in ("mxn", "usd")} if _RET_BY_TK else {"mxn": port_ret, "usd": port_ret}
lat = latest.assign(_r=[_rt(t, "mxn") for t in latest["ticker"]]).sort_values("_r")
_TK = list(lat["ticker"])
PFR = {c: [_rt(t, c) * 100 for t in _TK] for c in ("mxn", "usd")}
PFR_TXT = {c: [f"{v:+.2f}%" for v in PFR[c]] for c in ("mxn", "usd")}
PFR_COL = {c: [BLUE if v / 100 >= _PORT[c] else "#b6bec8" for v in PFR[c]]
           for c in ("mxn", "usd")}
f2 = go.Figure(go.Bar(x=PFR["mxn"], y=_TK, orientation="h",
                      marker_color=PFR_COL["mxn"],
                      text=PFR_TXT["mxn"], textposition="outside",
                      textfont=dict(family=MONO, size=10),
                      hovertemplate="%{y} · %{x:.2f}%<extra></extra>"))
f2.add_vline(x=_PORT["mxn"] * 100, line=dict(color=INK, dash="dash"))
f2.add_annotation(x=_PORT["mxn"] * 100, y=1.0, yref="paper", yanchor="bottom",
                  xanchor="left", showarrow=False, name="portline",
                  text=f"portfolio {_PORT['mxn']*100:+.2f}%",
                  font=dict(family=SANS, size=10, color=INK))
f2.update_layout(title="Which holdings are carrying the book, and which are not",
                 xaxis_title="return since cost (%)")
# Same outside-label headroom as pf-alloc below, but this one diverges around 0,
# so both ends need padding -- the extreme bar sits at whichever end is longer.
# Range covers BOTH currencies so the axis does not jump when the toggle flips; a moving
# axis makes two views look more different than they are.
_all = PFR["mxn"] + PFR["usd"]
_lo, _hi = min(0.0, min(_all)), max(0.0, max(_all))
_pad = max(1.0, (_hi - _lo) * 0.26)
f2.update_xaxes(range=[_lo - _pad, _hi + _pad])

# 3. allocation (currency-independent)
al = latest.sort_values("weight")
f3 = go.Figure(go.Bar(x=al["weight"] * 100, y=al["ticker"], orientation="h",
                      marker_color=BLUE,
                      text=[f"{w*100:.2f}%" for w in al["weight"]],
                      textposition="outside",
                      textfont=dict(family=MONO, size=10),
                      hovertemplate="%{y} · %{x:.2f}% of the book<extra></extra>"))
f3.update_layout(title="How concentrated the book is",
                 xaxis_title="% of stock portfolio")
# textposition="outside" writes the label PAST the end of the longest bar, and
# fixedrange=True stops Plotly from auto-expanding the axis to make room -- so at
# a 283px mobile width the top label ("25.07%") ran 22px past the plot and was
# clipped by .tile{overflow:hidden}. Reserve the headroom in the range instead of
# switching to textposition="auto", which would move labels inside on desktop too.
f3.update_xaxes(range=[0, float(al["weight"].max()) * 100 * 1.34])

# ---------- anonimizacion de trades (regla Carlos, 2026-09-23) ----------
# Que ningun precio, titulo ni fecha publicados coincidan con un extracto del broker,
# SIN mover un solo agregado. Mecanica completa en PORTFOLIO_REAL_RENDERER.md.
#
#   j = 1 + eps   determinista en [-_ANON_SPAN, +_ANON_SPAN]
#   precio_pub = precio x j ;  shares_pub = shares x SCALE / j
#   => el producto -- y por tanto MV, P/L y todo ratio -- queda EXACTAMENTE igual.
#
# ⚠️ La receta literal del brief (precio x1.8 Y shares escaladas) no cierra: daria MV
# x3.24, y forzar MV a x1.8 con precio x1.8 exigiria publicar los TITULOS REALES, que es
# peor -- titulos reales mas un extracto reconcilian de inmediato.
#
# 🔴 Esto NO es confidencialidad: el repo es publico y la semilla esta en esta linea.
# Sube la barra contra el cruce CASUAL, no contra quien lea el codigo.
_ANON_SEED = "ltcma-trade-anon-v1"
_ANON_MIN  = 0.0015                    # |eps| minimo 0.15% -- nada se publica casi sin mover
_ANON_SPAN = 0.0030                    # |eps| maximo 0.30%
_ANON_HARDCAP = 0.005                  # guard: ningun trade puede moverse mas de 0.5%


def _anon_u(key):
    import hashlib
    return int.from_bytes(hashlib.blake2b(
        (_ANON_SEED + "|" + str(key)).encode("utf-8"), digest_size=8).digest(), "big")


def _anon_j(t, sh, px):
    """Multiplicador de precio: |eps| uniforme en [_ANON_MIN, _ANON_SPAN] = [0.15%, 0.30%].

    Banda MINIMA a proposito (Carlos, 2026-09-23): lo justo para que ningun precio
    publicado coincida con el del extracto, y lo bastante chico para no tocar la lectura
    del trade. La zona muerta existe porque una banda uniforme desde 0 deja sorteos casi
    nulos -- la primera version movio un precio apenas en el segundo decimal, un 0.014% que a
    efectos de cruce es el mismo precio.

    Los TITULOS NO se tocan (solo llevan SCALE), asi que shares_pub x precio_pub queda a
    <=0.30% del importe escalado del fill.
    """
    u = _anon_u("p|%s|%.4f|%g" % (t, px, sh)) / float(1 << 64)
    mag = _ANON_MIN + u * (_ANON_SPAN - _ANON_MIN)      # |eps| en [MIN, SPAN]
    sgn = 1.0 if _anon_u("s|%s|%.4f|%g" % (t, px, sh)) & 1 else -1.0
    return 1.0 + sgn * mag


def _anon_date(d, k):
    """Corrimiento de EXACTAMENTE un dia habil, hacia adelante o atras.

    Un dia mueve el TWRR/MWRR contra SPY de forma despreciable en la misma ventana; +/-3
    (la primera version) empezaba a re-ordenar operaciones cercanas entre si.
    """
    u = _anon_u("d|%s|%s" % (d, k))
    mag = 1
    sgn = 1 if (u >> 17) & 1 else -1
    # pd.Timestamp, NO datetime.date: _eq_at compara contra un DatetimeIndex y una
    # date cruda levanta TypeError.
    return pd.Timestamp(np.busday_offset(np.datetime64(pd.Timestamp(d).date(), "D"),
                                         sgn * mag, roll="forward"))


# ---------- holdings table ----------
# ANONIMIZACION (2026-09-23, extension): el `Costo promedio` tambien se jitteriza.
# Era la tercera superficie reconciliable y la mas directa de todas: el `Detalle de
# Portafolio` del broker trae literalmente una columna `Costo promedio`, y aqui el
# factor SCALE se CANCELA (cost y shares van ambos escalados, asi que cost/shares es el
# costo por accion REAL) -- coincidia al centavo con el XLSX privado.
#
# Llave `c|...`, distinta de la `p|...` de los precios de trade, para que un mismo
# ticker no reciba el mismo desplazamiento en las dos tablas.
#
# La identidad VISIBLE de la tabla se preserva recalculando la columna Cost desde el
# avg_cost ya jitterizado, y el TOTAL se suma de esa columna. `tot_cost` (real) se deja
# intacto para todo lo demas: los porcentajes de FX Attribution y el combined return lo
# siguen usando como denominador, y el sidecar del benchmark ni se toca.
def _anon_c(t, sh, ac):
    u = _anon_u("c|%s|%.4f|%g" % (t, ac, sh)) / float(1 << 64)
    mag = _ANON_MIN + u * (_ANON_SPAN - _ANON_MIN)
    sgn = 1.0 if _anon_u("cs|%s|%.4f|%g" % (t, ac, sh)) & 1 else -1.0
    return 1.0 + sgn * mag


latest["_ac_j"] = [float(a) * _anon_c(t, s, float(a))
                   for t, s, a in zip(latest["ticker"], latest["shares"],
                                      latest["Costo promedio"])]
latest["_cost_j"] = latest["_ac_j"] * latest["shares"]     # Cost = Avg Cost x Shares
_tot_cost_disp = float(latest["_cost_j"].sum())            # el TOTAL suma de la columna
_ac_drift = [(t, float(a), float(b))
             for t, a, b in zip(latest["ticker"], latest["Costo promedio"], latest["_ac_j"])
             if abs(b / a - 1.0) > _ANON_HARDCAP]
if _ac_drift:
    raise SystemExit("ANON GUARD FAILED: Avg Cost fuera de +/-%.2f%% -> %s"
                     % (100 * _ANON_HARDCAP, _ac_drift[:5]))
print("  avg-cost jitter: %d posiciones | |eps| medio %.3f%% | Cost total display %s "
      "(real %s, drift %+.3f%%)"
      % (len(latest),
         100 * sum(abs(float(b) / float(a) - 1) for a, b in
                   zip(latest["Costo promedio"], latest["_ac_j"])) / len(latest),
         f"{_tot_cost_disp:,.0f}", f"{tot_cost:,.0f}",
         100 * (_tot_cost_disp / tot_cost - 1)))

def _cls2(v_mxn, v_usd, extra=""):
    """class + both currencies' sign classes; setCurrency() swaps them (a dollar P/L or return can change sign)."""
    a, b = _cl(v_mxn), _cl(v_usd)
    return f"class='{(extra + ' ' + a).strip()}' data-cls-mxn='{a}' data-cls-usd='{b}'"


rows = ""
_H_USD = {"cost": 0.0, "pl": 0.0}                           # TOTAL row, dollar side
for _, r in latest.iterrows():
    _p = _RET_BY_TK.get(r["ticker"], {})
    rc = _cls2(_p.get("ret_mxn", r["ret"]), _p.get("ret_usd", _p.get("ret_mxn", r["ret"])))
    _d = DECOMP.get(r["ticker"])
    _is_usd = bool(_d) and not _d["native"]
    _fx_v = _d["fx"] if _is_usd else 0.0
    _stock_v = float(r["pm"]) - _fx_v                       # Stock = Total − FX (reconciles per row)
    # Dollar view (2026-12-02): cost at each fill's OWN rate -- the walk's per-position cost_usd -- with this row's
    # avg-cost jitter, so Avg Cost x Shares = Cost holds in dollars too; dollar P/L = value - cost, all of it
    # "stock" (a dollar holder has no peso leg). Peso cost / today's rate (plain cval) gave Value/Cost = the PESO
    # return in dollars: HD read +20.6% against its true +4.75%.
    if _p.get("cost_usd") and float(_p.get("shares") or 0) > 0 and float(r["Costo promedio"]):
        _k = float(r["shares"]) / float(_p["shares"])                       # display scale (x1.8 here)
        _ac_usd = float(_p["cost_usd"]) / float(_p["shares"]) * float(r["_ac_j"]) / float(r["Costo promedio"])
        _cost_usd = _ac_usd * float(r["shares"])                            # the Cost column, jittered like MXN
        _pl_usd = float(r["value"]) / RATE - float(_p["cost_usd"]) * _k     # on the exact cost, like the peso pm
    else:                                                   # no walk row: the old translation, flagged by the print
        _ac_usd, _cost_usd = float(r["_ac_j"]) / RATE, float(r["_cost_j"]) / RATE
        _pl_usd = float(r["pm"]) / RATE
        print(f"  ** WARN holdings: {r['ticker']} has no per-fill USD cost in the sidecar -- USD = MXN / today's rate")
    _H_USD["cost"] += _cost_usd
    _H_USD["pl"] += _pl_usd
    if _is_usd:
        _fxc = "pos" if _d["fx"] >= 0 else "neg"
        _fx_cell = f"<span class='{_fxc}'>{cval_usd(_d['fx'], None, signed=True)}</span>"
        _fx_sort = f"{_d['fx']:.2f}"
        _approx = " <span class='muted' title='purchase FX estimated (no trade ledger)'>&asymp;</span>" if _d["approx"] else ""
    else:
        _fx_cell = "<span class='muted'>&mdash;</span>"; _fx_sort = "0"; _approx = ""
    # data-s = raw sort keys (currency-independent), read by the sort/filter JS
    rows += (f"<tr><td data-s='{r['ticker']}'>{r['ticker']}{_approx}</td>"
             f"<td data-s='{r['shares']:.4f}'>{fmt_sh(r['shares'])}</td>"
             f"<td data-s='{r['_ac_j']:.6f}'>{cval_usd(r['_ac_j'], _ac_usd, 2)}</td>"
             f"<td data-s='{r['Precio mercado']:.6f}'>{cval(r['Precio mercado'], 2)}</td>"
             f"<td data-s='{r['_cost_j']:.2f}'>{cval_usd(r['_cost_j'], _cost_usd)}</td>"
             f"<td data-s='{r['value']:.2f}'>{cval(r['value'])}</td>"
             f"<td data-s='{_stock_v:.2f}' {_cls2(_stock_v, _pl_usd)}>{cval_usd(_stock_v, _pl_usd, signed=True)}</td>"
             f"<td data-s='{_fx_sort}'>{_fx_cell}</td>"
             f"<td data-s='{r['pm']:.2f}' {_cls2(r['pm'], _pl_usd)}>{cval_usd(r['pm'], _pl_usd, signed=True)}</td>"
             f"<td data-s='{r['ret']:.6f}' {rc}>{_ret_cell(r['ticker'], r['ret'])}</td></tr>")

# ---------- realized P&L since inception (ledger-based, date-aware, FX-decomposed) ----------
# Ported from the offline cost-basis dashboard so the public page's realized figures
# match it and reconcile with the unrealized decomposition above. Source: the GBM
# "Historial de Transacciones" ledger + dated broker snapshots in the archive.
#
# GBM re-exports the same fills under shifted value dates, so the ledger is assembled
# from named exports with explicit non-overlapping roles -- never glob+union, which
# double-counts. The 24-Apr batch appears again as a "27-Apr" batch in export
# ...549357, and 12-Jun AMAT appears in three files. Export ...238707 is the canonical
# calendar: it dates the SOXX fills 29-Apr, matching the authoritative window file,
# where ...549357 says 30-Apr.
#
# VGT/VUG are held out of the 24-Apr batch: their 6:1 split re-based shares on exactly
# that date (price 04-20), so cost basis there is ambiguous. The other names in the
# batch have no split and a clean 04-24 broker snapshot to price against.
_ARCH  = paths.cuser("Documents", "GBM_Account_Archive")
_HISTD = os.path.join(_ARCH, "transactions_historial")
_HISTF = os.path.join(_HISTD, "GBM_Historial_Transacciones_2026-04-28_to_2026-06-15.csv")
_APRF  = os.path.join(_HISTD, "GBM_Homebroker_Historial_de_Transacciones_1779481238707.csv")
_JUNF  = os.path.join(_HISTD, "GBM_Homebroker_Historial_de_Transacciones_JUN_2026.csv")
_FEBF  = os.path.join(_HISTD, "GBM_Homebroker_Historial_de_Transacciones_1774471069759.csv")
_MARF  = os.path.join(_HISTD, "GBM_Homebroker_Historial_de_Transacciones_1774471093585.csv")
_JULF  = os.path.join(_HISTD, "GBM_Homebroker_Historial_de_Transacciones_2026-06-29_to_2026-07-24.csv")
_AUGF  = os.path.join(_HISTD, "GBM_Homebroker_Historial_de_Transacciones_2026-07-06_to_2026-08-05.csv")
_APR_NO_SPLIT = {"MSFT", "AMZN", "GOOGL", "QQQ"}   # 24-Apr batch, ex-VGT/VUG
_D = lambda y,m,d: pd.Timestamp(y,m,d)
_RMON  = {"ene":1,"feb":2,"mar":3,"abr":4,"may":5,"jun":6,"jul":7,"ago":8,"sep":9,
          "oct":10,"nov":11,"dic":12,"jan":1,"apr":4,"aug":8,"dec":12}
def _rnum(s):
    s = str(s).replace("$","").replace(",","").replace("(","-").replace(")","").strip()
    try: return float(s)
    except ValueError: return 0.0
def _rdate(s):
    s = str(s).strip().lower()
    try:
        if "/" in s: d,m,y = s.split("/"); return pd.Timestamp(int(y), _RMON.get(m[:3],1), int(d))
        if "-" in s: d,m,y = s.split("-"); yr=int(y); yr=yr+2000 if yr<100 else yr; return pd.Timestamp(yr, _RMON.get(m[:3],1), int(d))
    except Exception: return None
    return None
_rtk = _norm_ticker            # ledger key normalisation, shared with the holdings snapshot
def _rsnapdate(p):
    import re as _re3
    m = _re3.search(r"(\d{13})", os.path.basename(p))
    return pd.Timestamp(int(m.group(1)), unit="ms") if m else None
_rcost = {}
for _sp in _rg.glob(os.path.join(_ARCH, "portfolio_snapshots", "GBM_Homebroker_Detalle_de_Portafolio_*.csv")):
    _sd = _rsnapdate(_sp)
    if _sd is None: continue
    try:
        _sect = None
        with open(_sp, encoding="utf-8-sig", errors="replace") as _fh:
            for _row in _csv.reader(_fh):
                if not _row: continue
                h = _row[0].strip()
                if h in ("Mercado de Capitales Nacional", "Mercado de Capitales Global (SIC)"):
                    _sect = "eq"; continue
                if len(_row) == 1: _sect = None; continue
                if _sect == "eq" and h not in ("Emisora/Fondo", "") and len(_row) >= 3:
                    _c = _rnum(_row[2])
                    if _c > 0: _rcost.setdefault(_rtk(h), []).append((_sd, _c))
    except OSError:
        continue
for _t in _rcost: _rcost[_t].sort()
def _costasof(t, when):
    lst = _rcost.get(t)
    if not lst: return None
    best = None
    for d,c in lst:
        if d <= when: best = c
        else: break
    return best if best is not None else lst[0][1]
try:
    _fxh = yf.Ticker("MXN=X", session=ys.SESSION).history(start="2026-03-15", end="2026-06-16",
                                                           auto_adjust=False)
    _fxpts = sorted((d.date(), float(c)) for d,c in zip(_fxh.index, _fxh["Close"]))
except Exception:
    _fxpts = []
def _fxat(dt):
    day = dt.date() if hasattr(dt, "date") else dt
    if not _fxpts: return fx_live
    v = _fxpts[0][1]
    for d,c in _fxpts:
        if d <= day: v = c
        else: break
    return v
def _ledger_rows(path):
    """Yield (kind, ticker, date, shares, price) for one export; [] if unreadable."""
    if path is _DM:                       # the pipe-delimited family, deduped as one source
        return iter(_dm_rows())
    return _ledger_rows_hist(path)


def _ledger_rows_hist(path):
    """The comma-delimited 'Historial de Transacciones' export."""
    try:
        with open(path, encoding="utf-8-sig") as _fh:
            for _row in _csv.reader(_fh):
                if not _row or len(_row) < 12 or _row[0].strip() == "Emisora": continue
                d = _rdate(_row[1])
                if d is None: continue
                if "Compra de Acciones" in _row[3]:
                    yield ("buy", _rtk(_row[0]), d, _rnum(_row[4]), _rnum(_row[5]))
                elif "Venta de Acciones" in _row[3]:
                    yield ("sell", _rtk(_row[0]), d, _rnum(_row[4]), _rnum(_row[5]))
    except OSError:
        return


# ---------- the "DetalleMovimientos" export family (pipe-delimited) ----------
# GBM's newer export. Different separator, different column names, and it PAGINATES: the
# 31-Aug pull came as eight files that overlap each other, and the 21-Sep pull repeats
# history again. So these cannot be given disjoint calendar slices the way the Historial
# exports are -- the overlap is WITHIN the family.
#
# The dedup is the MAX-over-pages construction from the offline consolidator (reference
# GBM_PORTFOLIO rule 4): a fill is keyed on (instrument, side, shares, net, settle) and the
# family contributes the HIGHEST count any single page shows for that key, never the sum.
# Genuine same-second partial fills therefore survive, while a fill repeated across pages is
# counted once. Summing would double-count; set-dedup would erase real partials.
_DM = "__detalle_movimientos__"           # sentinel source id, not a path
_DMF = [os.path.join(_HISTD, "DetalleMovimientos_228128_31082026_p%d.csv" % i) for i in range(8)]
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_21092026.csv")]
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_23092026.csv")]   # de-risk 23-sep: 5 ventas (QQQ/VGT/VUG/SOXX x2). Alimentar el walk, NO aflojar guards.
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_07102026.csv")]   # 01-oct: BIL buy, NVDA + XLE sells (an XLE row says Cancelada but has shares assigned = fill)
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_20261021.csv")]   # 13-oct VUG buy, 16-oct DCA QQQ/VGT/VUG/SOXX (SOXX filled in partials)
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_20261030.csv")]   # 23-oct DCA + XLE trim, 29-oct AAPL/IBM sells + GOOGL buy (one row says Cancelada = fill), 30-oct DCA
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_20261109.csv")]   # 05-nov DCA (SOXX in post-split units, after its 3:1 split that day)
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_20261120.csv")]   # 11-nov NVDA buy, LLY + COST sold out; 20-nov DCA QQQ/VGT/VUG/SOXX
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_20261202.csv")]   # earlier export (fills: see the private walk notes)
_DMF += [os.path.join(_HISTD, "DetalleMovimientos_228128_20261216.csv")]   # newest export (fills: see the private walk notes)
_DM_CACHE = None


def _dm_fill_px(r, sh):
    """The price a fill EXECUTED at: Importe bruto / Titulos asignados (= the row's `Costo promedio`).
    `Precio de la orden` is the ORDER's price -- for a limit order, the limit, and limit orders often fill
    better than it. The older Historial exports already carry the executed price, so this puts both
    families on one convention (2026-11-27).
    Display only: cost and P&L come from the net amount. Falls back to the order price for a row with no gross."""
    gross = _rnum(r.get("Importe bruto"))
    return round(gross / sh, 6) if sh > 0 and gross > 0 else _rnum(r.get("Precio de la orden"))


def _dm_rows():
    global _DM_CACHE
    if _DM_CACHE is not None:
        return _DM_CACHE
    import collections as _c
    per_page, dropped = [], 0
    for _f in _DMF:
        bucket = _c.defaultdict(list)
        try:
            with open(_f, encoding="utf-8-sig", errors="replace") as _fh:
                _lines = _fh.read().splitlines()
        except OSError:
            continue
        if len(_lines) < 3:
            continue
        _hdr = _lines[1].split("|")
        for _ln in _lines[2:]:
            if not _ln.strip():
                continue
            r = dict(zip(_hdr, _ln.split("|")))
            if r.get("Movimiento") not in ("Buy", "Sell"):
                continue
            sh, net = _rnum(r.get("Titulos asignados")), _rnum(r.get("Importe Neto"))
            if sh <= 0 or net <= 0 or not (r.get("Liquidacion") or "").strip():
                continue
            d = (r.get("Instruccion") or "").strip().split(" ")[0]
            if "/" not in d:
                continue
            _dd, _mm, _yy = d.split("/")
            key = (r["Instrumento"].strip(), r["Movimiento"], r["Titulos asignados"].strip(),
                   r["Importe Neto"].strip(), r["Liquidacion"].strip())
            bucket[key].append(("buy" if r["Movimiento"] == "Buy" else "sell",
                                _rtk(r["Instrumento"]),
                                pd.Timestamp(int(_yy), int(_mm), int(_dd)),
                                sh, _dm_fill_px(r, sh)))
        per_page.append(bucket)
    merged = {}
    for bucket in per_page:
        for k, rs in bucket.items():
            if len(rs) > len(merged.get(k, [])):
                merged[k] = rs
            dropped += len(rs)
    out = [row for rs in merged.values() for row in rs]
    dropped -= len(out)
    out.sort(key=lambda r: (r[2], 0 if r[0] == "buy" else 1, r[1]))
    print(f"  DetalleMovimientos family: {len(out)} fills from {len(per_page)} pages "
          f"({dropped} cross-page duplicates collapsed)")
    _DM_CACHE = out
    return out

# Each (export, kind) owns a disjoint slice of the calendar. Anything outside its slice
# is another export's responsibility, so no fill is counted twice.
_SELL_SRC = [
    (_MARF,  lambda t, d: d <  _D(2026,4,24)),                                  # 17-Mar VGT (pre-spine)
    (_APRF,  lambda t, d: _D(2026,4,24) <= d < _D(2026,4,29)),                  # 24-Apr batch
    (_HISTF, lambda t, d: _D(2026,4,29) <= d <= _D(2026,6,15)),                 # 04-29 .. 06-12 core
    (_JUNF,  lambda t, d: _D(2026,6,15) <  d <  _D(2026,7,1)),                  # 18-Jun batch
    (_JULF,  lambda t, d: _D(2026,7,1)  <= d <= _D(2026,7,24)),                 # 16-Jul MELI, 24-Jul LMT
    (_AUGF,  lambda t, d: _D(2026,7,24) <  d <= _D(2026,8,5)),                  # 27-Jul AMZN+MA, 28-Jul JPM
    (_DM,    lambda t, d: d >  _D(2026,8,5)),                                   # 17-Sep ORCL/META, 18-Sep MSFT
]
_BUY_SRC = [                                                                    # _xbuy weighting only
    (_FEBF,  lambda t, d: d <  _D(2026,3,1)),
    (_MARF,  lambda t, d: _D(2026,3,1)  <= d < _D(2026,3,24)),
    (_APRF,  lambda t, d: _D(2026,3,24) <= d < _D(2026,4,28)),
    (_HISTF, lambda t, d: _D(2026,4,28) <= d <= _D(2026,6,9)),
    (_JUNF,  lambda t, d: _D(2026,6,9)  <  d <= _D(2026,8,5)),
    (_DM,    lambda t, d: d >  _D(2026,8,5)),          # 13-Aug basket, 19-Aug VUG, 01-Sep QQQ
]
_lbuys, _lsells, _prov = {}, [], {}
for _src, _keep in _BUY_SRC:
    for _k, _t, _d, _sh, _px in _ledger_rows(_src):
        if _k == "buy" and _keep(_t, _d):
            _lbuys.setdefault(_t, []).append((_d, _sh))
for _src, _keep in _SELL_SRC:
    for _k, _t, _d, _sh, _px in _ledger_rows(_src):
        if _k != "sell" or not _keep(_t, _d): continue
        _lsells.append({"t": _t, "d": _d, "sh": _sh, "px": _px})
        _prov.setdefault((_t, _d, _sh, _px), []).append(os.path.basename(_src))

# A fill reachable from two exports means the slices overlap -> realized P&L inflates
# silently. Same trade on two nearby dates means a shifted re-export slipped through.
_dupe = {k: v for k, v in _prov.items() if len(set(v)) > 1}
if _dupe:
    raise SystemExit("LEDGER GUARD: fill claimed by >1 export -> " + repr(_dupe))
_shift = [(a, b) for a in _prov for b in _prov
          if a < b and a[0] == b[0] and a[2] == b[2] and a[3] == b[3]
          and 0 < abs((a[1] - b[1]).days) <= 5]
if _shift:
    raise SystemExit("LEDGER GUARD: same ticker/shares/price on two nearby dates "
                     f"(shifted re-export?) -> {_shift}")
print(f"  ledger: {len(_lsells)} sell fills from {len(_SELL_SRC)} exports, "
      f"{sum(len(v) for v in _lbuys.values())} buy fills from {len(_BUY_SRC)}")

# ---------- trade markers on the equity curve (canonical fill merge) ----------
# Replaces data/blotter_clean.csv, which froze at 2026-05-19 (see the note where the
# curve window is captured). Same disjoint-calendar-partition discipline as _SELL_SRC,
# but covering BOTH sides: each export owns one slice of the calendar, anything outside
# it belongs to another export, so no fill can be counted twice or silently dropped.
# _BUY_SRC is NOT reused -- its last slice is open-ended (`d > 09-Jun`) and its MARF
# slice overlaps _APRF, which is harmless for the FX weighting it feeds and wrong for a
# marker set. It is also left untouched on purpose: it feeds `_xbuy`, which prices the
# realized FX leg. No accounting input changes here; this block only renders.
_MK_SRC = [
    (_FEBF,  lambda d: d <  _D(2026, 3, 1)),                     # 13-Feb .. 26-Feb
    (_MARF,  lambda d: _D(2026, 3, 1)  <= d <  _D(2026, 3, 24)), # 12-Mar .. 23-Mar
    (_APRF,  lambda d: _D(2026, 3, 24) <= d <  _D(2026, 4, 28)), # 26-Mar, 24-Apr
    (_HISTF, lambda d: _D(2026, 4, 28) <= d <= _D(2026, 6, 15)), # 28-Apr .. 12-Jun
    (_JUNF,  lambda d: _D(2026, 6, 15) <  d <  _D(2026, 7, 1)),  # 18-Jun .. 25-Jun
    (_JULF,  lambda d: _D(2026, 7, 1)  <= d <= _D(2026, 7, 24)), # 02-Jul .. 24-Jul
    (_AUGF,  lambda d: _D(2026, 7, 24) <  d <= _D(2026, 8, 5)),  # 27-Jul .. 28-Jul
    (_DM,    lambda d: d >  _D(2026, 8, 5)),                     # 13-Aug .. 18-Sep
]
_mkf, _mkprov = [], {}
for _src, _keep in _MK_SRC:
    for _k, _t, _d, _sh, _px in _ledger_rows(_src):
        if _sh <= 0 or not _keep(_d):
            continue
        _mkf.append((_k, _t, _d, _sh, _px))
        _mkprov.setdefault((_k, _t, _d, _sh, _px), []).append(os.path.basename(_src))

# Same two guards the realized merge runs, for the same reasons: a fill reachable from
# two exports means the slices overlap; the same trade on two nearby dates means a
# shifted re-export slipped through. Either one puts a phantom marker on the chart.
_mkdupe = {k: sorted(set(v)) for k, v in _mkprov.items() if len(set(v)) > 1}
if _mkdupe:
    raise SystemExit("MARKER GUARD: fill claimed by >1 export -> " + repr(_mkdupe))
_mkshift = [(a, b) for a in _mkprov for b in _mkprov
            if a < b and a[0] == b[0] and a[1] == b[1] and a[3] == b[3] and a[4] == b[4]
            and 0 < abs((a[2] - b[2]).days) <= 5]
if _mkshift:
    raise SystemExit("MARKER GUARD: same side/ticker/shares/price on two nearby dates "
                     f"(shifted re-export?) -> {_mkshift}")
# Cross-check against the canonical realized merge. The two partitions are built
# independently and must agree on the sell set to the fill; if they ever diverge, one
# of them is wrong and the chart would be telling a different story than the P&L table.
_mksell = sorted((t, d, sh, px) for k, t, d, sh, px in _mkf if k == "sell")
_lsx    = sorted((s["t"], s["d"], s["sh"], s["px"]) for s in _lsells)
if _mksell != _lsx:
    raise SystemExit(f"MARKER GUARD: marker merge sees {len(_mksell)} sell fills, the "
                     f"realized merge sees {len(_lsx)} -- the two partitions disagree")

# Aggregate to one row per (date, side, ticker), then walk the whole history once to
# tag the two events a reader actually looks for: the first buy of a name (NEW) and the
# sale that takes it to zero (CLOSE). Both are derived from the fills, never asserted.
_agg = {}
for _k, _t, _d, _sh, _px in _mkf:
    _a = _agg.setdefault((_d, _k, _t), {"sh": 0.0, "mxn": 0.0})
    _a["sh"] += _sh
    _a["mxn"] += _sh * _px
_seen, _net, _tag = set(), {}, {}
for _key in sorted(_agg):
    _d, _k, _t = _key
    _a, _n0 = _agg[_key], _net.get(_t, 0.0)
    _g = " NEW" if (_k == "buy" and _t not in _seen) else ""
    _seen.add(_t)
    _n1 = _n0 + (_a["sh"] if _k == "buy" else -_a["sh"])
    _net[_t] = _n1
    if _k == "sell" and _n0 > 0.5 and abs(_n1) < 0.5:
        _g = " CLOSE"
    _tag[_key] = _g

# One marker per day+side. Per-FILL markers would stack 150+ points on ~40 distinct
# x-values at the identical y (the curve is daily), so they would render as one blob
# with five sixths of them unhoverable -- day+side is the finest granularity the chart
# can actually show, and every fill still appears in that day's hover.
# 2026-11-10 round 1 (review DC-3): a marker's DOLLAR amount is each fill's pesos at that fill's OWN rate. The peak
# sidecar walks every fill at its executed USD/MXN (net_mxn / net_usd; the USD cost basis steps by exactly those
# dollars), so the hover in USD now agrees with the per-fill-FX capital line it sits on (chart 6) instead of dividing
# by today's rate. Lookup: the sidecar's fills of that day, side and name; else of that day and side; else the walk's
# daily rate (`fx` of the curve). Rates are public information; nothing new is published (the scaled USD cost series
# already steps by these amounts).
_FXG, _FXDAY = {}, {}
for _m in PK["markers"]:
    _d0 = pd.Timestamp(_m["d"])
    for _kk, _tb in (((_d0, _m["side"], _nk(_m["t"])), _FXG), ((_d0, _m["side"]), _FXDAY)):
        _acc = _tb.setdefault(_kk, [0.0, 0.0])
        _acc[0] += float(_m["net_mxn"])
        _acc[1] += float(_m["net_usd"])
_FXCURVE = _pc["fx"].astype(float)
_FXSRC = {"fill": 0, "day": 0, "curve": 0}


def _fill_fx(_d, _k, _t):
    for _kk, _tb, _src in (((pd.Timestamp(_d), _k, _nk(_t)), _FXG, "fill"), ((pd.Timestamp(_d), _k), _FXDAY, "day")):
        _acc = _tb.get(_kk)
        if _acc and _acc[1]:
            _FXSRC[_src] += 1
            return _acc[0] / _acc[1]
    _s = _FXCURVE[_FXCURVE.index <= pd.Timestamp(_d)]
    _FXSRC["curve"] += 1
    return float(_s.iloc[-1]) if len(_s) else float(_FXCURVE.iloc[0])


_MKDAY, _MKFX = {}, {}
for _key in sorted(_agg):
    _d, _k, _t = _key
    _a = _agg[_key]
    _r = _MKDAY.setdefault((_d, _k), {"mxn": 0.0, "usd": 0.0, "lines": []})
    _fxl = _fill_fx(_d, _k, _t)
    _MKFX[(_d, _k, _t + _tag[_key])] = _fxl
    _r["mxn"] += _a["mxn"]
    _r["usd"] += _a["mxn"] / _fxl
    _r["lines"].append((_a["mxn"], _t + _tag[_key], _a["sh"], _a["mxn"] / _a["sh"]))
print(f"  marker FX: {_FXSRC['fill']} name-day(s) at the sidecar fill's own rate, {_FXSRC['day']} at that day's fills, "
      f"{_FXSRC['curve']} at the walk's daily rate")

def _eq_at(_dt, _col="total"):
    _s = ts[_col][ts.index <= _dt]
    return float(_s.iloc[-1]) if len(_s) else None

# CONFIDENTIALITY: shares and peso amounts are scaled here, once, exactly like every
# other figure on this page (see the module docstring). Publishing RAW fill shares next
# to the scaled holdings table would hand the reader the ratio and invert the whole
# page -- which is what the retired blotter hover did.
# 2026-09-23: los per-share prices YA NO son exactos. Llevan el jitter determinista
# `_anon_j` y los titulos su inverso, de modo que shares_pub x precio_pub sigue siendo
# el importe escalado y el hover reconcilia internamente, pero ni el precio ni el
# conteo de titulos coinciden ya con un extracto del broker.
_MK_DROPPED = sorted({_d for (_d, _k) in _MKDAY if _d < _MK_WINDOW_START})
_MK_LINECAP = 6
_amax = max([_r["mxn"] for (_d, _k), _r in _MKDAY.items()
             if _d >= _MK_WINDOW_START] or [1.0])
def _mk_txt(_d, _k, _r, _cur):
    """Hover body. `x unified` already prints the date as the box header. USD: each fill at its own rate (DC-3)."""
    _hd = ("▲ Buy" if _k == "buy" else "▼ Sell")
    _tot = _r["mxn"] if _cur == "mxn" else _r["usd"]
    _out = [f"<b>{_hd}</b> · {_tot * SCALE:,.0f} {_cur.upper()}"]
    _ls = sorted(_r["lines"], key=lambda x: -x[0])
    for _m, _t, _sh, _px in _ls[:_MK_LINECAP]:
        _j = _anon_j(_t, _sh, _px)          # solo el precio; los titulos NO se tocan
        _dv = 1.0 if _cur == "mxn" else _MKFX[(_d, _k, _t)]
        _out.append(f"{_t} {fmt_sh(_sh * SCALE)} @ {_px * _j / _dv:,.2f}")
    if len(_ls) > _MK_LINECAP:
        _out.append(f"··· +{len(_ls) - _MK_LINECAP} more")
    return "<br>".join(_out)

_MKPTS = {"buy": [], "sell": []}
for (_d, _k), _r in sorted(_MKDAY.items()):
    if _d < _MK_WINDOW_START:
        continue                                  # no curve to sit on before it starts
    _dj = _anon_date(_d, _k)                # fecha corrida +/-1..3 dias habiles
    _y = _eq_at(_dj)
    if _y is None:
        _dj, _y = _d, _eq_at(_d)            # si cae fuera de la curva, no se corre
    if _y is None:
        continue
    _MKPTS[_k].append(dict(
        d=_dj, y=_y, y_usd=_eq_at(_dj, "total_usd"),
        size=float(np.clip(7.0 + 11.0 * np.sqrt(max(_r["mxn"], 0.0) / _amax), 7.0, 18.0)),
        mxn=_mk_txt(_d, _k, _r, "mxn"), usd=_mk_txt(_d, _k, _r, "usd")))
# DC-3 guard: on a day the sidecar shows buys only, a marker's USD amount (each fill at its own rate) must be the step
# the USD cost basis takes that day -- the line chart 6 draws it on. Ledger amounts are gross (shares x price) and the
# walk's are all-in, so a commission-sized gap is expected; a rate error (today's rate for a February fill) is ~10%.
_cu = _pc["cost_usd"].astype(float)
_sell_days = {_d0 for (_d0, _s0) in _FXDAY if _s0 == "sell"}
# a "clean" day: the ledger's buys and the sidecar's buys of that day are the same names and share counts (on the
# other days the two sources date or split some fills differently, so a day total cannot be compared)
_side_sh = {}
for _m in PK["markers"]:
    if _m["side"] == "buy":
        _bk = _side_sh.setdefault(pd.Timestamp(_m["d"]), {})
        _bk[_nk(_m["t"])] = _bk.get(_nk(_m["t"]), 0.0) + float(_m["sh"])
_dc3, _dc3_skip = [], 0
for (_d, _k), _r in _MKDAY.items():
    _dd = pd.Timestamp(_d)
    if _k != "buy" or _dd in _sell_days or (_dd, "buy") not in _FXDAY or _dd not in _cu.index:
        continue
    _led = {}
    for (_d1, _k1, _t1), _a1 in _agg.items():
        if pd.Timestamp(_d1) == _dd and _k1 == "buy":
            _led[_nk(_t1)] = _led.get(_nk(_t1), 0.0) + _a1["sh"]
    _sc = _side_sh.get(_dd, {})
    if set(_led) != set(_sc) or any(abs(_led[n] - _sc[n]) > 1e-6 for n in _led):
        _dc3_skip += 1
        continue
    _i = _cu.index.get_loc(_dd)
    _step = float(_cu.iloc[_i] - _cu.iloc[_i - 1]) if _i > 0 else 0.0
    if _step > 0:
        _dc3.append((abs(_r["usd"] / _step - 1.0), _dd.strftime("%Y-%m-%d"), abs(_r["usd"] - _step)))
# Recheck RC1-3 (2026-11-10): 18 is load-bearing, so this guard must never stop the refresh over a small gap and must
# still stop a wrong dollar amount. Both sides carry the SAME executed rate (the sidecar's net_mxn / net_usd), so what
# separates them is fees (ledger amounts gross, the walk's all-in: 0.23% at most today), never FX noise:
#   gap <= 2%, or <= 50 USD (real) in absolute terms (a commission-sized gap on a small buy) -> OK
#   2% < gap <= 5%                                                                            -> WARN in the log, ships
#   gap > 5% and > 50 USD -> SystemExit: no fee explains it; a wrong rate or amount reached the hover (today's rate on
#   a February fill, the DC-3 bug, put the first buy 8.3% off; a unit or scale error is far larger)
_DC3_WARN, _DC3_FAIL, _DC3_FLOOR = 0.02, 0.05, 50.0
_dc3_big = [x for x in _dc3 if x[2] > _DC3_FLOOR]
_dc3_fail = sorted((x for x in _dc3_big if x[0] > _DC3_FAIL), reverse=True)
_dc3_warn = sorted((x for x in _dc3_big if _DC3_WARN < x[0] <= _DC3_FAIL), reverse=True)
if _dc3_fail:
    raise SystemExit(f"MARKER FX GUARD: on {_dc3_fail[0][1]} the USD buy amount is {_dc3_fail[0][0]*100:.2f}% off the "
                     f"USD cost-basis step of that day ({len(_dc3_fail)} day(s) above {_DC3_FAIL*100:.0f}%; no fee "
                     f"explains it) -- a wrong rate or amount would reach the dollar hover")
for _x in _dc3_warn:
    print(f"  WARN marker FX guard: on {_x[1]} the USD buy amount is {_x[0]*100:.2f}% off the USD cost-basis step "
          f"(warn above {_DC3_WARN*100:.0f}%, stop above {_DC3_FAIL*100:.0f}%): the page ships; check that day's fills")
print(f"  marker FX guard: {len(_dc3)} clean buy-only day(s) ({_dc3_skip} where the ledger and the walk split the "
      f"fills differently not compared), USD amount vs the USD cost-basis step within "
      f"{(max(_dc3)[0] if _dc3 else 0)*100:.2f}% (warn {_DC3_WARN*100:.0f}%, stop {_DC3_FAIL*100:.0f}% above "
      f"{_DC3_FLOOR:.0f} USD; {len(_dc3_warn)} warned)")
print(f"  trade markers: {len(_mkf)} fills from {len(_MK_SRC)} archive exports -> "
      f"{len(_MKPTS['buy'])} buy-days + {len(_MKPTS['sell'])} sell-days on the curve"
      + (f" | {len(_MK_DROPPED)} pre-curve day(s) dropped "
         f"({', '.join(d.strftime('%d-%b') for d in _MK_DROPPED)})" if _MK_DROPPED else "")
      + f" | sell set agrees with the realized merge ({len(_mksell)})")
# Stamp the curve with the page's mark date, not `ts.index[-1]`. The daily grid runs to
# today by construction and forward-fills, so its last index is a calendar date, not a
# price date -- stamping that would claim a vintage the data does not have and would
# disagree with the "As of" in the hero on any non-trading day.
_CURVE_ASOF = asof
_MK_LAST = max((_d for (_d, _k) in _MKDAY), default=None)
_MK_LAST_S = _MK_LAST.strftime("%Y-%m-%d") if _MK_LAST is not None else "n/a"
_N_BUYD, _N_SELLD = len(_MKPTS["buy"]), len(_MKPTS["sell"])

# ---------- chart 1: market value vs cost basis, with the trade markers ----------
# Design pass 2026-08-12: chrome stripped to match the newer pages. The in-plot title
# is gone (the <h2> directly above it said the same thing twice) and so is the "date"
# x-axis title; the mono stamp under the heading carries the vintage instead. Cost
# basis moved BLUE->GREY because green now means "buy" on this chart.
f1 = go.Figure()
f1.add_scatter(x=dates, y=ts["total"], mode="lines", name="Market value",
               line=dict(color=BLUE, width=2.4),
               hovertemplate="%{y:,.0f}<extra>Market value</extra>")
f1.add_scatter(x=dates, y=ts["realized_pool"], mode="lines", name="Cost basis",
               line=dict(color=GREY, width=1.4, dash="dot"),
               hovertemplate="%{y:,.0f}<extra>Cost basis</extra>")
for _k, _col, _sym in [("buy", GREEN, "triangle-up"), ("sell", RED, "triangle-down")]:
    _p = _MKPTS[_k]
    f1.add_scatter(x=[q["d"] for q in _p], y=[q["y"] for q in _p], mode="markers",
                   name="Buy" if _k == "buy" else "Sell",
                   marker=dict(color=_col, symbol=_sym, opacity=.93,
                               size=[q["size"] for q in _p],
                               line=dict(width=1.1, color="#ffffff")),
                   text=[q["mxn"] for q in _p],
                   hovertemplate="%{text}<extra></extra>",
                   hoverlabel=dict(bordercolor=_col))
f1.update_layout(yaxis_title="MXN (scaled)", hovermode="x unified",
                 xaxis=dict(hoverformat="%d %b %Y", showspikes=True, spikemode="across",
                            spikethickness=1, spikecolor="#c9c9c9", spikedash="dot"),
                 legend=dict(orientation="h", yanchor="bottom", y=1.0,
                             xanchor="left", x=0, font=dict(size=11),
                             bgcolor="rgba(0,0,0,0)"))
# ---------- charts 4 & 5: the peak-concurrent performance pair ----------
# Palette: navy for the book, grey for the benchmark, teal for capital utilisation. No
# red/green per-series -- direction is already in the numbers, and colour spent on the
# sign is colour unavailable for the thing the reader actually has to tell apart.
NAVY, BENCH, TEAL = BLUE, "#9aa5b1", "#0f766e"
_pcd = _pc.index

# 4. What the MONEY earned: the money-weighted return (the exact IRR of every dated trade)
# from the first trade to each day, against the S&P 500 fed the IDENTICAL cash flows.
# Replaced "return on peak capital" on 2026-10-07 (Carlos: "quiero el mas objetivo posible").
# P&L / peak divided the whole record by one instant's maximum (the book used 57% of it on
# average), so it roughly halved what the money earned and shifted retroactively at every new
# peak. The IRR has no free parameter; money_weighted.py owns the arithmetic and conventions.
# Both currencies are drawn together on purpose: the gap between them IS the FX effect.
from money_weighted import mwr as _mwr
_ncf = sum((1 if x["side"] == "buy" else -1) * x["net_usd"] for x in PK["markers"])
assert abs(PK["curve"][-1]["mv_usd"] - _ncf - PK["pl_usd"]) < 0.01, \
    "the fills do not reproduce the curve's P&L - the IRR would run on a different universe"
MW = _mwr(PK["curve"], PK["markers"])
_mp = pd.DataFrame(MW["path"])
_md = pd.to_datetime(_mp["d"])
_MW_FT = pd.Timestamp(MW["first_trade"]).strftime("%d %b %Y")
_MW_LBL = "annualized" if MW["annualized"] else "over the period, not annualized"
print(f"  money-weighted (IRR) since {MW['first_trade']}, {MW['days']} d, {_MW_LBL}: book USD "
      f"{MW['book_usd']*100:+.2f}% MXN {MW['book_mxn']*100:+.2f}% | S&P same money USD "
      f"{MW['spy_usd']*100:+.2f}% MXN {MW['spy_mxn']*100:+.2f}%")
# 2026-11-10: one currency at a time (the page's switch); the currency's share of the difference is stated once,
# in FX Attribution, instead of being read off two pairs of overlaid lines.
f4 = go.Figure()
for _c in ("mxn", "usd"):
    f4.add_scatter(x=_md, y=_mp[f"book_{_c}"] * 100, mode="lines", name="This book", meta=_c,
                   visible=(_c == "mxn"), line=dict(color=NAVY, width=2.4),
                   hovertemplate="%{y:.2f}%<extra>Book · " + _c.upper() + "</extra>")
    f4.add_scatter(x=_md, y=_mp[f"spy_{_c}"] * 100, mode="lines", name="S&P 500, same money", meta=_c,
                   visible=(_c == "mxn"), line=dict(color=BENCH, width=1.8),
                   hovertemplate="%{y:.2f}%<extra>S&P 500 · " + _c.upper() + "</extra>")
f4.add_hline(y=0, line=dict(color="#d4d4d4", width=1))
_F4_T = "What the money earned since the first trade (money-weighted)"
_F4_Y = "money-weighted return, {} (%)"
f4.update_layout(
    title=_F4_T,
    yaxis=dict(title=_F4_Y.format("MXN"), gridcolor="#e5e5e5",
               tickfont=dict(family=MONO, size=11), zeroline=False),
    hovermode="x unified", height=330,
    legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="left", x=0,
                font=dict(size=11), bgcolor="rgba(0,0,0,0)"))

# 5. TWRR against the index. Different question from chart 4 and labelled as such:
# this one strips the flows, so it compares DECISIONS and is the only one of the two
# that an index comparison is legitimate for at all.
# Read YTD (Carlos, 2026-10-07: "los benchmarks se leen YTD; se eligio no comprar en los
# primeros dias del ano"). The x-axis starts at the year-end close: the book sits flat at 0%
# until its first trade (in cash, by choice) while the S&P carries what it did over those
# weeks. Until 2026-10-07 the S&P was measured from the first trade, which in pesos folded the
# dollar's +5% rebound off its February low into the benchmark (+21% vs +15.5% YTD).
# benchmark_ytd.py owns the arithmetic, the pre-inception link and the 2027+ case.
from benchmark_ytd import ytd as _ytd
YTD = _ytd(PK["curve"])
_yp = pd.DataFrame(YTD["path"])
_yd = pd.to_datetime(_yp["d"])
SPY_YTD_USD, SPY_YTD_MXN = YTD["spy_usd"], YTD["spy_mxn"]
BOOK_YTD_USD, BOOK_YTD_MXN = YTD["book_usd"], YTD["book_mxn"]
_YE = pd.Timestamp(YTD["year_end"]).strftime("%d %b %Y")
_FT = pd.Timestamp(YTD["first_trade"]).strftime("%d %b %Y")
if YTD["first_trade"] > YTD["year_end"]:      # whole history inside the year: YTD == inception
    assert abs(BOOK_YTD_USD - PK["twrr_usd"]) < 1e-9 and abs(BOOK_YTD_MXN - PK["twrr_mxn"]) < 1e-9, \
        "book YTD must equal the since-inception TWRR while the book's history lies inside the year"
# the curve window's own S&P TR stays a cross-check: same SPY series as the sidecar's spy_tr
assert abs(float(_pc["spy"].iloc[-1]) / float(_pc["spy"].iloc[0]) - 1.0 - PK["spy_tr"]) < 1e-9, \
    "SPY TR from the curve disagrees with the sidecar"
print(f"  S&P 500 YTD (from {YTD['year_end']}): USD {SPY_YTD_USD*100:+.2f}% | MXN {SPY_YTD_MXN*100:+.2f}% "
      f"| book YTD USD {BOOK_YTD_USD*100:+.2f}% MXN {BOOK_YTD_MXN*100:+.2f}%")
f5 = go.Figure()
if YTD["first_trade"] > YTD["year_end"]:
    # r3 polish follow-up (2026-11-12, RC1B-1): the note 10 px in from the band's left edge (= the plot's), clear of the
    # y tick labels that end there, as the entries chart's (the USD view's top tick '30' touched it); pixels, any range
    f5.add_vrect(x0=YTD["year_end"], x1=YTD["first_trade"], fillcolor="#f1f1f1", opacity=1,
                 line_width=0, layer="below", annotation_text="in cash, by choice",
                 annotation_position="top left", annotation_xshift=10,
                 annotation_font=dict(family=SANS, size=10, color=GREY))
for _c in ("mxn", "usd"):
    f5.add_scatter(x=_yd, y=_yp[f"book_{_c}"] * 100, mode="lines", name="This book", meta=_c,
                   visible=(_c == "mxn"), line=dict(color=NAVY, width=2.4),
                   hovertemplate="%{y:.2f}%<extra>Book · " + _c.upper() + "</extra>")
    f5.add_scatter(x=_yd, y=_yp[f"spy_{_c}"] * 100, mode="lines", name="S&P 500", meta=_c,
                   visible=(_c == "mxn"), line=dict(color=BENCH, width=1.8),
                   hovertemplate="%{y:.2f}%<extra>S&P 500 · " + _c.upper() + "</extra>")
f5.add_hline(y=0, line=dict(color="#d4d4d4", width=1))
_F5_T = "Investment decisions vs the index, year to date (flows removed)"
_F5_Y = "cumulative return, {} (%)"
f5.update_layout(title=_F5_T,
                 yaxis_title=_F5_Y.format("MXN"), hovermode="x unified", height=330,
                 legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="left", x=0,
                             font=dict(size=11), bgcolor="rgba(0,0,0,0)"))

# ---------- chart 6 (2026-11-10, Carlos): entries and exits against the market's and the book's peaks ----------
# Carlos (written, 2026-11-10): "una que se interpongan capital deployed y el rendimiento como para tambien ver bien
# los exits y entries conforme al peak del mercado / cartera contra las compras y ventas, que no se vea sucio, se pueda
# segmentar entre mxn y usd, no que los dos esten encimados". Two stacked panels on ONE date axis, ONE currency at a
# time (the page's MXN | USD switch; both currencies' traces exist, `meta` names each one's currency):
#   top    = the time-weighted return year to date (flows removed: the decisions) of the book and of the S&P 500 --
#            the same YTD path as chart 5 -- each shaded down from its OWN running peak, so the shading is the
#            distance below that peak (no shading = at a new high);
#   bottom = capital deployed: the open cost basis, the SAME scaled series as chart 1's cost-basis line (SCALE was
#            applied once, at `ts`; asserted below), never a share of a peak (the peak is not published, 10-30);
#   both   = chart 1's buy / sell markers: the same (published, already shifted) days, the same shape / colour / size
#            and the same hover, plus how far the S&P 500 and the book sat below their own peaks that day.
# Nothing new is read: `_yp` (benchmark_ytd), `ts` (the peak sidecar's curve, scaled), `_MKPTS`.
from plotly.subplots import make_subplots
_ep = _yp.assign(d=_yd).drop_duplicates("d", keep="last").set_index("d").sort_index()
# round 1 (review PIPE-1): the top panel is THIS year (benchmark_ytd: from the year-end close; from 2027 on its first
# row is the 2026-12-31 base), chart 1's markers run from inception. Chart 6 keeps the markers -- and the bottom
# panel -- inside the top panel's window, so a 2026 trade can never be read against a 2027 path (it used to crash on
# `None < 0.005` from the first 2027 session: 18 is load-bearing).
_E0 = _ep.index[0]
_EPK = {}
for _c in ("mxn", "usd"):
    for _s in ("book", "spy"):
        _ix = 1.0 + _ep[f"{_s}_{_c}"].astype(float)
        _EPK[(_s, _c)] = dict(r=(_ix - 1.0) * 100.0, peak=(_ix.cummax() - 1.0) * 100.0,
                              below=(1.0 - _ix / _ix.cummax()) * 100.0)
_ECAP = {"mxn": ts["realized_pool"].astype(float), "usd": ts["realized_pool_usd"].astype(float)}
_ECAP = {_c: _v[_v.index >= _E0] for _c, _v in _ECAP.items()}


def _e_at(series, d):
    _s = series[series.index <= d]
    return float(_s.iloc[-1]) if len(_s) else None


def _e_peak_txt(v):
    if v is None:
        return "n/a"
    return "at its peak" if v < 0.005 else f"{v:.2f}% below its peak"


def _e_r(v, nd=4):
    return None if v is None else (round(v, nd) if nd else round(v))


_EMK = {"buy": [], "sell": []}
for _k in ("buy", "sell"):
    for _q in _MKPTS[_k]:
        if _q["d"] < _E0:
            continue                       # before this year's window: chart 1 still shows it
        _row = {"d": _q["d"], "size": _q["size"]}
        for _c in ("mxn", "usd"):
            _bb, _sb = _e_at(_EPK[("book", _c)]["below"], _q["d"]), _e_at(_EPK[("spy", _c)]["below"], _q["d"])
            # DC-1: the marker days carry the page's privacy offset; the distances are read on the day SHOWN
            _pk_line = ("S&P 500 " + _e_peak_txt(_sb) + " · book " + _e_peak_txt(_bb) + " on the day shown ("
                        + _c.upper() + ")")
            _row[f"top_{_c}"] = _e_at(_EPK[("book", _c)]["r"], _q["d"])
            _row[f"cap_{_c}"] = _e_at(_ECAP[_c], _q["d"])
            _row[f"txt_{_c}"] = _q[_c] + "<br>" + _pk_line                       # chart 1's hover + the peaks
            _row[f"stx_{_c}"] = _q[_c].split("<br>")[0] + "<br>" + _pk_line      # bottom panel: the headline line
        _EMK[_k].append(_row)
# ONE set of 9 traces (like chart 1: the page switch swaps their data, E6 below), drawn in MXN as built.
# Dates as plain YYYY-MM-DD strings: the page carries both currencies' numbers, not two copies of every date.
_E_IX = [d.strftime("%Y-%m-%d") for d in _ep.index]
_E_CX = [d.strftime("%Y-%m-%d") for d in _ECAP["mxn"].index]
_E_MX = {k: [m["d"].strftime("%Y-%m-%d") for m in _EMK[k]] for k in ("buy", "sell")}


def _e_ticks(vmax):
    """y2 tick values without the 0 (it sat on the first date label, review V7): 3-5 round steps up to the top"""
    if not vmax or vmax <= 0:
        return []
    _raw = vmax / 3.0
    _mag = 10 ** np.floor(np.log10(_raw))
    _st = min((f * _mag for f in (1, 2, 2.5, 5, 10)), key=lambda s: abs(s - _raw))
    return [float(_st * i) for i in range(1, int(vmax * 1.04 // _st) + 1)]


def _e6_data(c):
    """per-trace data of chart 6 in currency c, in trace order (rounded the way the hovers print them, + 2 dp)"""
    y = [list(_EPK[("spy", c)]["peak"].round(4)), list(_EPK[("spy", c)]["r"].round(4)),
         list(_EPK[("book", c)]["peak"].round(4)), list(_EPK[("book", c)]["r"].round(4)),
         [_e_r(m[f"top_{c}"]) for m in _EMK["buy"]], [_e_r(m[f"top_{c}"]) for m in _EMK["sell"]],
         [round(v) for v in _ECAP[c]],
         [_e_r(m[f"cap_{c}"], 0) for m in _EMK["buy"]], [_e_r(m[f"cap_{c}"], 0) for m in _EMK["sell"]]]
    cd = [list(_EPK[("spy", c)]["below"].round(4)), list(_EPK[("book", c)]["below"].round(4))]
    tx = [[m[f"txt_{c}"] for m in _EMK["buy"]], [m[f"txt_{c}"] for m in _EMK["sell"]],
          [m[f"stx_{c}"] for m in _EMK["buy"]], [m[f"stx_{c}"] for m in _EMK["sell"]]]
    ht = ["%{y:,.0f}<extra>capital deployed (scaled) · " + c.upper() + "</extra>"]
    return {"y": y, "cd": cd, "tx": tx, "ht": ht}


_E6 = {c: _e6_data(c) for c in ("mxn", "usd")}
_E6T2 = {c: _e_ticks(max(_ECAP[c]) if len(_ECAP[c]) else 0) for c in ("mxn", "usd")}     # y2 ticks per currency
_m6 = _E6["mxn"]
f6 = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.07, row_heights=[0.58, 0.42])
for _j, (_s, _col, _w, _fill, _nm) in enumerate((("spy", BENCH, 1.8, TINT["bench"], "S&P 500"),
                                                 ("book", NAVY, 2.4, TINT["navy_peak"], "This book"))):
    # the running peak (no line, no hover) and the return shaded up to it: the shading = distance below the peak
    f6.add_scatter(x=_E_IX, y=_m6["y"][2 * _j], mode="lines", showlegend=False,
                   line=dict(width=0, color=_col), hoverinfo="skip", row=1, col=1)
    # round 1 (review V7): the two lines are named in a legend, as in chart 1 and charts 4 / 5
    f6.add_scatter(x=_E_IX, y=_m6["y"][2 * _j + 1], mode="lines", name=_nm, showlegend=True, legendrank=2 - _j,
                   line=dict(color=_col, width=_w), fill="tonexty", fillcolor=_fill, customdata=_m6["cd"][_j],
                   hovertemplate=_nm + " %{y:.2f}% · %{customdata:.2f}% below its peak<extra></extra>",
                   row=1, col=1)
# V7: on the top panel the triangles mark the DAY at one small size (amount-sized triangles hid the line on a phone);
# the bottom panel keeps chart 1's amount-sized ones (the note's ▲ / ▼ say which is which; the legend names the lines).
for _j, (_k, _mc, _sym) in enumerate((("buy", GREEN, "triangle-up"), ("sell", RED, "triangle-down"))):
    f6.add_scatter(x=_E_MX[_k], y=_m6["y"][4 + _j], mode="markers", name="Buy" if _k == "buy" else "Sell",
                   showlegend=False, legendgroup=_k,
                   marker=dict(color=_mc, symbol=_sym, opacity=.93, size=8, line=dict(width=1.1, color="#ffffff")),
                   text=_m6["tx"][_j], hovertemplate="%{text}<extra></extra>", hoverlabel=dict(bordercolor=_mc),
                   row=1, col=1)
f6.add_scatter(x=_E_CX, y=_m6["y"][6], mode="lines", name="Capital deployed", showlegend=True, legendrank=3,
               line=dict(color=_DS_TEAL, width=1.6), fill="tozeroy", fillcolor=TINT["teal"],
               hovertemplate=_m6["ht"][0], row=2, col=1)
for _j, (_k, _mc, _sym) in enumerate((("buy", GREEN, "triangle-up"), ("sell", RED, "triangle-down"))):
    f6.add_scatter(x=_E_MX[_k], y=_m6["y"][7 + _j], mode="markers", name="Buy" if _k == "buy" else "Sell",
                   showlegend=False, legendgroup=_k, marker=dict(color=_mc, symbol=_sym, opacity=.93,
                                                                 size=[m["size"] for m in _EMK[_k]],
                                                                 line=dict(width=1.1, color="#ffffff")),
                   text=_m6["tx"][2 + _j], hovertemplate="%{text}<extra></extra>", hoverlabel=dict(bordercolor=_mc),
                   row=2, col=1)
if YTD["first_trade"] > YTD["year_end"]:
    f6.add_vrect(x0=YTD["year_end"], x1=YTD["first_trade"], fillcolor="#f1f1f1", opacity=1, line_width=0,
                 layer="below", row="all", col=1)
    # inside the top panel (the legend sits above it); the mobile tuner hides it on phones, as on every chart.
    # polish round (r3, 2026-11-11, V-2): 10 px in from the band's left edge (= the plot's), clear of the y tick labels
    # that end there (the USD view's top tick '30' touched it); pixels, so any range / currency / width keeps the gap
    f6.add_annotation(x=YTD["year_end"], y=1.0, xref="x", yref="paper", xanchor="left", yanchor="top", xshift=10,
                      showarrow=False, text="in cash, by choice", font=dict(family=SANS, size=10, color=GREY))
f6.add_hline(y=0, line=dict(color="#d4d4d4", width=1), row=1, col=1)
_F6_Y2 = "{} (scaled)"                 # DC-7: the money axis says what chart 1's says (display scaling)
f6.update_layout(height=580, hovermode="x unified", margin=dict(l=72, r=24, t=56, b=40),
                 legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(size=11),
                             bgcolor="rgba(0,0,0,0)", itemsizing="constant", traceorder="normal"))
f6.update_yaxes(title_text="return YTD (%)", row=1, col=1)
f6.update_yaxes(title_text=_F6_Y2.format("MXN"), title_font=dict(size=11), rangemode="tozero",
                tickmode="array", tickvals=_E6T2["mxn"], row=2, col=1)
f6.update_xaxes(gridcolor=_GRIDLN, tickfont=dict(family=MONO, size=11))      # both panels, as LAYOUT does for one
f6.update_yaxes(gridcolor=_GRIDLN, tickfont=dict(family=MONO, size=11))
f6.update_xaxes(type="date", hoverformat="%d %b %Y", showspikes=True, spikemode="across", spikethickness=1,
                spikecolor="#c9c9c9", spikedash="dot")
# --- guards: the plotted levels are the page's own, scaled once; the end points are the tiles' figures
for _c in ("mxn", "usd"):
    _src = _pc[f"cost_{_c}"].astype(float)
    _src = _src[_src.index >= _E0]
    _rat = (_ECAP[_c] / _src)[_src > 0]
    if not len(_rat) or not ((_rat - SCALE).abs() < 1e-9).all():
        raise SystemExit(f"ENTRIES GUARD: capital deployed ({_c}) is not the private cost basis x SCALE on every day")
    _tile_cost = PK["curve"][-1][f"cost_{_c}"] * SCALE
    if fmt(float(_ECAP[_c].iloc[-1])) != fmt(_tile_cost):
        raise SystemExit(f"ENTRIES GUARD: capital deployed ends at {fmt(float(_ECAP[_c].iloc[-1]))} {_c}, the Cost "
                         f"basis tile says {fmt(_tile_cost)}")
    _tw_end, _tw_tile = float(_EPK[("book", _c)]["r"].iloc[-1]), (BOOK_YTD_USD if _c == "usd" else BOOK_YTD_MXN) * 100
    if abs(_tw_end - _tw_tile) > 1e-9 or f"{_tw_end:+.2f}%" != f"{_tw_tile:+.2f}%":
        raise SystemExit(f"ENTRIES GUARD: the book's line ends at {_tw_end:+.4f}% {_c}, the TWRR tile is {_tw_tile:+.4f}%")
    for _k in ("buy", "sell"):
        for _m in _EMK[_k]:
            _sv = _e_at(_src, _m["d"])
            if _sv and abs(_m[f"cap_{_c}"] / _sv - SCALE) > 1e-9:
                raise SystemExit(f"ENTRIES GUARD: a {_k} marker sits on an unscaled level ({_c}, {_m['d']:%Y-%m-%d})")
for _k in ("buy", "sell"):
    if [m["d"] for m in _EMK[_k]] != [q["d"] for q in _MKPTS[_k] if q["d"] >= _E0]:
        raise SystemExit(f"ENTRIES GUARD: {len(_EMK[_k])} {_k} markers vs chart 1's "
                         f"{sum(1 for q in _MKPTS[_k] if q['d'] >= _E0)} inside this year's window")
_E_NPRE = sum(1 for _k in ("buy", "sell") for q in _MKPTS[_k] if q["d"] < _E0)
print(f"  entries chart: {len(_EMK['buy'])} buy-days + {len(_EMK['sell'])} sell-days (= chart 1's inside the window "
      f"from {_E0:%Y-%m-%d}; {_E_NPRE} earlier day(s) only in chart 1) on both panels | capital deployed ends at the "
      f"Cost basis tile in MXN and USD, every level = source x SCALE | the book's line ends at the TWRR tile in MXN and USD")

# ---------- the currency effect, stated once (it used to be read off four overlaid lines in charts 4 and 5) ----
_FXE = {"twr_book": (BOOK_YTD_MXN - BOOK_YTD_USD) * 100, "twr_spy": (SPY_YTD_MXN - SPY_YTD_USD) * 100,
        "mw_book": (MW["book_mxn"] - MW["book_usd"]) * 100, "mw_spy": (MW["spy_mxn"] - MW["spy_usd"]) * 100}

# ---------- the headline figures, each labelled with WHAT IT MEASURES ----------
def _pct(x, dec=2):
    return f"{x*100:+.{dec}f}%"


_PEAK_TS = PK["peak_ts"][11:19]


def pkval(mxn, usd, dec=0, signed=False):
    """Currency-aware figure whose USD side is the WALK's dollars, not a division.

    cval() converts by today's single live rate, which is right for a live-priced
    holdings table and wrong here. A walk figure (cost basis, realized, P&L) is a
    historical quantity: each dollar of cost was bought at the rate its own fill got.
    Dividing the peso twin by today's rate lands near it -- close enough to look right and
    wrong enough to be a different number from the one every other artefact publishes.
    Both sides are carried explicitly so neither is inferred from the other.
    """
    f = fmts if signed else fmt
    return (f'<span class="cval" data-mxn="{f(mxn, dec)}" '
            f'data-usd="{f(usd, dec)}">{f(mxn, dec)}</span>')


KPI_MONEY = [
    # 2026-10-30 (Carlos): the peak tile is replaced by the open cost basis, as in the private
    # mirror. Under a weekly DCA the peak is "today" most weeks and tells a reader nothing.
    ("Cost basis", pkval(PK["curve"][-1]["cost_mxn"] * SCALE, PK["curve"][-1]["cost_usd"] * SCALE),
     "open positions, all-in &middot; ex-GMEXICO&nbsp;B"),
    # These tiles differ from the Holdings TOTAL row by exactly the GMEXICO B line,
    # which the peak curve leaves out (it is peso-quoted) -- hence the label.
    ("Market value", pkval(PK["mv_mxn"] * SCALE, PK["mv_usd"] * SCALE),
     "open positions, marked today &middot; ex-GMEXICO&nbsp;B"),
    ("Realized since inception",
     pkval(PK["real_mxn"] * SCALE, PK["real_usd"] * SCALE, signed=True),
     "locked in on closed sales"),
    ("Unrealized", pkval(PK["unreal_mxn"] * SCALE, PK["unreal_usd"] * SCALE, signed=True),
     "open positions vs cost"),
    ("Total P&amp;L", pkval(PK["pl_mxn"] * SCALE, PK["pl_usd"] * SCALE, signed=True),
     "realized + unrealized &middot; ex-GMEXICO&nbsp;B"),
]
def pkpct(usd, mxn, dec=2, unit="%"):
    """A return that reads differently in each currency, and says so when toggled."""
    # the text without JS is the page default, MXN (as cval / pkval); it was the USD one until 2026-11-10, so a
    # reader without JS saw peso money tiles beside dollar return tiles
    return (f'<span class="cval" data-mxn="{mxn*100:+.{dec}f}{unit}" '
            f'data-usd="{usd*100:+.{dec}f}{unit}">{mxn*100:+.{dec}f}{unit}</span>')


def pktxt(usd, mxn):
    """Static wording that has to name the currency the tile beside it is showing."""
    return f'<span class="cval" data-mxn="{mxn}" data-usd="{usd}">{mxn}</span>'


# The S&P tiles toggle WITH the book (Carlos, 2026-10-06). Like for like is the only honest
# pairing: book USD vs SPY USD, book MXN vs SPY MXN (SPY carried through the walk's daily
# USD/MXN). The old "SPY is a dollar fact" rule left the MXN view comparing a peso TWRR
# against a dollar index -- the mismatch it claimed to prevent, just mirrored.
# And they read YTD (Carlos, 2026-10-07): the S&P from the year-end close, the book's TWRR with
# its pre-first-trade weeks at 0% -- not buying in early January was a decision, so it is scored.
KPI_RET = [
    ("MWRR", pkpct(MW["book_usd"], MW["book_mxn"]),
     f"money-weighted &mdash; the IRR of every dated trade since {_MW_FT}, {_MW_LBL}"),
    ("TWRR", pkpct(BOOK_YTD_USD, BOOK_YTD_MXN),
     "time-weighted, year to date &mdash; what the decisions earned"),
    ("S&amp;P 500", pkpct(SPY_YTD_USD, SPY_YTD_MXN),
     pktxt(f"index total return in USD, year to date (from the {_YE} close)",
           f"index total return in MXN (SPY &times; USD/MXN), year to date (from the {_YE} close)")),
    # Name the operand: a reader subtracts in their head, so the tile says which TWRR.
    ("vs index", pkpct(BOOK_YTD_USD - SPY_YTD_USD, BOOK_YTD_MXN - SPY_YTD_MXN, unit=" pp"),
     pktxt("the TWRR tile less the S&amp;P 500 tile, both in USD",
           "the TWRR tile less the S&amp;P 500 tile, both in MXN")),
    # 2026-10-30 (Carlos): "Capital in use" (cost / peak) read 100% after every DCA week.
    ("S&amp;P, same money", pkpct(MW["spy_usd"], MW["spy_mxn"]),
     "IRR of the identical dated flows put into SPY"),
]
def _MWTW(c):
    """Money-weighted vs time-weighted (both since the first trade) in one currency, worded for that currency."""
    mw, tw = MW[f"book_{c}"], PK[f"twrr_{c}"]
    word = "in dollars" if c == "usd" else "in pesos"
    if mw >= tw:
        return (f"{abs(mw - tw) * 100:.1f} points above time-weighted {word}: more money was at work while returns "
                "were higher, so the sizing and timing of the capital added to what the decisions earned")
    return (f"{abs(mw - tw) * 100:.1f} points below time-weighted {word}: more money was at work while returns were "
            "lower, so the sizing and timing of the capital cost part of what the decisions earned")


def _MWSP(c):
    """The book's money-weighted return against the S&P 500 fed the identical flows, in one currency."""
    d = (MW[f"book_{c}"] - MW[f"spy_{c}"]) * 100
    return f"{abs(d):.2f} points {'above' if d >= 0 else 'below'} the index&rsquo;s, {'in dollars' if c == 'usd' else 'in pesos'}"


# The FX effect the four overlaid lines of charts 4 and 5 used to show, stated ONCE (in FX Attribution)
_FXE_HTML = (f'<p class="note"><b>The currency in the returns.</b> Year to date, time-weighted, the book&rsquo;s return '
             f'in pesos sits {_FXE["twr_book"]:+.2f} points from its return in dollars; for the S&amp;P 500 (SPY &times; '
             f'USD/MXN against SPY) the gap is {_FXE["twr_spy"]:+.2f} points. Money-weighted, since the first trade, it '
             f'is {_FXE["mw_book"]:+.2f} points for the book and {_FXE["mw_spy"]:+.2f} for the S&amp;P 500 fed the same '
             'money. The gap is the peso&rsquo;s move against the dollar, weighted by when the book held what &mdash; '
             'which is why every chart on this page shows one currency at a time (the currency switch at the top of the page) instead '
             'of both on top of each other. Same daily walk and YTD path as the Performance tiles.</p>')
fxa_section = fxa_section.replace("<h2>FX Attribution</h2>", "<h2>FX Attribution</h2>" + _FXE_HTML, 1)
kpi_money = "".join(
    f'<div class="metric"><div class="mv">{v}</div><div class="mk">{k}</div>'
    f'<div class="mh">{h}</div></div>' for k, v, h in KPI_MONEY)
kpi_ret = "".join(
    f'<div class="metric"><div class="mv">{v}</div><div class="mk">{k}</div>'
    f'<div class="mh">{h}</div></div>' for k, v, h in KPI_RET)


def _xbuy(t, upto):
    lots = [(d,s) for d,s in _lbuys.get(t, []) if d <= upto]
    tot = sum(s for _,s in lots)
    return (sum(s*_fxat(d) for d,s in lots)/tot) if tot > 0 else fx_live
_ragg = {}
for _s in _lsells:
    _cb = _costasof(_s["t"], _s["d"]) or _s["px"]
    _xb = _xbuy(_s["t"], _s["d"]); _xs = _fxat(_s["d"])
    _pbuy = _cb/_xb if _xb else 0.0; _psell = _s["px"]/_xs if _xs else 0.0
    _S = _s["sh"]; _dP = _psell - _pbuy
    _st = _S*_dP*_xb + _S*_dP*(_xs-_xb); _fx = _S*_pbuy*(_xs-_xb); _tt = (_s["px"]-_cb)*_S
    _a = _ragg.setdefault(_s["t"], {"sh":0.0,"proceeds":0.0,"cost":0.0,"stock":0.0,"fx":0.0,"total":0.0})
    _a["sh"]+=_S; _a["proceeds"]+=_s["px"]*_S; _a["cost"]+=_cb*_S
    _a["stock"]+=_st; _a["fx"]+=_fx; _a["total"]+=_tt
# ---------- realized P&L: the private ledger sidecar is authoritative ----------
# _ragg above is NOT the source. It prices each sale at the broker snapshot's
# `Costo promedio` at-or-before the sale date, which is fee-exclusive AND stale (it
# ignores buys between that snapshot and the fill), and it never deducts sell-side
# fees. Measured against the reconciled inception-to-date walk it overstated realized
# P&L by ~10%. It survives only as an INDEPENDENT CROSS-CHECK of the sidecar's fill
# set: two separate merges of the same broker exports must agree on which fills exist.
#
# The sidecar (loaded above) carries the moving-average, all-in, split-adjusted walk
# reconciled to the broker's own `Imp X Cto` to the cent.
_segs = _rl["per_ticker_split_segments"]

# Freshness canary. Our own merge sees the raw exports; if it knows of a sell the
# sidecar's as_of predates, the sidecar's realized total is stale and must be rebuilt.
_asof = pd.Timestamp(_rl["as_of"])
_lastsell = max((s["d"] for s in _lsells), default=None)
if _lastsell is not None and _lastsell > _asof:
    raise SystemExit(f"realized sidecar STALE: ledger has a sell on {_lastsell.date()}, "
                     f"after sidecar as_of {_asof.date()} -- regenerate it")
if len(_lsells) != _rl.get("fill_count"):
    raise SystemExit(f"realized fill-set mismatch: our merge sees {len(_lsells)} sell fills, "
                     f"sidecar walked {_rl.get('fill_count')} -- the two disagree on the ledger")

# Legs and per-share identities. `interaction` is folded into Stock (the table has no
# third column), so Stock + FX must sum to Total, and (AvgSell - AvgCost) x Shares too.
for _t, _d in _segs.items():
    assert abs(_d["realized_stock_incl_interaction"] + _d["realized_fx"]
               - _d["realized_mxn"]) < 0.05, f"realized legs do not sum for {_t}"
    assert abs((_d["avg_sell_net"] - _d["avg_cost_allin"]) * _d["shares_sold"]
               - _d["realized_mxn"]) < 1.0, f"avg-price identity fails for {_t}"
REAL_TOTAL = sum(_d["realized_mxn"] for _d in _segs.values())
REAL_FX    = sum(_d["realized_fx"] for _d in _segs.values())
REAL_STOCK = REAL_TOTAL - REAL_FX
assert abs(REAL_TOTAL - _rl["equity_realized_mxn"]) < 0.05, "segments do not sum to the ledger total"

# Dollar view (2026-12-16). Until now this table's USD side was the peso amount at today's rate (plain cval), so
# its dollar TOTAL disagreed with the USD-native "Realized since inception" tile, and a sale bought with a
# cheaper peso could even show the wrong sign in dollars. The ledger carries pesos only, so each segment's
# dollar result is rebuilt here from the sidecar's markers (every equity fill since inception, each with its
# net amount in USD at its own day's rate) with the ledger's own rules: moving-average all-in cost, VGT 8:1 and
# VUG 6:1 effective 2026-04-22, any later split from the ledger's `splits`, "(pre-split)" segments before one.
# The SAME walk must reproduce every ledger segment in pesos and the sidecar's real_usd in dollars, or the
# build stops: a mismatch means markers and ledger disagree on the fills (re-walk; never loosen this).
_RSPL = {"VGT": (8.0, "2026-04-22"), "VUG": (6.0, "2026-04-22")}
for _s in _rl.get("splits") or []:
    _RSPL[_s["t"]] = (float(_s["factor"]), str(_s["ex"]))
_rpos, _rdone, _RUSD = {}, set(), {}
for _x in sorted(PK["markers"], key=lambda m: m["ts"]):
    _t, _dd = _x["t"], str(_x["d"])[:10]
    if _t in _RSPL and _t not in _rdone and _dd >= _RSPL[_t][1]:
        if _t in _rpos:
            _rpos[_t][0] *= _RSPL[_t][0]                  # shares re-based, cost unchanged
        _rdone.add(_t)
    _p = _rpos.setdefault(_t, [0.0, 0.0, 0.0])            # shares, cost MXN, cost USD
    if _x["side"] == "buy":
        _p[0] += _x["sh"]; _p[1] += _x["net_mxn"]; _p[2] += _x["net_usd"]
        continue
    _f = _x["sh"] / _p[0]
    _cm, _cu = _p[1] * _f, _p[2] * _f
    _a = _RUSD.setdefault(f"{_t} (pre-split)" if _t in _RSPL and _dd < _RSPL[_t][1] else _t,
                          {"sh": 0.0, "pro_m": 0.0, "pro_u": 0.0, "cost_m": 0.0, "cost_u": 0.0})
    _a["sh"] += _x["sh"]; _a["pro_m"] += _x["net_mxn"]; _a["pro_u"] += _x["net_usd"]
    _a["cost_m"] += _cm; _a["cost_u"] += _cu
    _p[0] -= _x["sh"]; _p[1] -= _cm; _p[2] -= _cu
if set(_RUSD) != set(_segs):
    raise SystemExit(f"realized USD: marker segments {sorted(_RUSD)} != ledger segments {sorted(_segs)} -- re-walk")
for _t, _d in _segs.items():
    _a = _RUSD[_t]
    if abs(_a["sh"] - _d["shares_sold"]) > 1e-9 or abs(_a["pro_m"] - _a["cost_m"] - _d["realized_mxn"]) > 0.05:
        raise SystemExit(f"realized USD: the marker walk does not reproduce the ledger segment {_t} -- re-walk")
REAL_USD = sum(_a["pro_u"] - _a["cost_u"] for _a in _RUSD.values())
if abs(REAL_USD - PK["real_usd"]) > 0.05:
    raise SystemExit("realized USD: the segments do not sum to the sidecar's real_usd -- re-walk")

# Rows are split SEGMENTS, not tickers: VGT's 2026-03-17 fill is in pre-split units and
# folding it into the post-split total makes Avg Sell / Avg Cost meaningless.
_RROWS = sorted(({"t": _t, "sh": _d["shares_sold"], "avg_sell": _d["avg_sell_net"],
                  "avg_cost": _d["avg_cost_allin"], "stock": _d["realized_stock_incl_interaction"],
                  "fx": _d["realized_fx"], "total": _d["realized_mxn"],
                  "avg_sell_usd": _RUSD[_t]["pro_u"] / _d["shares_sold"],
                  "avg_cost_usd": _RUSD[_t]["cost_u"] / _d["shares_sold"],
                  "total_usd": _RUSD[_t]["pro_u"] - _RUSD[_t]["cost_u"]}
                 for _t, _d in _segs.items()), key=lambda r: -r["total"])
print(f"  realized (sidecar {os.path.basename(_rlf[-1])}, as_of {_asof.date()}): "
      f"total {REAL_TOTAL:,.0f} stock {REAL_STOCK:,.0f} fx {REAL_FX:,.0f} | "
      f"{len(_RROWS)} rows | fill set agrees with our merge ({len(_lsells)}) | "
      f"USD {REAL_USD:,.0f} at each fill's own rate (= sidecar real_usd; today's-rate translation "
      f"{REAL_TOTAL / RATE:,.0f})")

def _realized_row(r):
    # Scale once, here, so the data-s sort key and the rendered cell are the same scaled
    # number -- they must never diverge, or the sort attribute republishes the real book.
    # 2026-09-23: los precios por accion de esta tabla YA NO son exactos.
    # Esta era la SEGUNDA superficie con precios de trade y el primer parche solo cubrio
    # los hovers de los markers: el sitio publicaba el precio real de una venta de QQQ,
    # listo para cruzar contra un extracto. El mismo `j` se aplica a
    # avg_sell Y avg_cost (asi el spread entre ambos se mueve <=0.30% y nada mas), solo en
    # el RENDER: `_RROWS` y todos los agregados siguen siendo reales, y el assert de la
    # identidad de arriba corre sobre el sidecar, antes de esto.
    _jr = _anon_j(r["t"], r["sh"], r["avg_sell"])
    _as, _ac = r["avg_sell"] * _jr, r["avg_cost"] * _jr
    _asu, _acu = r["avg_sell_usd"] * _jr, r["avg_cost_usd"] * _jr     # the same jitter on the dollar prices
    sh, stock, fx, total = r["sh"]*SCALE, r["stock"]*SCALE, r["fx"]*SCALE, r["total"]*SCALE
    tu = r["total_usd"] * SCALE                     # dollars: all of it is stock (a dollar holder has no peso leg)
    return (f"<tr><td data-s='{r['t']}'>{r['t']}</td>"
            f"<td data-s='{sh:.2f}'>{fmt_sh(sh)}</td>"
            f"<td data-s='{_as:.4f}'>{cval_usd(_as, _asu, 2)}</td>"
            f"<td data-s='{_ac:.4f}'>{cval_usd(_ac, _acu, 2)}</td>"
            f"<td data-s='{stock:.2f}' {_cls2(stock, tu)}>{cval_usd(stock, tu, signed=True)}</td>"
            f"<td data-s='{fx:.2f}' class='{_cl(fx)}'>{cval_usd(fx, None, signed=True)}</td>"
            f"<td data-s='{total:.2f}' {_cls2(total, tu)}>{cval_usd(total, tu, signed=True)}</td></tr>")
realized_rows = "".join(_realized_row(r) for r in _RROWS) or "<tr><td colspan='7' style='text-align:center;color:var(--muted);padding:16px'>No realized stock sales.</td></tr>"
realized_foot = (f"<tr class='h-total'><td>TOTAL</td><td></td><td></td><td></td>"
    f"<td {_cls2(REAL_STOCK, REAL_USD)}>{cval_usd(REAL_STOCK*SCALE, REAL_USD*SCALE, signed=True)}</td>"
    f"<td class='{_cl(REAL_FX)}'>{cval_usd(REAL_FX*SCALE, None, signed=True)}</td>"
    f"<td {_cls2(REAL_TOTAL, REAL_USD)}>{cval_usd(REAL_TOTAL*SCALE, REAL_USD*SCALE, signed=True)}</td></tr>")
realized_section = f"""<section class="block" id="realized"><h2>Realized P&amp;L Since Inception</h2>
<p class="note">Every closed sale since inception, walked fill by fill against a
moving-average cost basis that includes commissions and taxes; proceeds are net of
fees. Stock and FX are the same decomposition as the unrealized panel, with the small
cross term folded into Stock, so the two legs sum to Total and
(Avg&nbsp;Sell &minus; Avg&nbsp;Cost) &times; Shares reproduces it. VGT appears twice:
its March sale predates the 8:1 split, and pre- and post-split units cannot share a
per-share average. Amounts are scaled and follow the currency toggle. In dollars, each
sale counts at its own day's exchange rate and its cost at each purchase's own rate, so the
whole dollar result is Stock and the FX column shows &mdash;, as in the Holdings table;
percentages and per-share prices are exact.</p>
<div class="tile" style="padding:0 16px 8px;overflow-x:auto;-webkit-overflow-scrolling:touch">
<table class="ptable" style="min-width:560px"><thead><tr>
<th>Ticker</th><th>Shares Sold</th><th>Avg Sell</th><th>Avg Cost</th>
<th>Realized Stock</th><th>Realized FX</th><th>Total</th></tr></thead>
<tbody>{realized_rows}</tbody><tfoot>{realized_foot}</tfoot></table></div></section>"""

# ---------- unrealized return on the displayed cost basis (Holdings TOTAL row) ----------
# The Snapshot block (Market Value / Cost / P&L tiles + Realized/Unrealized/Combined
# banners) was removed 2026-10-06 at Carlos's call: it re-stated the Performance panel
# on a different denominator (cost basis vs peak capital) and read as contradicting it.
# Only the unrealized leg survives, in the Holdings TOTAL row.
# 2026-09-24: el denominador es el COST BASIS QUE SE MUESTRA (`_tot_cost_disp`, suma de la
# columna Avg Cost jitterizada), no el real -- la pagina tiene que cuadrar con lo que ella
# misma muestra; el numero real vive en el XLSX privado, que no lleva jitter.
_pnl_disp  = float(tot_val - _tot_cost_disp)
_ret_unr   = (_pnl_disp / _tot_cost_disp) if _tot_cost_disp else 0.0
print(f"  unrealized return {_ret_unr*100:+.2f}% (cost {tot_cost/SCALE:,.0f})")
# holdings TOTAL row (placed in <tfoot> so the sort/filter JS leaves it pinned)
# dollar side of the TOTAL row = the rows' own dollar cost (each fill's rate), not the peso total / today's rate
_tot_pl_usd = float(tot_val) / RATE - _H_USD["cost"]
_ret_unr_usd = _tot_pl_usd / _H_USD["cost"] if _H_USD["cost"] else 0.0
print(f"  holdings USD: cost {_H_USD['cost']:,.0f} (per-fill rate) vs {_tot_cost_disp / RATE:,.0f} at today's rate | "
      f"P/L {_tot_pl_usd:+,.0f} USD | return {_ret_unr_usd*100:+.2f}% USD vs {_ret_unr*100:+.2f}% MXN")
holdings_total = (f"<tr class='h-total'><td>TOTAL</td><td></td><td></td><td></td>"
    f"<td class='n'>{cval_usd(_tot_cost_disp, _H_USD['cost'])}</td><td class='n'>{cval(tot_val)}</td>"
    f"<td {_cls2(stock_tot, _tot_pl_usd, 'n')}>{cval_usd(stock_tot, _tot_pl_usd, signed=True)}</td>"
    f"<td class='n {_cl(fx_tot)}'>{cval_usd(fx_tot, None, signed=True)}</td>"
    f"<td {_cls2(_pnl_disp, _tot_pl_usd, 'n')}>{cval_usd(_pnl_disp, _tot_pl_usd, signed=True)}</td>"
    f"<td {_cls2(_ret_unr, _ret_unr_usd, 'n')}><span class=\"cval\" data-mxn=\"{_ret_unr*100:+.2f}%\" "
    f"data-usd=\"{_ret_unr_usd*100:+.2f}%\">{_ret_unr*100:+.2f}%</span></td></tr>")

# ---------- currency-toggle JavaScript ----------
def _arr(s): return ",".join(f"{v:.0f}" for v in s)
# USD comes from the walk's own per-fill-FX series, NOT from dividing the peso curve by
# one rate. Dividing would assert every peso converted at today's rate; the whole point
# of the dual-currency view is that they did not.
_totm = _arr(ts["total"]); _totu = _arr(ts["total_usd"])
_ream = _arr(ts["realized_pool"]); _reau = _arr(ts["realized_pool_usd"])
_by = [q["y"] for q in _MKPTS["buy"]]; _sy = [q["y"] for q in _MKPTS["sell"]]
_byu_v = [q["y_usd"] for q in _MKPTS["buy"]]; _syu_v = [q["y_usd"] for q in _MKPTS["sell"]]
_bym = ",".join(f"{v:.0f}" for v in _by); _byu = ",".join(f"{v:.0f}" for v in _byu_v)
_sym2 = ",".join(f"{v:.0f}" for v in _sy); _syu = ",".join(f"{v:.0f}" for v in _syu_v)
# Marker hover bodies, one array per currency. The toggle restyles `text` alongside
# `y`, so the pesos in a marker hover can never disagree with the axis beside it.
_j = lambda vs: ",".join(json.dumps(v, ensure_ascii=False) for v in vs)
_btm = _j([q["mxn"] for q in _MKPTS["buy"]]);  _btu = _j([q["usd"] for q in _MKPTS["buy"]])
_stm = _j([q["mxn"] for q in _MKPTS["sell"]]); _stu = _j([q["usd"] for q in _MKPTS["sell"]])
_pfd = ",".join(f'"{d.strftime("%Y-%m-%d")}"' for d in ts.index)
_num = lambda vs: ",".join(f"{v:.4f}" for v in vs)
_str = lambda vs: ",".join(json.dumps(v) for v in vs)
_pfrm, _pfru = _num(PFR["mxn"]), _num(PFR["usd"])
_pfrtm, _pfrtu = _str(PFR_TXT["mxn"]), _str(PFR_TXT["usd"])
_pfrcm, _pfrcu = _str(PFR_COL["mxn"]), _str(PFR_COL["usd"])
_pfrlm, _pfrlu = f'{_PORT["mxn"]*100:.4f}', f'{_PORT["usd"]*100:.4f}'
# one currency per chart: which traces show in each currency (from each trace's `meta`), and the text naming it
_VFIGS = {"pf-dd": f1b, "pf-peak": f4, "pf-twr": f5}       # pf-entry swaps its data instead (E6), like pf-value
_VIS = {k: {c: [(getattr(t, "meta", None) in (None, c)) for t in f.data] for c in ("mxn", "usd")}
        for k, f in _VFIGS.items()}
for _k, _f in _VFIGS.items():
    # every trace belongs to one currency, and the figure as built shows the MXN set (the page default)
    if any(getattr(t, "meta", None) not in ("mxn", "usd") for t in _f.data) or \
            [bool(t.visible) for t in _f.data] != _VIS[_k]["mxn"]:
        raise SystemExit(f"CURRENCY GUARD: {_k} would show a trace of the other currency, or one with no currency")
# the currency shown is named on each chart's y-axis (design_system's mobile tuner re-applies cached TITLES on a
# resize, so a title would revert to MXN; axis titles it leaves alone)
_TTL = {"pf-dd": {c: {"yaxis.title.text": _F1B_Y.format(c.upper())} for c in ("mxn", "usd")},
        "pf-peak": {c: {"yaxis.title.text": _F4_Y.format(c.upper())} for c in ("mxn", "usd")},
        "pf-twr": {c: {"yaxis.title.text": _F5_Y.format(c.upper())} for c in ("mxn", "usd")},
        "pf-entry": {c: {"yaxis2.title.text": _F6_Y2.format(c.upper()), "yaxis2.tickvals": _E6T2[c]}
                     for c in ("mxn", "usd")}}
_VIS_JS, _TTL_JS = json.dumps(_VIS), json.dumps(_TTL, ensure_ascii=False)
if len(f6.data) != 9 or any(len(_E6[c]["y"]) != 9 for c in _E6):
    raise SystemExit("CURRENCY GUARD: chart 6 must be ONE set of 9 traces whose data the switch swaps")
# only the USD set is shipped: the figure itself carries the MXN one (the JS keeps it before the first swap)
if [list(t.y) for t in f6.data] != _E6["mxn"]["y"] or [f6.data[4].text, f6.data[5].text] != [tuple(x) for x in _E6["mxn"]["tx"][:2]]:
    raise SystemExit("CURRENCY GUARD: chart 6 as built is not its MXN data set")
_E6_JS = json.dumps({"usd": _E6["usd"]}, ensure_ascii=False, separators=(",", ":"))
JS = """
<script>
var TOT={mxn:[__TOTM__],usd:[__TOTU__]},REAL={mxn:[__REAM__],usd:[__REAU__]};
var BUY={mxn:[__BYM__],usd:[__BYU__]},SEL={mxn:[__SYM__],usd:[__SYU__]};
var BUYT={mxn:[__BTM__],usd:[__BTU__]},SELT={mxn:[__STM__],usd:[__STU__]};
var PFD=[__PFD__],CUR='mxn',PF_CAP=__CAP__,PF_RATE=__RATE__,PF_RANGE='all';
var PFR={mxn:[__PFRM__],usd:[__PFRU__]};
var PFRT={mxn:[__PFRTM__],usd:[__PFRTU__]};
var PFRC={mxn:[__PFRCM__],usd:[__PFRCU__]};
var PFRL={mxn:__PFRLM__,usd:__PFRLU__};
// 2026-11-10: ONE currency per chart. VIS = each chart's traces visible in each currency (both exist; `meta` in the
// figure names a trace's currency), TTL = the layout text that names the currency shown.
var VIS=__VIS__,TTL=__TTL__,E6=__E6__;
function setVis(c){
  if(!window.Plotly)return;
  Object.keys(VIS).forEach(function(id){
    var d=document.getElementById(id);if(!d||!d.data)return;
    var v=VIS[id][c],ix=[];for(var i=0;i<v.length;i++)ix.push(i);
    Plotly.restyle(d,{visible:v},ix);
    if(TTL[id])Plotly.relayout(d,TTL[id][c]);
  });
  // chart 6 (entries vs the peaks): one set of traces, its data swapped per currency (as pf-value's)
  var e=document.getElementById('pf-entry');
  if(e&&e.data&&!E6.mxn){   // the figure is built in MXN: keep that set before the first swap (not shipped twice)
    var cp=function(a){return a&&a.slice?a.slice():a;};
    E6.mxn={y:e.data.map(function(t){return cp(t.y);}),cd:[cp(e.data[1].customdata),cp(e.data[3].customdata)],
      tx:[cp(e.data[4].text),cp(e.data[5].text),cp(e.data[7].text),cp(e.data[8].text)],ht:[e.data[6].hovertemplate]};
  }
  if(e&&e.data&&E6[c]){
    Plotly.restyle(e,{y:E6[c].y},[0,1,2,3,4,5,6,7,8]);
    Plotly.restyle(e,{customdata:E6[c].cd},[1,3]);
    Plotly.restyle(e,{text:E6[c].tx},[4,5,7,8]);
    Plotly.restyle(e,{hovertemplate:E6[c].ht},[6]);
    if(TTL['pf-entry'])Plotly.relayout(e,TTL['pf-entry'][c]);
  }
}
// recheck RC1-4: below 641 px the top panel of chart 6 is ~210 px wide and its day triangles covered the book line:
// 5 px there, 8 px from 641 px up (the same breakpoint as the hero panel); the bottom panel keeps chart 1's sizes
function e6Size(){
  var e=document.getElementById('pf-entry');if(!e||!e.data||!window.Plotly)return;
  var s=8;try{if(window.matchMedia('(max-width:640.98px)').matches)s=5;}catch(_e){}
  if(e.__e6s===s)return;e.__e6s=s;
  Plotly.restyle(e,{'marker.size':s},[4,5]);
}
function applyRange(m){
  PF_RANGE=m;
  var d=document.getElementById('pf-value'),dd=document.getElementById('pf-dd');
  if(!d||!window.Plotly||!PFD.length)return;
  var i0=0;
  if(m!=='all'){
    var p=PFD[PFD.length-1].split('-');
    var last=new Date(+p[0],+p[1]-1,+p[2]);
    last.setMonth(last.getMonth()-parseInt(m,10));
    var iso=last.toISOString().slice(0,10);
    while(i0<PFD.length-1&&PFD[i0]<iso)i0++;
  }
  var xr=[PFD[i0],PFD[PFD.length-1]];
  var lo=Infinity,hi=-Infinity,T=TOT[CUR],R=REAL[CUR],i;
  for(i=i0;i<T.length;i++){if(T[i]<lo)lo=T[i];if(T[i]>hi)hi=T[i];if(R[i]<lo)lo=R[i];if(R[i]>hi)hi=R[i];}
  var pad=(hi-lo)*0.07||1;
  Plotly.relayout(d,{'xaxis.range':xr,'yaxis.range':[lo-pad,hi+pad]});
  if(dd)Plotly.relayout(dd,{'xaxis.range':xr});
  document.querySelectorAll('[data-pr]').forEach(function(b){
    b.classList.toggle('on',b.getAttribute('data-pr')===String(m));});
}
function setCurrency(c){
  if(c!=='usd')c='mxn';
  CUR=c;
  document.querySelectorAll('.cval').forEach(function(e){e.textContent=e.dataset[c];});
  // a cell whose SIGN can differ by currency (dollar P/L, dollar return) carries both colours (2026-12-02)
  document.querySelectorAll('[data-cls-usd]').forEach(function(e){
    e.classList.remove('pos','neg');e.classList.add(c==='usd'?e.dataset.clsUsd:e.dataset.clsMxn);});
  document.querySelectorAll('.ccy-toggle button').forEach(function(b){
    var on=b.dataset.cur===c;b.classList.toggle('active',on);b.setAttribute('aria-pressed',on?'true':'false');});
  // per-viewer convenience only (never shared, never read back by anything else); private windows may refuse it
  try{window.localStorage.setItem('ltcma-portfolio-ccy',c);}catch(_e){}
  setVis(c);
  var lbl=document.getElementById('ccy-label');
  if(lbl) lbl.textContent=c.toUpperCase();
  var rel=document.getElementById('pf-rel');
  if(rel&&window.Plotly&&PFR[c]){
    // A holding's return is not currency-invariant: the bars, their labels, the
    // ahead/behind colouring AND the portfolio reference line all move with the toggle.
    Plotly.restyle(rel,{x:[PFR[c]],text:[PFRT[c]],'marker.color':[PFRC[c]]},[0]);
    Plotly.relayout(rel,{'shapes[0].x0':PFRL[c],'shapes[0].x1':PFRL[c],
      'annotations[0].x':PFRL[c],
      'annotations[0].text':'portfolio '+(PFRL[c]>=0?'+':'')+PFRL[c].toFixed(2)+'%'});
  }
  var d=document.getElementById('pf-value');
  if(d&&window.Plotly){
    Plotly.restyle(d,{y:[TOT[c],REAL[c],BUY[c],SEL[c]]},[0,1,2,3]);
    Plotly.restyle(d,{text:[BUYT[c],SELT[c]]},[2,3]);
    Plotly.relayout(d,{'yaxis.title.text':c.toUpperCase()+' (scaled)'});
    applyRange(PF_RANGE);
  }
}
document.addEventListener('DOMContentLoaded',function(){
  var c0='mxn';
  try{var s0=window.localStorage.getItem('ltcma-portfolio-ccy');if(s0==='usd'||s0==='mxn')c0=s0;}catch(_e){}
  setCurrency(c0);
  e6Size();
  try{var q6=window.matchMedia('(max-width:640.98px)');
    if(q6.addEventListener)q6.addEventListener('change',e6Size);else if(q6.addListener)q6.addListener(e6Size);}catch(_e){}
  document.querySelectorAll('[data-pr]').forEach(function(b){
    b.addEventListener('click',function(){applyRange(b.getAttribute('data-pr'));});});
  // holdings table: click-to-sort headers + ticker filter + "/" shortcut
  var tb=document.getElementById('h-body');
  if(tb){
    var heads=document.querySelectorAll('#h-table thead th');
    heads.forEach(function(th,ci){
      th.classList.add('sortable');
      var arr=document.createElement('span');arr.className='arr';th.appendChild(arr);
      th.addEventListener('click',function(){
        var asc=th.getAttribute('data-dir')!=='asc';
        heads.forEach(function(h){h.removeAttribute('data-dir');
          var a=h.querySelector('.arr');if(a)a.textContent='';});
        th.setAttribute('data-dir',asc?'asc':'desc');
        arr.textContent=asc?'\\u25B4':'\\u25BE';
        var rows=Array.prototype.slice.call(tb.rows);
        rows.sort(function(a,b){
          var x=a.cells[ci].getAttribute('data-s'),y=b.cells[ci].getAttribute('data-s');
          var nx=parseFloat(x),ny=parseFloat(y),c;
          if(isFinite(nx)&&isFinite(ny))c=nx-ny;else c=String(x).localeCompare(String(y));
          return asc?c:-c;});
        rows.forEach(function(r){tb.appendChild(r);});
      });
    });
    var search=document.getElementById('h-search');
    if(search){
      search.addEventListener('input',function(){
        var q=search.value.trim().toUpperCase();
        Array.prototype.forEach.call(tb.rows,function(r){
          r.style.display=(!q||r.cells[0].textContent.toUpperCase().indexOf(q)>-1)?'':'none';});
      });
      document.addEventListener('keydown',function(e){
        var ae=document.activeElement,tag=ae&&ae.tagName;
        if(e.key==='/'&&ae!==search&&tag!=='INPUT'&&tag!=='TEXTAREA'){
          e.preventDefault();search.focus();
          search.scrollIntoView({block:'center',behavior:'smooth'});}
        if(e.key==='Escape'&&ae===search){search.value='';
          search.dispatchEvent(new Event('input'));search.blur();}
      });
    }
  }
});
</script>
""".replace("__TOTM__", _totm).replace("__TOTU__", _totu).replace("__REAM__", _ream).replace("__REAU__", _reau).replace("__BYM__", _bym).replace("__BYU__", _byu).replace("__SYM__", _sym2).replace("__SYU__", _syu).replace("__BTM__", _btm).replace("__BTU__", _btu).replace("__STM__", _stm).replace("__STU__", _stu).replace("__PFD__", _pfd).replace("__CAP__", f"{CAPITAL:.0f}").replace("__RATE__", f"{RATE:.6f}").replace("__PFRM__", _pfrm).replace("__PFRU__", _pfru).replace("__PFRTM__", _pfrtm).replace("__PFRTU__", _pfrtu).replace("__PFRCM__", _pfrcm).replace("__PFRCU__", _pfrcu).replace("__PFRLM__", _pfrlm).replace("__PFRLU__", _pfrlu).replace("__VIS__", _VIS_JS).replace("__TTL__", _TTL_JS).replace("__E6__", _E6_JS)

PLOTLY = "https://cdn.plot.ly/plotly-2.35.0.min.js"

HTML = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Carlos Duarte — Portfolio</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Spectral:wght@400;500;600&family=Inter:wght@400;500&family=JetBrains+Mono:wght@400;500&display=swap">
{CSS_LINKS}<link rel="stylesheet" href="style.css"><script src="{PLOTLY}"></script>
<style>
/* portfolio coherence fixes (2026-06-15):
   - symmetric P/L colours: .ptable td sets the ink colour and out-specifies bare .pos,
     so positives rendered black while span-wrapped negatives stayed red. Raise specificity.
   The local `thead th{{position:static}}` patch is gone (2026-07-10): the sticky-inside-a
   -scroll-tile bug it worked around was global, not portfolio-specific, and is now fixed
   at the source in 17_build_site.py (style.css). It had masked the same overlap on
   index/strategies/stocks/research for three weeks. */
.ptable td.pos{{color:var(--pos)}}
.ptable td.neg{{color:var(--neg)}}
.ptable tr.h-total td{{font-weight:700;border-top:2px solid var(--line-strong);background:#fbfaf8}}
.ptable tr.h-total td:first-child{{letter-spacing:.06em;color:var(--ink)}}
/* 2026-11-10: ONE currency switch for every figure and chart on the page, in a thin bar that stays under the header
   while the page scrolls. Colours: design-system tokens only. */
/* wave r3: the switch is written here as r2's .ccy-bar and moved by design_system.otp_insert into the right end of
   the page's sticky "On this page" bar: ONE sticky strip (sections | MXN USD); anchors and table heads clear that bar
   through --otph (design_system ET_CSS) */
.ccy-in{{display:inline-flex;align-items:center;gap:10px}}
.ccy-lbl{{font-size:11.5px;font-weight:500;letter-spacing:.07em;text-transform:uppercase;color:var(--sec)}}
.ccy-sub{{font-size:12.5px;color:var(--muted)}}
@media(max-width:{BP_SM}px){{.ccy-sub{{display:none}}}}
</style></head>
<body><header class="shell"><div class="shell-in">
<span class="brand">Carlos Duarte&nbsp;·&nbsp;<b>Quantitative Research</b></span>{NAV}
</div></header>
{hero_for("portfolio.html", f'''<p class="kicker">Portfolio</p>
<h1>Stock Portfolio Tracker</h1>
<p class="lede">A live view of the broker equity book &mdash; every position
measured against its cost basis and against the portfolio as a whole.
Market values convert between Mexican pesos and US dollars at the current rate; dollar cost and P&amp;L in
the Holdings and Realized tables, the performance tiles, the curves and the trade markers carry each
trade&rsquo;s own exchange rate.</p>
<p class="asof">As of {asof} &middot; broker equity holdings &middot;
USD/MXN {RATE:.4f}</p>''', DOCS)}
<main class="container">
<div class="ccy-bar"><div class="ccy-in" role="group" aria-label="Currency for every figure and chart on this page">
<span class="ccy-lbl">Currency</span><span class="ccy-sub">one switch for the whole page</span>
<div class="ccy-toggle">
<button type="button" data-cur="mxn" class="active" aria-pressed="true" onclick="setCurrency('mxn')">MXN</button>
<button type="button" data-cur="usd" aria-pressed="false" onclick="setCurrency('usd')">USD</button></div></div></div>
<section class="block" id="performance"><h2>Performance</h2>
<p class="asof" style="margin-top:-.9rem;margin-bottom:1.2rem">Performance as of {PK['as_of']}
&middot; share counts independently reconciled to {RECON_ASOF} &middot; USD/MXN
{PK['fx_today']:.4f} (fixed at build)</p>
{note('''<b>Display note:</b> figures are scaled by a fixed
constant for confidentiality &mdash; magnitudes are illustrative, not the real
amounts; prices, returns and weights are exact.''', "disclosure", cls="pf-disc")}
<noscript><p class="nt nt-d">JavaScript is off, so the page stays in pesos and the charts do not draw.</p></noscript>
<div class="metrics" style="grid-template-columns:repeat(5,1fr)">{kpi_money}</div>
<div class="metrics" style="grid-template-columns:repeat(5,1fr);margin-top:1.2rem">{kpi_ret}</div>
{note('''<p>Pesos by default, the book&rsquo;s own currency. The switch above (it stays in reach as you
scroll) moves every figure and every chart on this page to US dollars and back, one currency at a time; your choice
is remembered on this device only.</p>
<p>Positions and cost basis come
from the broker statement (source of truth), re-priced live. <b>Accounting:</b>
every position is measured against its cost basis &mdash;
Return = (market value &divide; cost) &minus; 1. For US-dollar holdings the peso
P/L is split into <b>Stock</b> (the US price move at the exchange rate we bought
at) and <b>FX</b> (the peso's move on the original cost); the two sum to Total
P/L = market value &minus; cost. (Stock here folds in a small price&times;FX
interaction term, itemized separately in <b>FX Attribution</b> below.) The MXN money-fund
cash sleeve, FX positions and non-custodian bank cash are excluded from the equity
book.</p>
<p><b>Two standard measures, and no assumed base behind either.</b>
<b>Money-weighted</b> is the internal rate of return of every dated buy and sale against
today&rsquo;s market value &mdash; what the money earned, sized and timed as it actually was.
<b>Time-weighted</b> chain-links daily returns with the flows stripped out &mdash; what the
decisions earned. No peak-capital or fixed-base denominator is used anywhere on this page.</p>''', "method",
"How these figures are built: the currency switch, the scaling, the accounting, the two return measures")}
<div class="tile chart" style="margin-top:1.5rem"><div class="ch">{div(f4, "pf-peak")}</div></div>
<p class="note" style="margin-top:.8rem">Each point is the money-weighted return from the
first trade to that day: the one rate at which every buy and sale up to then, and that
day&rsquo;s value, net to zero &mdash; expressed {_MW_LBL}, as the record is
{"over" if MW["annualized"] else "under"} a year old. The grey line puts the identical cash
flows into the S&amp;P 500 on the same dates, so both face exactly the same money. The chart shows the
currency the switch above is set to; how much of the return is the currency, not the investing, is stated
once, in FX Attribution below.</p>
<div class="tile chart" style="margin-top:1.5rem"><div class="ch">{div(f5, "pf-twr")}</div></div>
<div class="twonote">
<div><h4>MWRR &mdash; what the money earned</h4>
<p>The internal rate of return of every dated trade against today&rsquo;s value, over the
{MW['days']} days since the first trade ({_MW_LBL}). It weighs each return by how much was
invested and for how long &mdash; no peak, no average, no assumed base. Its figure is the MWRR tile
above, in the currency the switch shows.</p></div>
<div><h4>TWRR &mdash; what the decisions earned</h4>
<p>Daily returns chain-linked with deposits and withdrawals stripped out. This is
<b>what the decisions earned</b>, independent of how much money happened to be in at
the time. It is the industry standard (GIPS) and the only one of the two that can
fairly be set against an index.</p></div></div>
<p class="note"><b>Both numbers are true and they are not interchangeable.</b>
Money-weighted sits {pktxt(_MWTW("usd"), _MWTW("mxn"))}.
Quoting either one without saying which it is, is the mistake this panel exists to
prevent.</p>
<p class="note">Against the index, both ways. On <b>decisions</b>, year to date, the vs index tile is the
book&rsquo;s TWRR less the S&amp;P 500 from the {_YE} close. The book bought nothing before {_FT}:
staying out was a decision, so its year counts those weeks at 0% while the index carries
whatever it did over them. On <b>money</b> &mdash;
putting the identical {len(PK['markers'])} cash movements into SPY on the identical
dates, the S&amp;P, same money tile &mdash; the book&rsquo;s money-weighted return is
{pktxt(_MWSP("usd"), _MWSP("mxn"))}. The second is
the harder test and the one that cannot be flattered by the timing of the flows: both
sides receive exactly the same money on exactly the same days.</p>
<p class="note"><b>What this does not prove.</b> {RECON_ASOF} is the last date on which
an independent broker statement confirmed these share counts (20 of 20 matched).
Positions after it are walked forward from the transaction blotter, which reconciles to
the published book to the centavo &mdash; but a trade that never reached the blotter
would not show up until a newer statement is loaded. The peso series also carries a
small approximation between its endpoints, where the one peso-quoted holding is ramped
rather than marked daily; every headline figure above reads an endpoint, where it is
exact.</p></section>
<section class="block" id="entries"><h2>When I bought and sold, against the market&rsquo;s and my book&rsquo;s peaks</h2>
<p class="note">One date axis for what the charts around it show apart: on top, the time-weighted return this year
of the book and of the S&amp;P 500 (the two lines of the chart above, flows removed &mdash; the decisions, not the
deposits); below, the capital deployed, the open cost basis (the same scaled series as the cost-basis line in the
next chart); and that chart&rsquo;s trading days this year &mdash;
<span style="color:var(--pos)">&#9650;</span> buys, <span style="color:var(--neg)">&#9660;</span> sells; on the
bottom panel sized by the amount dealt. Each line is shaded from itself up to its own running peak (no shading
means a new high), so an entry made deep in a dip or an exit made at a peak shows as a triangle in or out of the
shading; the hover gives the fall from that peak in percent.
For privacy the marker days carry a small offset (a day or so), so read entry and exit timing to within a couple
of trading days; the distances below the peaks are read on the day shown. Hover or tap a day for both lines; a
triangle for the trades behind it. One currency at a time: the switch at the top of the page.</p>
<div class="tile chart"><div class="ch">{div(f6, "pf-entry")}</div></div>
<p class="note" style="margin-top:.8rem">Timing read off a chart is a description of what happened, not a test of
skill and not a recommendation; past performance is no guide to the future. Money levels carry the
page&rsquo;s display scaling; returns are exact.</p></section>
<section class="block" id="value"><h2>Market Value vs Cost Basis</h2>
<p class="asof" style="margin-top:-.9rem;margin-bottom:1.2rem">Equity curve as of
{_CURVE_ASOF} &middot; trades through {_MK_LAST_S} &middot; {_N_BUYD} buy days
&middot; {_N_SELLD} sell days</p>
<p class="note">The gap between the two lines is unrealized P&amp;L. Triangles mark
every day the book traded &mdash; <span style="color:var(--pos)">&#9650;</span> buys,
<span style="color:var(--neg)">&#9660;</span> sells &mdash; sized by the amount dealt
that day. Hover one for the tickers, share counts and prices behind it; click a legend
entry to hide a series.</p>
<div class="btctl"><div class="btranges">
<button class="btr on" data-pr="all">All</button>
<button class="btr" data-pr="6">6M</button>
<button class="btr" data-pr="3">3M</button>
<button class="btr" data-pr="1">1M</button>
</div><span class="btlbl">window &middot; hover for daily detail</span></div>
<div class="tile chart"><div class="ch">{div(f1, "pf-value")}</div></div>
<div class="tile chart" style="margin-top:1.5rem"><div class="ch">{div(f1b, "pf-dd")}</div></div>
<p class="note" style="margin-top:.8rem">Drawdown is measured on the time-weighted
return, not on market value: selling a position lowers market value without losing
anything, so a market-value drawdown would read every sale as a loss. Dollars and
pesos differ by the peso&rsquo;s move. Trade markers come
from the same broker transaction ledger as the realized table below; share counts
and peso amounts in the hover carry the page&rsquo;s display scaling, prices do
not. <b>NEW</b> flags the first purchase of a name, <b>CLOSE</b> a sale that takes
the position to zero.</p></section>
{fxa_section}
<section class="block" id="holdings"><h2>Holdings</h2>
<input type="search" id="h-search" class="tsearch" placeholder="Filter holdings&hellip; press /"
 aria-label="Filter holdings by ticker">
<div class="tile" style="padding:0 16px 8px;overflow-x:auto;-webkit-overflow-scrolling:touch">
<table class="ptable" id="h-table" style="min-width:680px"><thead><tr><th>Holding</th><th>Shares</th>
<th>Avg Cost</th><th>Price</th><th>Cost</th><th>Value</th>
<th>Stock P/L</th><th>FX P/L</th><th>Total P/L</th><th>Return</th></tr></thead>
<tbody id="h-body">{rows}</tbody><tfoot>{holdings_total}</tfoot></table></div>
<p class="note" style="margin-top:.8rem">Click a column header to sort; type to
filter. Sorting and filtering are display-only; the TOTAL row stays pinned.</p></section>
{realized_section}
<section class="block" id="relative"><h2>Portfolio vs Its Holdings</h2>
<div class="grid"><div class="tile chart"><div class="ch">{div(f2, "pf-rel")}</div></div>
<div class="tile chart"><div class="ch">{div(f3, "pf-alloc")}</div></div></div></section>
</main>
<footer class="shell-foot"><div class="container"><p>Figures scaled for
confidentiality. Research and monitoring, not investment advice.</p>{credits_for("portfolio.html")}</div></footer>
{JS}</body></html>"""

# --- confidentiality guard -------------------------------------------------
# Nothing derived from the real book may reach docs/ unscaled. Rendered cells were
# audited by eye; data-s sort attributes were not, and carried the real realized
# P&L to the public site for three weeks (c5ae501, 2026-06-15). Fail the build
# rather than publish. Per-share prices and % returns are exact by design and are
# not checked here.
assert SCALE == 1.8, f"confidentiality scale factor is {SCALE}, expected 1.8"
_leaked = [f"{r['t']}.{k}={r[k]:,.2f}"
           for r in _RROWS
           for k in ("sh", "stock", "fx", "total")
           if abs(r[k]) > 0.005 and f"data-s='{r[k]:.2f}'" in HTML]
if _leaked:
    raise SystemExit("CONFIDENTIALITY GUARD FAILED: unscaled real values in data-s -> "
                     + ", ".join(_leaked))
# Same rule for the trade-marker hovers added 2026-08-12. They publish share counts and
# peso totals, so both must carry the display scaling -- the retired blotter hover
# shipped RAW fill shares beside the scaled holdings table, which hands a reader the
# ratio for any name it could be matched against. Regenerate each hover body WITHOUT
# the scaling and fail if that string reached the page, in either JSON escaping.
def _mk_raw(_d, _k, _r, _cur="mxn"):
    """La version VERDADERAMENTE cruda: sin escala y sin jitter. Si esa cadena llega a
    la pagina, la anonimizacion no corrio. (round 1: also the dollar body, each fill at its own rate)"""
    _o = ["<b>%s</b> · %s %s" % ("▲ Buy" if _k == "buy" else "▼ Sell",
                                 format(_r[_cur], ",.0f"), _cur.upper())]
    for _m, _t, _sh, _px in sorted(_r["lines"], key=lambda x: -x[0])[:_MK_LINECAP]:
        _o.append(f"{_t} {fmt_sh(_sh)} @ {_px / (1.0 if _cur == 'mxn' else _MKFX[(_d, _k, _t)]):,.2f}")
    if len(_r["lines"]) > _MK_LINECAP:
        _o.append(f"··· +{len(_r['lines']) - _MK_LINECAP} more")
    return "<br>".join(_o)
_mkleak = [f"{_d.date()} {_k} {_c}" for (_d, _k), _r in _MKDAY.items() if _d >= _MK_WINDOW_START
           for _c in ("mxn", "usd") for _s in [_mk_raw(_d, _k, _r, _c)]
           if json.dumps(_s) in HTML or json.dumps(_s, ensure_ascii=False) in HTML
           or _s.split("<br>")[0] in HTML]
if _mkleak:
    raise SystemExit("CONFIDENTIALITY GUARD FAILED: unscaled trade-marker hover reached "
                     "the chart -> " + ", ".join(_mkleak))
# Naming the factor in prose lets any reader undo the scaling. Say "scaled by a fixed
# constant", never the number. (WEBSITE_DEPLOY.md rule 1.)
# --- GUARD: el jitter se mantiene dentro de la banda declarada -------------------
# Si alguna vez se afloja _ANON_SPAN por accidente, el benchmark publicado dejaria de
# ser comparable con el real. Se comprueba CADA trade, no el promedio.
_jbad = [(_tq, _pxq, _anon_j(_tq, _shq, _pxq))
         for (_dq, _kq), _rq in _MKDAY.items() if _dq >= _MK_WINDOW_START
         for _mq, _tq, _shq, _pxq in _rq["lines"]
         if abs(_anon_j(_tq, _shq, _pxq) - 1.0) > _ANON_HARDCAP]
if _jbad:
    raise SystemExit("ANON GUARD FAILED: jitter fuera de +/-%.2f%% en %d trade(s) -> %s"
                     % (100 * _ANON_HARDCAP, len(_jbad),
                        ", ".join("%s @ %.2f (%+.3f%%)" % (a, b, 100 * (c - 1))
                                  for a, b, c in _jbad[:5])))
_jall = [abs(_anon_j(_tq, _shq, _pxq) - 1.0)
         for (_dq, _kq), _rq in _MKDAY.items() if _dq >= _MK_WINDOW_START
         for _mq, _tq, _shq, _pxq in _rq["lines"]]
print("  jitter: %d trades | |eps| min %.3f%% max %.3f%% medio %.3f%% (banda %.2f-%.2f%%)"
      % (len(_jall), 100 * min(_jall), 100 * max(_jall),
         100 * sum(_jall) / len(_jall), 100 * _ANON_MIN, 100 * _ANON_SPAN))

# --- GUARD: ningun Avg Cost del sitio coincide con el del XLSX privado ------------
# Cruce directo contra el entregable real de Carlos. El `Costo promedio` del sitio es el
# costo por accion REAL cuando no se jitteriza (SCALE se cancela en cost/shares), asi que
# coincidiria al centavo con la hoja `Portafolio equity` del XLSX y con la columna
# homonima del `Detalle de Portafolio` del broker.
# El XLSX vive en Downloads y puede no existir en una corrida programada: si falta se
# avisa fuerte y no se rompe el job diario; si esta, se exige cero coincidencias.
# El nombre se pinaba a `asof`, asi que el guard dejo de correr en cuanto la pagina
# avanzo a 2026-09-24 y el XLSX seguia siendo el del 23 -- degradado silencioso a WARN.
# Se toma el MAS RECIENTE que exista y se imprime cual, que es la unica forma de saber
# contra que se comparo.
import glob as _gg
_cands = sorted(_gg.glob(paths.cuser("Downloads", "Portfolio_REAL_*.xlsx")))
_XLSXP = _cands[-1] if _cands else paths.cuser("Downloads", "Portfolio_REAL_%s.xlsx" % asof)
try:
    from openpyxl import load_workbook as _lwb
    _ws = _lwb(_XLSXP, read_only=True, data_only=True)["Portafolio equity"]
    _hdr = [c.value for c in next(_ws.iter_rows(min_row=1, max_row=1))]
    _ci = _hdr.index("Costo prom.")
    _xac = [(r[0].value, float(r[_ci].value)) for r in _ws.iter_rows(min_row=2)
            if r[0].value and r[_ci].value and str(r[0].value) != "TOTAL"]
    _match = [f"{tk}={v:.4f}" for tk, v in _xac if f"data-s='{v:.6f}'" in HTML]
    if _match:
        raise SystemExit("ANON GUARD FAILED: Avg Cost del sitio identico al del XLSX "
                         "privado -> " + ", ".join(_match[:8]))
    print("  avg-cost cross-check vs %s: 0 de %d coinciden"
          % (os.path.basename(_XLSXP), len(_xac)))
except SystemExit:
    raise
except Exception as _xe:
    print("  ** WARN: no se pudo cruzar Avg Cost contra el XLSX privado (%s) -- "
          "el guard NO corrio **" % str(_xe)[:60])

# --- GUARD: ningun precio por accion REAL llega a una superficie de precios --------
# Dos superficies publican precio de trade: el hover de los markers y la tabla de
# Realizados. El primer parche solo cubrio la primera, asi que la segunda publicaba
# el precio real de una venta de QQQ.
# ⚠️ Un barrido de subcadena sobre TODO el HTML no sirve: un numero suelto coincide por
# mil razones inocentes (ticks de eje, puntos de la curva, la conversion a USD de otra
# cosa). Ese intento dio 5 falsos positivos. Se comprueban las CELDAS concretas, con el
# mismo formato con que se emiten.
_pleak = []
for _rq in _RROWS:
    for _lab, _v in (("avg_sell", _rq["avg_sell"]), ("avg_cost", _rq["avg_cost"])):
        if f"data-s='{_v:.4f}'" in HTML:
            _pleak.append("realizados %s %s=%.4f" % (_rq["t"], _lab, _v))
if _pleak:
    raise SystemExit("ANON GUARD FAILED: precio real por accion en la tabla de "
                     "Realizados -> " + ", ".join(_pleak[:6]))

# --- GUARD: ningun precio de trade publicado coincide con el del broker ----------
# Se reconstruye "@ <precio real>" tal como se imprimiria SIN jitter y se exige ausencia,
# en ambas monedas.
_pxleak = []
for (_dq, _kq), _rq in _MKDAY.items():
    if _dq < _MK_WINDOW_START:
        continue
    for _mq, _tq, _shq, _pxq in sorted(_rq["lines"], key=lambda x: -x[0])[:_MK_LINECAP]:
        # round 1 (DC-3): the USD hover divides by the fill's OWN rate, so that is the unjittered dollar price to look
        # for (today's rate is no longer used there; a jittered price at a fill rate can coincide with an unjittered
        # one at today's rate to the cent, which is not a broker figure)
        for _dvq in (1.0, _MKFX[(_dq, _kq, _tq)]):
            _sq = f"{_tq} {fmt_sh(_shq * SCALE)} @ {_pxq / _dvq:,.2f}"
            if _sq in HTML:
                _pxleak.append("%s %s" % (_dq, _sq))
if _pxleak:
    raise SystemExit("ANON GUARD FAILED: precio de trade sin jitter en la pagina -> "
                     + ", ".join(_pxleak[:6]))

# --- GUARD: el sitio no menciona al broker ---------------------------------------
# ⚠️ Un grep case-insensitive crudo NO sirve: los payloads base64 de Plotly traen "GBm"
# por casualidad (51 falsos positivos contra 10 menciones reales el 2026-09-23), asi que
# el guard nunca pasaria y acabaria desactivado. Se limpian los blobs base64 y los
# escapes \uXXXX ANTES de buscar. Unica excepcion permitida: la frase exacta del CV.
import re as _re_anon
_ALLOWED_CV = "afiliado a gbm"
_BSL = chr(92)                     # sin backslash literal: evita niveles de escape
_clean = _re_anon.sub(_BSL * 2 + "u[0-9a-fA-F]{4}", "", HTML)
_clean = _re_anon.sub(r"[A-Za-z0-9+/]{40,}={0,2}", " ", _clean)
_cl = _clean.lower()
_bad = [_clean[max(0, m.start() - 45):m.start() + 45]
        for m in _re_anon.finditer(r"gbm|grupo burs|homebroker", _cl)
        if _ALLOWED_CV not in _cl[max(0, m.start() - 20):m.start() + 20]]
if _bad:
    raise SystemExit("ANON GUARD FAILED: el sitio menciona al broker -> "
                     + " | ".join(s.replace(chr(10), " ") for s in _bad[:5]))
print("  anon guard OK | %d markers con jitter | 0 menciones del broker" % len(_mkf))

_told = [p for p in (f"&times;{SCALE}", f"x{SCALE}", f"×{SCALE}") if p in HTML]
if _told:
    raise SystemExit(f"CONFIDENTIALITY GUARD FAILED: page names the scale factor -> {_told}")
print(f"  confidentiality guard OK | scale factor x{SCALE} not disclosed | "
      f"{len(_RROWS)} realized rows checked")

# Chart guard on the FINAL bytes (2026-09-29): the '+' sign flag makes plotly.js 2.35 drop
# the whole hover format, and a numeric tickformat on a date axis prints ",.2f" as ticks.
# Machine-readable mark coverage for guard_freshness.py: a date stamp says nothing about
# whether the NUMBERS under it moved (2026-09-30: "As of today" over six 09-23 prices).
HTML = HTML.replace("</head>", f'<meta name="ltcma-marks" content="asof={priced_at};'
                    f'marked={len(MARK)};held={len(_HELD)};stale={",".join(MARKS_STALE)}">'
                    "\n</head>", 1)
from design_system import guard_plotly_html
print(f"  plotly html guard OK | {guard_plotly_html(HTML, 'portfolio.html')} charts")

# The home's executive summary (2026-11-10) quotes this page's return tiles in its "Hold" card. 17 builds it from the
# same sidecar with the same two functions; when docs/index.html was built from THIS sidecar vintage (same as_of: the
# daily refresh runs 17 minutes before 18), its four figures must equal this page's tiles exactly, or the build fails.
import re as _reS
try:
    _ix = open(f"{DOCS}/index.html", encoding="utf-8").read()
except OSError:
    _ix = ""
_hm = _reS.search(r'data-sum-asof="([^"]+)"', _ix)
if _hm and _hm.group(1) == str(PK["as_of"]):
    _mine = {"twrr_usd": f"{BOOK_YTD_USD*100:+.2f}%", "spy_usd": f"{SPY_YTD_USD*100:+.2f}%",
             "mwrr_usd": f"{MW['book_usd']*100:+.2f}%", "alpha_usd": f"{(BOOK_YTD_USD - SPY_YTD_USD)*100:+.2f} pp",
             # 2026-11-10: the Hold card also carries the peso row (merged from the old Live Portfolio section)
             "twrr_mxn": f"{BOOK_YTD_MXN*100:+.2f}%", "spy_mxn": f"{SPY_YTD_MXN*100:+.2f}%",
             "mwrr_mxn": f"{MW['book_mxn']*100:+.2f}%", "alpha_mxn": f"{(BOOK_YTD_MXN - SPY_YTD_MXN)*100:+.2f} pp"}
    for _k, _v in _mine.items():
        _got = _reS.search(r'data-sum="%s">([^<]+)<' % _k, _ix)
        if not _got or _got.group(1) != _v or f'data-{_k[-3:]}="{_v}"' not in HTML:
            raise SystemExit(f"SUMMARY GUARD: index.html {_k} = {_got.group(1) if _got else None!r}, "
                             f"portfolio.html tile = {_v!r} (same sidecar {PK['as_of']})")
    # the Portfolio hub card counts the open positions: the rows of this page's Holdings table
    _hub_n = _reS.search(r'data-sum="hub:portfolio.html">(\d+) holdings<', _ix)
    if _hub_n and int(_hub_n.group(1)) != len(latest):      # a count, not a figure 17 restates: WARN (ds_gate R6 FAILs)
        print(f"  WARN home Portfolio hub says {_hub_n.group(1)} holdings, the Holdings table here has "
              f"{len(latest)} rows (same sidecar {PK['as_of']})")
    print(f"  home summary cross-check OK | Hold card = this page's tiles ({', '.join(_mine.values())})"
          + (f" | hub {_hub_n.group(1)} holdings = the table" if _hub_n else ""))
else:
    print(f"  home summary cross-check skipped (index.html built from "
          f"{_hm.group(1) if _hm else 'no summary'}, this page from {PK['as_of']})")
_FINAL = themed(HTML, "portfolio.html")


# --- ENTRIES GUARD on the FINAL bytes (round 1, review DC-2): the checks above read the build's intermediates; what a
# reader downloads is the figure JSON of #pf-entry (the MXN set) and the E6 object of the switch script (the USD set).
# Both are decoded from the page and compared with values recomputed HERE from the private sidecar -- every money
# level must be the sidecar's cost basis x SCALE (rounded as shipped), the lines must end at the TWRR / S&P tiles,
# the below-peak hover at the recomputed distance, and the hover text must be chart 1's body + the peak line.
def _e6_html_guard(page):
    import base64 as _b64

    def _dec(v):
        if isinstance(v, dict) and "bdata" in v:
            return [float(x) for x in np.frombuffer(_b64.b64decode(v["bdata"]), dtype=np.dtype(v["dtype"]))]
        return list(v) if v is not None else []

    _calls = {did: (data, lay) for did, data, lay in __import__("design_system")._plotly_calls(page)}
    if "pf-entry" not in _calls:
        raise SystemExit("ENTRIES GUARD (page): #pf-entry is not in the page")
    _fig = _calls["pf-entry"][0]
    _i = page.find("E6=", page.find("var VIS="))
    if _i < 0:
        raise SystemExit("ENTRIES GUARD (page): the E6 object of the currency switch is not in the page")
    _shipped = json.JSONDecoder().raw_decode(page, _i + 3)[0]
    if set(_shipped) != {"usd"}:
        raise SystemExit(f"ENTRIES GUARD (page): E6 ships {sorted(_shipped)}, expected the USD set only")
    _cv = [c for c in PK["curve"] if pd.Timestamp(c["d"]) >= _E0]
    _pth = [p for p in YTD["path"]]

    def _expect(c):
        cost = [(pd.Timestamp(x["d"]), float(x[f"cost_{c}"])) for x in _cv]
        at = lambda d: next((v for dd, v in reversed(cost) if dd <= d), None)
        mk = {k: [q for q in _MKPTS[k] if q["d"] >= _E0] for k in ("buy", "sell")}
        ix = {}
        for s in ("book", "spy"):
            seq = pd.Series([1.0 + float(p[f"{s}_{c}"]) for p in _pth], index=pd.to_datetime([p["d"] for p in _pth]))
            seq = seq[~seq.index.duplicated(keep="last")].sort_index()
            ix[s] = (seq, (1.0 - seq / seq.cummax()) * 100.0)
        return dict(cap=[round(v * SCALE) for _, v in cost],
                    mcap={k: [round(at(q["d"]) * SCALE) for q in mk[k]] for k in mk},
                    end={"book": round((BOOK_YTD_MXN if c == "mxn" else BOOK_YTD_USD) * 100, 4),
                         "spy": round((SPY_YTD_MXN if c == "mxn" else SPY_YTD_USD) * 100, 4)},
                    below={s: [round(v, 4) for v in ix[s][1]] for s in ix},
                    body={k: [q[c] for q in mk[k]] for k in mk})

    for c, (Y, CD, TX) in (("mxn", ([_dec(t.get("y")) for t in _fig], [_dec(_fig[1].get("customdata")),
                                                                         _dec(_fig[3].get("customdata"))],
                                    [list(_fig[i].get("text") or []) for i in (4, 5, 7, 8)])),
                           ("usd", (_shipped["usd"]["y"], _shipped["usd"]["cd"], _shipped["usd"]["tx"]))):
        X = _expect(c)
        if len(Y) != 9:
            raise SystemExit(f"ENTRIES GUARD (page, {c}): {len(Y)} trace data sets, expected 9")
        if [round(float(v)) for v in Y[6]] != X["cap"] or any(abs(float(a) - b) > 0.5 for a, b in zip(Y[6], X["cap"])):
            raise SystemExit(f"ENTRIES GUARD (page, {c}): the published capital line is not the sidecar's cost basis "
                             f"x SCALE on every day")
        for j, k in ((7, "buy"), (8, "sell")):
            if [round(float(v)) for v in Y[j]] != X["mcap"][k]:
                raise SystemExit(f"ENTRIES GUARD (page, {c}): a published {k} marker is not on the scaled cost basis")
        if abs(float(Y[3][-1]) - X["end"]["book"]) > 2e-4 or abs(float(Y[1][-1]) - X["end"]["spy"]) > 2e-4:
            raise SystemExit(f"ENTRIES GUARD (page, {c}): the published lines end at {Y[3][-1]} / {Y[1][-1]}, the TWRR "
                             f"/ S&P tiles say {X['end']['book']} / {X['end']['spy']}")
        if [round(float(v), 4) for v in CD[0]] != X["below"]["spy"] or \
                [round(float(v), 4) for v in CD[1]] != X["below"]["book"]:
            raise SystemExit(f"ENTRIES GUARD (page, {c}): the published below-peak hover is not the recomputed distance")
        def _hover_ok(t, b, full):
            head = b if full else b.split("<br>")[0]
            return t.startswith(head + "<br>S&P 500 ") and (" below its peak" in t or "at its peak" in t)

        for j, k in ((0, "buy"), (1, "sell"), (2, "buy"), (3, "sell")):
            if len(TX[j]) != len(X["body"][k]) or not all(_hover_ok(t, b, j < 2) for t, b in zip(TX[j], X["body"][k])):
                raise SystemExit(f"ENTRIES GUARD (page, {c}): a published {k} hover is not chart 1's body + the peaks")
    return sum(len(x) for x in _shipped["usd"]["y"])


print(f"  entries guard on the final page OK | #pf-entry (MXN) and the shipped USD set ({_e6_html_guard(_FINAL):,} "
      f"values) = the sidecar x SCALE, the tiles and chart 1's hovers")
open(f"{DOCS}/portfolio.html", "w", encoding="utf-8").write(_FINAL)
print(f"Portfolio tracker built -> {DOCS}/portfolio.html")
print(f"  {len(latest)} holdings | value(scaled) MXN {tot_val:,.0f} / "
      f"USD {tot_val/RATE:,.0f} | return {port_ret*100:+.1f}% | "
      f"as-of {asof} | USDMXN {RATE:.2f}")
