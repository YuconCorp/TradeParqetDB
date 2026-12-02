"""Dashboard: streamlit run dashboard.py   (naast wealth_agent.py en transactions.csv)
pip install streamlit pandas yfinance"""
import io, csv
import pandas as pd
import streamlit as st
import wealth_agent as wa

st.set_page_config(page_title="Wealth Agent", layout="wide")
st.title("Wealth Builder Dashboard")

source = st.sidebar.radio("Databron", ["CSV", "Parqet"])
tx_path = st.sidebar.text_input("Transacties-CSV", "transactions.csv") if source == "CSV" else None
offline = st.sidebar.text_input("Offline prijzen-CSV (optioneel)", "") or None


@st.cache_resource
def pending():
    """PKCE-verifiers per login-poging, alleen in servergeheugen."""
    return {}


def parqet_tx():
    import parqet_client as pq
    cid = st.secrets.get("PARQET_CLIENT_ID", "")
    ruri = st.secrets.get("PARQET_REDIRECT_URI", "http://localhost:8501")
    if not cid:
        st.info("Zet PARQET_CLIENT_ID (en PARQET_REDIRECT_URI) in .streamlit/secrets.toml. Zie README.")
        st.stop()
    q = st.query_params
    if "code" in q and "state" in q and "parqet" not in st.session_state:
        verifier = pending().pop(q["state"], None)
        st.query_params.clear()
        if verifier is None:
            st.error("Login verlopen of ongeldig. Probeer opnieuw.")
            st.stop()
        st.session_state["parqet"] = pq.exchange(q["code"], verifier, cid, ruri)
    if "parqet" not in st.session_state:
        url, state, verifier = pq.new_login(cid, ruri)
        pending()[state] = verifier
        st.link_button("Verbind met Parqet (alleen lezen)", url)
        st.stop()
    api = pq.Parqet(st.session_state["parqet"], cid, lambda t: st.session_state.update(parqet=t))
    ps = api.portfolios()
    pick = st.sidebar.selectbox("Portefeuille", ps, format_func=lambda p: p["name"])
    tx, skipped = pq.activities_to_tx(api.activities(pick["id"]))
    if skipped:
        st.sidebar.warning(f"Overgeslagen (niet in goedgekeurde lijst): {', '.join(skipped)}")
    st.sidebar.button("Ontkoppel", on_click=lambda: st.session_state.pop("parqet", None))
    return tx
amount = st.sidebar.number_input("Maandinleg (€)", value=250.0, step=25.0)
wa.CFG["dca_mode"] = st.sidebar.selectbox("DCA-modus", ["target", "fixed"],
    help="target: inleg vult achterstand aan | fixed: 175/50/25")
st.sidebar.caption("Geen financieel advies. De agent voert nooit orders uit.")

@st.cache_data(ttl=3600)
def load_px(start, off):
    return wa.load_prices(start, off)

try:
    tx = wa.load_tx(tx_path) if source == "CSV" else parqet_tx()
    if tx.empty:
        st.warning("Geen koop/verkoop-transacties gevonden.")
        st.stop()
    px = load_px(tx.date.min(), offline)
except Exception as e:
    st.error(f"Kon data niet laden: {e}")
    st.stop()

v = wa.values(wa.positions(tx), px.iloc[-1])
tot = sum(v.values())
invested = float((tx.qty * tx.price_eur + tx.fee_eur).sum())
rm, val, flows = wa.risk_metrics(tx, px, v)
_, _, idx = wa.twr_index(tx, px)
rows, trigger, sells = wa.rebalance(v)

c = st.columns(4)
c[0].metric("Waarde", f"€{tot:,.0f}")
c[1].metric("Ingelegd", f"€{invested:,.0f}")
c[2].metric("Rendement sinds start", f"{(tot / invested - 1):.1%}" if invested else "n.v.t.")
c[3].metric("Max drawdown", f"{rm['max_drawdown']:.1%}")

left, right = st.columns(2)
with left:
    st.subheader("Allocatie vs doel")
    alloc = pd.DataFrame({r[0]: {"Nu": r[1], "Doel": r[2]} for r in rows}).T
    st.bar_chart(alloc)
    st.caption(f"Volatiliteit (jaar): {rm['volatiliteit']:.1%} · HHI {rm['hhi']:.2f} · grootste positie {rm['grootste']}")
with right:
    st.subheader("Waarde en drawdown")
    st.line_chart(val.rename("Waarde (€)"))
    st.area_chart((idx / idx.cummax() - 1).rename("Drawdown"))

for w in rm["warn"]:
    st.warning(w)
if trigger:
    st.error(f"Herbalanceren: afwijking > {wa.CFG['band']:.0%}. Overgewicht terugbrengen: {sells}")
else:
    st.success("Geen herbalancering nodig; de maandinleg corrigeert eventuele drift.")

st.subheader("Posities")
st.dataframe(pd.DataFrame([{"Ticker": t, "Klasse": wa.CLS[t], "Waarde €": round(x, 2),
    "% totaal": f"{x / tot:.1%}" if tot else "-"} for t, x in v.items()]), hide_index=True)

st.subheader("Ordervoorstel deze maand")
orders = wa.dca_orders(amount, v)
st.table(pd.DataFrame({"Ticker": list(orders), "Bedrag €": list(orders.values())}))
buf = io.StringIO()
w = csv.writer(buf); w.writerow(["ticker", "side", "amount_eur", "status"])
for t, a in orders.items():
    w.writerow([t, "BUY", a, "WACHT_OP_GOEDKEURING"])
st.download_button("Download ordervoorstel (CSV)", buf.getvalue(), "ordervoorstel.csv", "text/csv")
st.caption("Voer orders zelf uit in Trade Republic na eigen controle.")
