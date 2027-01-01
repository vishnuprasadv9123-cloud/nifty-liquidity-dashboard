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

# =========================================================
# PAGE + THEME
# =========================================================
st.set_page_config(
    page_title="NIFTY Futures Liquidity Terminal",
    page_icon="📊",
    layout="wide"
)

st.markdown("""
<style>
.stApp {
    background: #080B12;
    color: #E5E7EB;
}
.block-container {
    padding-top: 1.2rem;
    padding-bottom: 1rem;
}
h1, h2, h3 {
    color: #FACC15 !important;
}
[data-testid="stMetric"] {
    background: #111827;
    border: 1px solid #263449;
    border-radius: 9px;
    padding: 13px;
}
[data-testid="stMetricValue"] {
    color: #FACC15 !important;
}
[data-testid="stMetricLabel"] {
    color: #94A3B8 !important;
}
[data-testid="stDataFrame"] {
    border: 1px solid #263449;
    border-radius: 8px;
}
section[data-testid="stSidebar"] {
    background: #0B1220;
}
hr {
    border-color: #263449;
}
.stCaption {
    color: #94A3B8;
}
</style>
""", unsafe_allow_html=True)

st.title("NIFTY FUTURES | LIQUIDITY TERMINAL")
st.caption("LIVE MARKET DEPTH  •  ORDER FLOW  •  LIQUIDITY  •  VOLUME ANALYSIS")

# =========================================================
# ACCESS TOKEN
# =========================================================
try:
    TOKEN = st.secrets["UPSTOX_ACCESS_TOKEN"]
except Exception:
    st.error("UPSTOX_ACCESS_TOKEN Streamlit Secrets-ൽ ചേർക്കുക.")
    st.stop()

# =========================================================
# FIND NEAREST EXPIRY NIFTY FUTURE
# =========================================================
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
    SYMBOL = contract.get("trading_symbol", INSTRUMENT_KEY)
except Exception as exc:
    st.error(f"Instrument Error: {exc}")
    st.stop()

st.info(f"Selected Contract: {SYMBOL}  |  {INSTRUMENT_KEY}")

# =========================================================
# SHARED LIVE DATA STORE
# =========================================================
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

# =========================================================
# UPSTOX MARKET DATA WEBSOCKET
# =========================================================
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
            store["error"] = ""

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

            quotes = market.get("marketLevel", {}).get("bidAskQuote", [])
            bids, asks = [], []

            # Upstox full-feed market depth is commonly limited to
            # the levels supplied by the API. This does not create 30 levels.
            for quote in quotes:
                bid_price = float(quote.get("bidP", 0) or 0)
                ask_price = float(quote.get("askP", 0) or 0)
                bid_qty = int(quote.get("bidQ", 0) or 0)
                ask_qty = int(quote.get("askQ", 0) or 0)

                if bid_price > 0:
                    bids.append({"price": bid_price, "qty": bid_qty})
                if ask_price > 0:
                    asks.append({"price": ask_price, "qty": ask_qty})

            bids = bids[:5]
            asks = asks[:5]

            with store["lock"]:
                store["feed"] = {
                    "ltp": ltp,
                    "ltq": ltq,
                    "ltt": ltt,
                    "bids": bids,
                    "asks": asks,
                    "volume": market.get("vtt", 0)
                }

                # ESTIMATE ONLY: this is not exchange aggressor-side data.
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

        except Exception as exc:
            with store["lock"]:
                store["error"] = str(exc)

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

    thread = threading.Thread(target=streamer.connect, daemon=True)
    thread.start()
    return streamer

try:
    streamer = start_streamer(INSTRUMENT_KEY, TOKEN)
except Exception as exc:
    st.error(f"WebSocket Error: {exc}")
    st.stop()

# =========================================================
# READ SHARED DATA
# =========================================================
with store["lock"]:
    data = dict(store["feed"])
    snapshots = list(store["snapshots"])
    trades = list(store["trades"])
    status = store["status"]
    error = store["error"]

if status == "Connected":
    st.success("● WebSocket Connected")
else:
    st.warning(f"Connection: {status}")

if error:
    st.error(error)

if not data:
    st.info("Live data കാത്തിരിക്കുന്നു. Market open ആയിരിക്കുമ്പോൾ പരിശോധിക്കുക.")
    time.sleep(2)
    st.rerun()

ltp = float(data.get("ltp", 0) or 0)
ltq = int(data.get("ltq", 0) or 0)
bids = data.get("bids", [])
asks = data.get("asks", [])

# =========================================================
# TOP METRICS
# =========================================================
c1, c2, c3, c4 = st.columns(4)
c1.metric("NIFTY FUTURES LTP", f"{ltp:,.2f}")
c2.metric("LAST TRADED QTY", f"{ltq:,}")
c3.metric("TOTAL VOLUME", f"{int(data.get('volume') or 0):,}")
c4.metric("DEPTH LEVELS", f"{len(bids)} BID × {len(asks)} ASK")

st.divider()

# =========================================================
# DOM — RED ASK / YELLOW LTP / BLUE BID
# =========================================================
st.subheader("LIVE MARKET DEPTH | DOM")

dom_rows = []

for quote in sorted(asks, key=lambda x: x["price"], reverse=True):
    dom_rows.append({
        "ASK QTY": quote["qty"],
        "PRICE": f'{quote["price"]:,.2f}',
        "BID QTY": ""
    })

dom_rows.append({
    "ASK QTY": "—",
    "PRICE": f"▶ {ltp:,.2f} LTP",
    "BID QTY": "—"
})

for quote in sorted(bids, key=lambda x: x["price"], reverse=True):
    dom_rows.append({
        "ASK QTY": "",
        "PRICE": f'{quote["price"]:,.2f}',
        "BID QTY": quote["qty"]
    })

dom = pd.DataFrame(dom_rows)

def style_dom_row(row):
    price_text = str(row["PRICE"])
    if "LTP" in price_text:
        return [
            "background-color: #FACC15; color: #080B12; font-weight: 800;"
        ] * len(row)

    if row["BID QTY"] != "":
        return [
            "background-color: #102B50; color: #60A5FA; font-weight: 700;"
        ] * len(row)

    return [
        "background-color: #451820; color: #F87171; font-weight: 700;"
    ] * len(row)

st.dataframe(
    dom.style
    .apply(style_dom_row, axis=1)
    .set_properties(**{
        "font-size": "11px",
        "padding": "2px 4px",
        "white-space": "nowrap",
        "text-align": "center"
    }),
    use_container_width=True,
    hide_index=True,
    height=380,
    column_config={
        "ASK QTY": st.column_config.TextColumn("ASK QTY", width="small"),
        "PRICE": st.column_config.TextColumn("PRICE", width="medium"),
        "BID QTY": st.column_config.TextColumn("BID QTY", width="small")
    }
)

st.caption("RED = resting ASK liquidity  |  YELLOW = LTP  |  BLUE = resting BID liquidity")

# =========================================================
# TRADE ACTIVITY — ESTIMATED DIRECTION
# =========================================================
st.subheader("EXECUTED TRADE ACTIVITY | DIRECTION ESTIMATE")

if trades:
    trade_df = pd.DataFrame(trades)
    buy_qty = int(trade_df.loc[trade_df["side"] == "Buy estimate", "qty"].sum())
    sell_qty = int(trade_df.loc[trade_df["side"] == "Sell estimate", "qty"].sum())
    neutral_qty = int(trade_df.loc[trade_df["side"] == "Neutral", "qty"].sum())

    x, y, z, w = st.columns(4)
    x.metric("BUY ESTIMATE", f"{buy_qty:,}")
    y.metric("SELL ESTIMATE", f"{sell_qty:,}")
    z.metric("NEUTRAL", f"{neutral_qty:,}")
    w.metric("OBSERVED UPDATES", len(trade_df))

    st.dataframe(
        trade_df.tail(25).iloc[::-1],
        use_container_width=True,
        hide_index=True
    )

    side_fig = go.Figure()
    side_fig.add_trace(go.Bar(
        x=["Buy estimate", "Sell estimate", "Neutral"],
        y=[buy_qty, sell_qty, neutral_qty],
        marker_color=["#3B82F6", "#EF4444", "#FACC15"]
    ))
    side_fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#080B12",
        plot_bgcolor="#080B12",
        height=260,
        margin=dict(l=10, r=10, t=20, b=20),
        yaxis_title="Observed quantity"
    )
    st.plotly_chart(side_fig, use_container_width=True)
else:
    st.info("Trade updates കാത്തിരിക്കുന്നു.")

# =========================================================
# LIQUIDITY SUMMARY
# =========================================================
st.subheader("LIQUIDITY ANALYSIS")

ask_total = sum(x["qty"] for x in asks)
bid_total = sum(x["qty"] for x in bids)
total_depth = ask_total + bid_total
bid_share = (bid_total / total_depth * 100) if total_depth else 0
ask_share = (ask_total / total_depth * 100) if total_depth else 0

a, b, c, d = st.columns(4)
a.metric("REMAINING ASK (VISIBLE)", f"{ask_total:,}")
b.metric("REMAINING BID (VISIBLE)", f"{bid_total:,}")
c.metric("BID DEPTH SHARE", f"{bid_share:.1f}%")
d.metric("ASK DEPTH SHARE", f"{ask_share:.1f}%")

if snapshots:
    first = snapshots[0]
    initial_ask = sum(x["qty"] for x in first["asks"])
    initial_bid = sum(x["qty"] for x in first["bids"])

    x, y = st.columns(2)
    x.metric("ASK DEPTH CHANGE SINCE START", f"{ask_total - initial_ask:+,}")
    y.metric("BID DEPTH CHANGE SINCE START", f"{bid_total - initial_bid:+,}")

st.caption(
    "Visible depth is the quantity currently displayed in the received order-book levels. "
    "Depth change alone cannot identify cancellation, execution or replenishment."
)

# =========================================================
# RED / BLUE LIQUIDITY HEATMAP
# =========================================================
st.subheader("LIQUIDITY HEATMAP")

ask_sorted = sorted(asks, key=lambda x: x["price"])
bid_sorted = sorted(bids, key=lambda x: x["price"], reverse=True)

heat_prices = [f'{q["price"]:,.2f}' for q in ask_sorted]
heat_prices += [f'{q["price"]:,.2f}' for q in bid_sorted]
ask_values = [q["qty"] for q in ask_sorted] + [0] * len(bid_sorted)
bid_values = [0] * len(ask_sorted) + [q["qty"] for q in bid_sorted]

if heat_prices:
    fig_heat = go.Figure()

    fig_heat.add_trace(go.Bar(
        x=heat_prices,
        y=ask_values,
        name="ASK liquidity",
        marker_color="#EF4444"
    ))
    fig_heat.add_trace(go.Bar(
        x=heat_prices,
        y=bid_values,
        name="BID liquidity",
        marker_color="#3B82F6"
    ))

    fig_heat.update_layout(
        template="plotly_dark",
        paper_bgcolor="#080B12",
        plot_bgcolor="#080B12",
        barmode="overlay",
        height=330,
        margin=dict(l=10, r=10, t=30, b=25),
        xaxis_title="Price",
        yaxis_title="Visible quantity",
        legend=dict(orientation="h", y=1.12)
    )
    st.plotly_chart(fig_heat, use_container_width=True)

# =========================================================
# OBSERVED VOLUME PROFILE
# =========================================================
st.subheader("OBSERVED VOLUME PROFILE")

if trades:
    volume_df = pd.DataFrame(trades)
    profile = (
        volume_df.groupby("price", as_index=False)["qty"]
        .sum()
        .sort_values("price")
    )

    profile_fig = go.Figure(go.Bar(
        x=profile["qty"],
        y=profile["price"],
        orientation="h",
        marker_color="#FACC15",
        name="Observed volume"
    ))
    profile_fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#080B12",
        plot_bgcolor="#080B12",
        height=400,
        margin=dict(l=10, r=10, t=20, b=20),
        xaxis_title="Observed quantity",
        yaxis_title="Price"
    )
    st.plotly_chart(profile_fig, use_container_width=True)
else:
    st.info("Volume profile രൂപപ്പെടുത്താൻ trade updates കാത്തിരിക്കുന്നു.")

# =========================================================
# IMPORTANT LIMITATIONS + LAST UPDATE
# =========================================================
st.warning(
    "DATA LIMITATION: Buy/Sell direction is only an estimate from LTP movement, "
    "not confirmed exchange aggressor-side data. The volume profile contains only "
    "trade updates observed after this dashboard started. A reduction in displayed "
    "depth is not proof of cancellation. This version displays only the depth levels "
    "provided by the Upstox feed; it does not manufacture 30-level DOM data."
)

st.caption(f"Last dashboard update: {datetime.now().strftime('%H:%M:%S')}")

time.sleep(2)
st.rerun()