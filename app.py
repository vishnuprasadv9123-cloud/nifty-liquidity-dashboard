
import streamlit as st
import requests
import pandas as pd
from datetime import date
from streamlit_autorefresh import st_autorefresh

# ---------------- CONFIG ----------------
st.set_page_config(
    page_title="NIFTY Futures DOM",
    page_icon="📊",
    layout="wide"
)

API = "https://api.upstox.com"
TOKEN = st.secrets.get("UPSTOX_ACCESS_TOKEN", "")

st.markdown("""
<style>
.stApp {
    background: #0b111b;
    color: #e8edf5;
}
[data-testid="stMetric"] {
    background: #172333;
    padding: 12px;
    border-radius: 8px;
}
.dom {
    width: 100%;
    border-collapse: collapse;
    font-size: 16px;
}
.dom th {
    background: #26364b;
    padding: 10px 5px;
}
.dom td {
    padding: 9px 5px;
    border-bottom: 1px solid #26364b;
    text-align: center;
}
.bid {
    color: #4ee0a0;
    background: #12372f;
    text-align: right !important;
}
.ask {
    color: #ff8585;
    background: #48262d;
    text-align: right !important;
}
.price {
    color: white;
    font-weight: bold;
    background: #1c2b40;
}
</style>
""", unsafe_allow_html=True)

st.title("📊 NIFTY FUTURES — DOM LADDER")
st.caption("Upstox Standard | 5-Level Market Depth")

if not TOKEN:
    st.error("UPSTOX_ACCESS_TOKEN Streamlit Secrets-ൽ കണ്ടെത്താനായില്ല.")
    st.stop()

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json"
}

# ---------------- FIND FUTURES ----------------
@st.cache_data(ttl=300)
def find_nifty_future(token):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    }

    response = requests.get(
        f"{API}/v2/instruments/search",
        headers=headers,
        params={
            "query": "NIFTY",
            "exchanges": "NSE",
            "segments": "FO",
            "instrument_types": "FUT",
            "expiry": "near_month",
            "page_number": 1,
            "records": 30
        },
        timeout=15
    )
    response.raise_for_status()

    items = response.json().get("data", [])

    futures = [
        x for x in items
        if x.get("segment") == "NSE_FO"
        and x.get("instrument_type") == "FUT"
        and x.get("underlying_symbol") == "NIFTY"
    ]

    futures.sort(key=lambda x: x.get("expiry", "9999-99-99"))

    if not futures:
        raise ValueError("NIFTY Futures contract കണ്ടെത്താനായില്ല.")

    return futures[0]


# ---------------- GET QUOTE ----------------
def get_quote(instrument_key):
    response = requests.get(
        f"{API}/v2/market-quote/quotes",
        headers=HEADERS,
        params={"instrument_key": instrument_key},
        timeout=15
    )
    response.raise_for_status()

    result = response.json().get("data", {})

    if not result:
        raise ValueError("Market quote ലഭിച്ചില്ല.")

    quote = next(iter(result.values()))

    return quote


# ---------------- MAIN ----------------
if st.button("🔄 Refresh Now"):
    st.cache_data.clear()

try:
    contract = find_nifty_future(TOKEN)
    instrument_key = contract["instrument_key"]
    quote = get_quote(instrument_key)

    ltp = quote.get("last_price", 0) or 0
    volume = quote.get("volume", 0) or 0
    oi = quote.get("oi", 0) or 0

    depth = quote.get("depth", {})
    bids = depth.get("buy", [])[:5]
    asks = depth.get("sell", [])[:5]

    # Best prices first
    bids = sorted(bids, key=lambda x: x.get("price", 0), reverse=True)
    asks = sorted(asks, key=lambda x: x.get("price", 0))

    st.subheader(contract.get("trading_symbol", "NIFTY FUT"))

    c1, c2, c3 = st.columns(3)
    c1.metric("LTP", f"{ltp:,.2f}")
    c2.metric("Volume", f"{int(volume):,}")
    c3.metric("Open Interest", f"{int(oi):,}")

    st.divider()

    st.subheader("5-Level DOM Ladder")

    rows = []

    for i in range(5):
        bid = bids[i] if i < len(bids) else {}
        ask = asks[i] if i < len(asks) else {}

        bid_price = bid.get("price", "")
        bid_qty = bid.get("quantity", 0)
        ask_price = ask.get("price", "")
        ask_qty = ask.get("quantity", 0)

        rows.append({
            "Bid Quantity": f"{int(bid_qty):,}" if bid_qty else "—",
            "Bid Price": f"{float(bid_price):,.2f}" if bid_price else "—",
            "Ask Price": f"{float(ask_price):,.2f}" if ask_price else "—",
            "Ask Quantity": f"{int(ask_qty):,}" if ask_qty else "—"
        })

    table = """
    <table class="dom">
    <tr>
    <th style="color:#4ee0a0">BID QTY</th>
    <th style="color:#4ee0a0">BID PRICE</th>
    <th style="color:#ff8585">ASK PRICE</th>
    <th style="color:#ff8585">ASK QTY</th>
    </tr>
    """

    for r in rows:
        table += f"""
        <tr>
        <td class="bid">{r['Bid Quantity']}</td>
        <td class="price">{r['Bid Price']}</td>
        <td class="price">{r['Ask Price']}</td>
        <td class="ask">{r['Ask Quantity']}</td>
        </tr>
        """

    table += "</table>"
    st.markdown(table, unsafe_allow_html=True)

    st.divider()

    bid_total = sum(int(x.get("quantity", 0) or 0) for x in bids)
    ask_total = sum(int(x.get("quantity", 0) or 0) for x in asks)

    c1, c2 = st.columns(2)
    c1.metric("Total Bid Quantity (5 levels)", f"{bid_total:,}")
    c2.metric("Total Ask Quantity (5 levels)", f"{ask_total:,}")

    st.caption(f"Instrument Key: {instrument_key}")
    st.caption(f"Expiry: {contract.get('expiry', 'N/A')}")
    st.caption("Data: Upstox REST Market Quote")

except requests.HTTPError as e:
    st.error(f"Upstox API Error: {e}")
    st.info("Token, API access, അല്ലെങ്കിൽ instrument request പരിശോധിക്കണം.")

except Exception as e:
    st.error(f"Error: {e}")

# Refresh every 3 seconds
st_autorefresh(interval=3000, key="dom_refresh")
