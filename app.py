
import streamlit as st
import requests
import pandas as pd
import plotly.graph_objects as go
import upstox_client
import gzip
import json
import threading
import time
from datetime import datetime, timezone

st.set_page_config(
    page_title="NIFTY Futures Liquidity",
    page_icon="📊",
    layout="wide"
)

st.markdown("""
<style>
.stApp {background:#080d18;color:#e5e7eb}
[data-testid="stMetric"] {
    background:#111827;
    padding:12px;
    border-radius:10px;
    border:1px solid #263449;
}
h1,h2,h3 {color:#60a5fa}
</style>
""", unsafe_allow_html=True)

st.title("NIFTY FUTURES | LIQUIDITY TERMINAL")
st.caption("LIVE MARKET DEPTH • ORDER FLOW • VOLUME ANALYSIS")

# ---------- TOKEN ----------
try:
    TOKEN = st.secrets["UPSTOX_ACCESS_TOKEN"]
except Exception:
    st.error("UPSTOX_ACCESS_TOKEN Streamlit Secrets-ൽ ലഭ്യമല്ല.")
    st.stop()

# ---------- FIND NEAR-MONTH FUTURE ----------
@st.cache_data(ttl=1800)
def find_nifty_future():
    url = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
    response = requests.get(url, timeout=60)
    response.raise_for_status()

    try:
        raw = gzip.decompress(response.content)
    except gzip.BadGzipFile:
        raw = response.content

    instruments = json.loads(raw.decode("utf-8"))
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    futures = []

    for item in instruments:
        if (
            item.get("segment") == "NSE_FO"
            and item.get("instrument_type") == "FUT"
            and item.get("underlying_symbol") == "NIFTY"
        ):
            try:
                expiry = int(item.get("expiry", 0))
            except (ValueError, TypeError):
                continue

            if expiry > now_ms:
                futures.append(item)

    if not futures:
        raise ValueError("NIFTY Futures contract കണ്ടെത്താനായില്ല.")

    futures.sort(key=lambda x: int(x["expiry"]))
    return futures[0]

try:
    contract = find_nifty_future()
    INSTRUMENT_KEY = contract["instrument_key"]
    SYMBOL = contract["trading_symbol"]
except Exception as e:
    st.error(f"Instrument Error: {e}")
    st.stop()

st.info(f"Selected Contract: {SYMBOL}")

# ---------- LIVE DATA STORE ----------
@st.cache_resource
def create_live_store():
    return {
        "lock": threading.Lock(),
        "feed": {},
        "snapshots": [],
        "trades": [],
        "previous_ltp": None,
        "last_trade_id": None,
        "status": "Connecting",
        "error": ""
    }

store = create_live_store()

# ---------- WEBSOCKET ----------
@st.cache_resource
def start_streamer(instrument_key, token):
    config = upstox_client.Configuration()
    config.access_token = token
    client = upstox_client.ApiClient(config)

    streamer = upstox_client.MarketDataStreamerV3(
        client, [instrument_key], "full"
    )

    def on_open(*args):
        with store["lock"]:
            store["status"] = "Connected"

    def on_message(message):
        try:
            feeds = message.get("feeds", {})
            feed = feeds.get(instrument_key, {})
            full_feed = feed.get("fullFeed", {})
            market = full_feed.get("marketFF", {})

            if not market:
                return

            ltpc = market.get("ltpc", {})
            ltp = float(ltpc.get("ltp", 0) or 0)
            ltq = int(ltpc.get("ltq", 0) or 0)
            ltt = str(ltpc.get("ltt", ""))

            quotes = market.get("marketLevel", {}).get(
                "bidAskQuote", []
            )

            bids = []
            asks = []

            for q in quotes[:5]:
                bids.append({
                    "price": float(q.get("bidP", 0)),
                    "qty": int(q.get("bidQ", 0))
                })
                asks.append({
                    "price": float(q.get("askP", 0)),
                    "qty": int(q.get("askQ", 0))
                })

            with store["lock"]:
                store["feed"] = {
                    "ltp": ltp,
                    "ltq": ltq,
                    "ltt": ltt,
                    "bids": bids,
                    "asks": asks,
                    "volume": market.get("vtt", 0)
                }

                # Estimate trade direction from price movement.
                previous = store["previous_ltp"]
                trade_id = (ltt, ltp, ltq)

                if ltq > 0 and trade_id != store["last_trade_id"]:
                    side = "Neutral"
                    if previous is not None:
                        if ltp > previous:
                            side = "Buy estimate"
                        elif ltp < previous:
                            side = "Sell estimate"

                    store["trades"].append({
                        "time": datetime.now().strftime("%H:%M:%S"),
                        "price": ltp,
                        "qty": ltq,
                        "side": side
                    })
                    store["trades"] = store["trades"][-500:]
                    store["last_trade_id"] = trade_id

                if ltp > 0:
                    store["previous_ltp"] = ltp

                store["snapshots"].append({
                    "time": time.time(),
                    "bids": bids,
                    "asks": asks
                })
                store["snapshots"] = store["snapshots"][-300:]

        except Exception as e:
            with store["lock"]:
                store["error"] = str(e)

    def on_error(error):
        with store["lock"]:
            store["status"] = "Error"
            store["error"] = str(error)

    def on_close(*args):
        with store["lock"]:
            store["status"] = "Disconnected"

    streamer.on("open", on_open)
    streamer.on("message", on_message)
    streamer.on("error", on_error)
    streamer.on("close", on_close)

    streamer.auto_reconnect(True, 5, 10)

    thread = threading.Thread(
        target=streamer.connect,
        daemon=True
    )
    thread.start()

    return streamer

try:
    streamer = start_streamer(INSTRUMENT_KEY, TOKEN)
except Exception as e:
    st.error(f"WebSocket Error: {e}")
    st.stop()

# ---------- READ DATA ----------
with store["lock"]:
    data = dict(store["feed"])
    snapshots = list(store["snapshots"])
    trades = list(store["trades"])
    status = store["status"]
    error = store["error"]

if status == "Connected":
    st.success("WebSocket Connected")
else:
    st.warning(f"Connection: {status}")

if error:
    st.error(error)

if not data:
    st.info("Live data കാത്തിരിക്കുന്നു. Market തുറന്നിരിക്കുമ്പോൾ പരിശോധിക്കുക.")
    time.sleep(2)
    st.rerun()

ltp = data.get("ltp", 0)
ltq = data.get("ltq", 0)

# ---------- TOP METRICS ----------
c1, c2, c3, c4 = st.columns(4)
c1.metric("NIFTY FUTURES LTP", f"{ltp:,.2f}")
c2.metric("Last Traded Qty", f"{ltq:,}")
c3.metric("Total Volume", f"{int(data.get('volume') or 0):,}")
c4.metric("Depth Levels", "5 × 5")

st.divider()

# ---------- DOM ----------
st.subheader("LIVE MARKET DEPTH")

bids = data.get("bids", [])
asks = data.get("asks", [])

rows = []

for q in sorted(asks, key=lambda x: x["price"], reverse=True):
    rows.append({
        "ASK QTY": q["qty"],
        "PRICE": q["price"],
        "BID QTY": ""
    })

rows.append({
    "ASK QTY": "—",
    "PRICE": f"▶ {ltp:,.2f} LTP",
    "BID QTY": "—"
})

for q in sorted(bids, key=lambda x: x["price"], reverse=True):
    rows.append({
        "ASK QTY": "",
        "PRICE": q["price"],
        "BID QTY": q["qty"]
    })

dom = pd.DataFrame(rows)
st.dataframe(dom, use_container_width=True, hide_index=True)

# ---------- LIQUIDITY ----------
st.subheader("LIQUIDITY ANALYSIS")

ask_total = sum(x["qty"] for x in asks)
bid_total = sum(x["qty"] for x in bids)

c1, c2, c3 = st.columns(3)
c1.metric("Remaining Ask (Top 5)", f"{ask_total:,}")
c2.metric("Remaining Bid (Top 5)", f"{bid_total:,}")

total = ask_total + bid_total
pressure = bid_total / total * 100 if total else 0
c3.metric("Bid Depth Share", f"{pressure:.1f}%")

# ---------- INITIAL VS REMAINING ----------
if snapshots:
    first = snapshots[0]
    initial_ask = sum(x["qty"] for x in first["asks"])
    initial_bid = sum(x["qty"] for x in first["bids"])

    st.write("Initial vs Current Depth (since dashboard started)")
    a, b = st.columns(2)
    a.metric("Ask Depth Change", f"{ask_total - initial_ask:+,}")
    b.metric("Bid Depth Change", f"{bid_total - initial_bid:+,}")

# ---------- DEPTH HEATMAP ----------
st.subheader("CURRENT DEPTH HEATMAP")

heat_prices = []
heat_asks = []
heat_bids = []

for q in sorted(asks, key=lambda x: x["price"]):
    heat_prices.append(q["price"])
    heat_asks.append(q["qty"])
    heat_bids.append(0)

for q in sorted(bids, key=lambda x: x["price"], reverse=True):
    heat_prices.append(q["price"])
    heat_asks.append(0)
    heat_bids.append(q["qty"])

if heat_prices:
    fig = go.Figure(data=go.Heatmap(
        z=[heat_asks, heat_bids],
        x=[str(p) for p in heat_prices],
        y=["Ask", "Bid"],
        colorscale="YlOrRd",
        text=[heat_asks, heat_bids],
        texttemplate="%{text}",
        colorbar_title="Quantity"
    ))
    fig.update_layout(
        template="plotly_dark",
        height=300,
        margin=dict(l=10, r=10, t=20, b=20)
    )
    st.plotly_chart(fig, use_container_width=True)

# ---------- TRADE ACTIVITY ----------
st.subheader("EXECUTED TRADE ACTIVITY (ESTIMATE)")

if trades:
    trade_df = pd.DataFrame(trades)
    buy_qty = int(
        trade_df.loc[
            trade_df["side"] == "Buy estimate", "qty"
        ].sum()
    )
    sell_qty = int(
        trade_df.loc[
            trade_df["side"] == "Sell estimate", "qty"
        ].sum()
    )

    x, y, z = st.columns(3)
    x.metric("Buy Estimate", f"{buy_qty:,}")
    y.metric("Sell Estimate", f"{sell_qty:,}")
    z.metric("Observed Trades", len(trades))

    st.dataframe(
        trade_df.tail(20).iloc[::-1],
        use_container_width=True,
        hide_index=True
    )
else:
    st.info("Trade updates കാത്തിരിക്കുന്നു.")

# ---------- OBSERVED VOLUME PROFILE ----------
st.subheader("OBSERVED VOLUME PROFILE")

if trades:
    volume_df = pd.DataFrame(trades)
    profile = (
        volume_df.groupby("price")["qty"]
        .sum()
        .reset_index()
        .sort_values("price")
    )

    fig2 = go.Figure(go.Bar(
        x=profile["qty"],
        y=profile["price"],
        orientation="h"
    ))
    fig2.update_layout(
        template="plotly_dark",
        height=400,
        xaxis_title="Observed Quantity",
        yaxis_title="Price"
    )
    st.plotly_chart(fig2, use_container_width=True)

st.caption(
    "Buy/Sell direction is an estimate based on price movement. "
    "It is not confirmed exchange aggressor-side data. "
    "Volume profile shows only trades observed since this dashboard started. "
    "Liquidity reductions are not confirmed cancellations."
)

st.caption(
    f"Last dashboard update: {datetime.now().strftime('%H:%M:%S')}"
)

time.sleep(2)
st.rerun()
