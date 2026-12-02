#!/usr/bin/env python3
"""Personal Wealth Builder Agent (NL, core-satellite). Voert NOOIT zelf orders uit.

Gebruik:
  python wealth_agent.py plan                      # instapschema 3 maanden
  python wealth_agent.py propose --amount 250      # DCA-ordervoorstel deze maand
  python wealth_agent.py report                    # maandrapport (.md, + .pdf als reportlab aanwezig)
Invoer: transactions.csv met kolommen  date,ticker,qty,price_eur,fee_eur  (verkoop = negatieve qty)
        (export uit Trade Republic of handmatig bijhouden). Optioneel: --prices prices.csv (offline).
Vereist: pip install pandas yfinance [reportlab]
"""
import argparse, csv, datetime as dt, sys
from pathlib import Path
import numpy as np
import pandas as pd

# ───────────── Configuratie ─────────────
CFG = {
    "targets": {"etf": 0.75, "stock": 0.15, "crypto": 0.10},   # ook de maxima (risicoregels)
    "band": 0.05,              # herbalanceer-trigger: absolute afwijking in procentpunt
    "dca_mode": "target",      # "target" = inleg vult achterstand aan | "fixed" = 175/50/25
    "fixed_split": {"etf": 175, "stock": 50, "crypto": 25},
    "initial": {"amount": 3000, "months": 3},
    # ticker: (klasse, gewicht binnen klasse, yfinance-symbool, valuta)
    "assets": {
        "VWCE":  ("etf", 1.00, "VWCE.DE", "EUR"),
        "MSFT":  ("stock", 0.20, "MSFT", "USD"), "ASML": ("stock", 0.20, "ASML.AS", "EUR"),
        "NVDA":  ("stock", 0.20, "NVDA", "USD"), "AAPL": ("stock", 0.20, "AAPL", "USD"),
        "AMZN":  ("stock", 0.20, "AMZN", "USD"),
        "BTC":   ("crypto", 0.75, "BTC-EUR", "EUR"), "ETH": ("crypto", 0.25, "ETH-EUR", "EUR"),
    },
    "max_single_stock_of_total": 0.05, "max_single_crypto_of_total": 0.08,
}
CLS = {t: v[0] for t, v in CFG["assets"].items()}

# ───────────── 1. Data layer ─────────────
def load_tx(path):
    tx = pd.read_csv(path, parse_dates=["date"])
    unknown = set(tx.ticker) - set(CLS)
    if unknown:
        sys.exit(f"Onbekende ticker(s) {unknown}: niet in goedgekeurde lijst (geen altcoins/extra's zonder akkoord).")
    return tx.sort_values("date")

def load_prices(start, offline=None):
    """Dagkoersen in EUR, kolom per ticker."""
    if offline:
        return pd.read_csv(offline, index_col=0, parse_dates=True).ffill()
    import yfinance as yf
    sym = {t: v[2] for t, v in CFG["assets"].items()}
    raw = yf.download(list(sym.values()), start=start, progress=False, auto_adjust=True)["Close"]
    fx = yf.download("EURUSD=X", start=start, progress=False, auto_adjust=True)["Close"].squeeze()
    px = pd.DataFrame(index=raw.index)
    for t, (_, _, s, ccy) in CFG["assets"].items():
        px[t] = raw[s] / fx.reindex(raw.index).ffill() if ccy == "USD" else raw[s]
    return px.ffill()

# ───────────── 2. Portfolio engine ─────────────
def positions(tx):
    return tx.groupby("ticker").qty.sum()

def values(pos, last):
    return {t: float(pos.get(t, 0)) * float(last[t]) for t in CLS}

def by_class(v):
    out = {c: 0.0 for c in CFG["targets"]}
    for t, x in v.items():
        out[CLS[t]] += x
    return out

def fill(vals, weights, amount):
    """Verdeel `amount` zo dat achterstand t.o.v. doelgewicht eerst wordt aangevuld (geen verkopen)."""
    new_total = sum(vals.values()) + amount
    need = {k: max(0.0, weights[k] * new_total - vals.get(k, 0.0)) for k in weights}
    s = sum(need.values())
    out = {k: (need[k] / s * amount if s > amount else need[k]) for k in need} if s else {k: 0 for k in need}
    rest = amount - sum(out.values())
    for k in out:
        out[k] += rest * weights[k]
    return out

def dca_orders(amount, v):
    cls_v, T = by_class(v), CFG["targets"]
    if CFG["dca_mode"] == "fixed":
        tot = sum(CFG["fixed_split"].values())
        per_cls = {c: amount * CFG["fixed_split"][c] / tot for c in T}
    else:
        per_cls = fill(cls_v, T, amount)
    orders = {}
    for c, amt in per_cls.items():
        members = {t: a[1] for t, a in CFG["assets"].items() if a[0] == c}
        for t, a in fill({t: v[t] for t in members}, members, amt).items():
            if a >= 1: orders[t] = round(a, 2)    # TR: fractioneel vanaf €1
    return orders

def initial_plan():
    n, per = CFG["initial"]["months"], CFG["initial"]["amount"] / CFG["initial"]["months"]
    zero = {t: 0.0 for t in CLS}
    return {f"maand {m+1}": dca_orders(per, zero) for m in range(n)}

def rebalance(v):
    cls_v = by_class(v); tot = sum(cls_v.values()); T = CFG["targets"]
    rows, trigger = [], False
    for c in T:
        w = cls_v[c] / tot if tot else 0
        drift, over_cap = w - T[c], w > T[c] + 1e-9
        hit = abs(drift) > CFG["band"]
        trigger |= hit
        rows.append((c, w, T[c], drift, hit, over_cap and c != "etf"))
    sells = {}
    if trigger:
        for c, w, t, d, hit, _ in rows:
            if d > 0: sells[c] = round(d * tot, 2)      # alleen terugbrengen naar doel
    return rows, trigger, sells

# ───────────── 3. Risk engine ─────────────
def twr_index(tx, px):
    qty = tx.pivot_table(index="date", columns="ticker", values="qty", aggfunc="sum").reindex(px.index, fill_value=0).cumsum()
    flows = (tx.assign(f=tx.qty * tx.price_eur + tx.fee_eur).groupby("date").f.sum()).reindex(px.index, fill_value=0)
    val = (qty.reindex(columns=px.columns, fill_value=0) * px).sum(axis=1)
    r = ((val - flows) / val.shift(1) - 1).replace([np.inf, -np.inf], np.nan).fillna(0)
    return val, flows, (1 + r).cumprod()

def risk_metrics(tx, px, v):
    val, flows, idx = twr_index(tx, px)
    dd = float((idx / idx.cummax() - 1).min())
    vol = float(idx.pct_change().dropna().std() * np.sqrt(365)) if len(idx) > 30 else float("nan")
    tot = sum(v.values()); share = {t: x / tot for t, x in v.items()} if tot else {}
    hhi = sum(s * s for s in share.values())
    warn = []
    for t, s in share.items():
        if CLS[t] == "stock" and s > CFG["max_single_stock_of_total"]: warn.append(f"{t} is {s:.1%} van totaal")
        if CLS[t] == "crypto" and s > CFG["max_single_crypto_of_total"]: warn.append(f"{t} is {s:.1%} van totaal")
    return dict(max_drawdown=dd, volatiliteit=vol, hhi=hhi, grootste=max(share, key=share.get) if share else "-", warn=warn), val, flows

# ───────────── 4. Reporting ─────────────
def report(tx, px, outdir="."):
    last = px.iloc[-1]; v = values(positions(tx), last); tot = sum(v.values())
    invested = float((tx.qty * tx.price_eur + tx.fee_eur).sum())
    rm, val, flows = risk_metrics(tx, px, v)
    y0 = pd.Timestamp(dt.date.today().year, 1, 1)
    v0 = float(val[val.index < y0].iloc[-1]) if (val.index < y0).any() else 0.0
    f_ytd = float(flows[flows.index >= y0].sum())
    ytd = (tot - v0 - f_ytd) / (v0 + f_ytd) if (v0 + f_ytd) > 0 else float("nan")
    rows, trig, sells = rebalance(v)
    L = [f"# Maandrapport {dt.date.today():%B %Y}", "", "## Summary",
         f"- Portefeuillewaarde: €{tot:,.2f}", f"- Totaal ingelegd: €{invested:,.2f}",
         f"- Rendement sinds start: {(tot / invested - 1):.1%}" if invested else "- Rendement sinds start: n.v.t.",
         f"- Rendement YTD (Dietz-benadering): {ytd:.1%}", "", "## Allocation", "| Klasse | Nu | Doel | Afwijking |", "|---|---|---|---|"]
    L += [f"| {c} | {w:.1%} | {t:.0%} | {d:+.1%}{' ⚠' if hit else ''} |" for c, w, t, d, hit, _ in rows]
    L += ["", "## Risk Metrics", f"- Max drawdown (TWR): {rm['max_drawdown']:.1%}",
          f"- Volatiliteit (jaarlijks): {rm['volatiliteit']:.1%}",
          f"- Concentratie: HHI {rm['hhi']:.2f}, grootste positie {rm['grootste']}"]
    L += [f"- ⚠ {w}" for w in rm["warn"]]
    orders = dca_orders(250, v)
    L += ["", "## Recommendations",
          "- Kopen (maandinleg €250): " + ", ".join(f"{t} €{a}" for t, a in orders.items()),
          "- Herbalanceren: " + (f"JA, overgewicht terugbrengen: {sells}" if trig else "nee, houden (inleg corrigeert drift)"),
          "", "_Geen financieel advies. Agent voert geen orders uit; jij keurt elk voorstel goed._"]
    md = Path(outdir) / f"rapport_{dt.date.today():%Y-%m}.md"; md.write_text("\n".join(L), encoding="utf-8")
    try:
        from reportlab.lib.pagesizes import A4; from reportlab.pdfgen import canvas
        c = canvas.Canvas(str(md.with_suffix(".pdf")), pagesize=A4); y = 800
        for line in L:
            c.drawString(40, y, line.replace("⚠", "!").replace("€", "EUR ")[:110]); y -= 14
            if y < 40: c.showPage(); y = 800
        c.save()
    except ImportError:
        pass
    print("\n".join(L))

def write_orders(orders, tag):
    p = f"ordervoorstel_{tag}.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["ticker", "side", "amount_eur", "status"])
        for t, a in orders.items(): w.writerow([t, "BUY", a, "WACHT_OP_GOEDKEURING"])
    print(f"Voorstel opgeslagen in {p} (handmatig uitvoeren in Trade Republic).")

# ───────────── CLI ─────────────
if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["plan", "propose", "report"])
    ap.add_argument("--tx", default="transactions.csv"); ap.add_argument("--prices"); ap.add_argument("--amount", type=float, default=250)
    a = ap.parse_args()
    if a.cmd == "plan":
        for m, o in initial_plan().items(): print(m, o)
        sys.exit()
    tx = load_tx(a.tx); px = load_prices(tx.date.min(), a.prices)
    if a.cmd == "report": report(tx, px)
    else:
        o = dca_orders(a.amount, values(positions(tx), px.iloc[-1])); print(o); write_orders(o, f"{dt.date.today():%Y-%m}")
