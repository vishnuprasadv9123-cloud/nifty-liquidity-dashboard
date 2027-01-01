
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

# =====================================================
# 1. PAGE CONFIG
# =====================================================

st.set_page_config(
    page_title="NIFTY Futures Liquidity Dashboard",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed"
)

st.markdown("""
<style>
.stApp {
    background: #080B12;
    color: #E5E7EB;
}
.block-container {
    max-width: 100%;
    padding: 0.35rem 0.35rem 1rem 0.35rem;
}
h1, h2, h3 {
    color: #FACC15 !important;
}
h1 {font-size: 18px !important;}
h2, h3 {font-size: 14px !important;}

[data-testid="stMetric"] {
    background: #111827;
    border: 1px solid #263449;
    border-radius: 7px;
    padding: 6px 4px;
}
[data-testid="stMetricValue"] {
    color: #FACC15 !important;
    font-size: 15px !important;
}
[data-testid="stMetricLabel"] {
    color: #94A3B8 !important;
    font-size: 10px !important;
}
[data-testid="stHorizontalBlock"] {
    gap: 4px;
}
[data-testid="stDataFrame"] {
    border: 1px solid #263449;
    border-radius: 6px;
}
.stTabs [data-baseweb="tab"] {
    background: #111827;
    border-radius: 5px;
    padding: 6px 8px;
}
.stTabs [aria-selected="true"] {
    color: #FACC15 !important;
}
@media (max-width: 768px) {
    .block-container {
        padding: 0.2rem 0.2rem 0.8rem 0.2rem;
    }
    h1 {font-size: 15px !important;}
    h2, h3 {font-size: 12px !important;}
    [data-testid="stMetric"] {padding: 4px 2px;}
    [data-testid="stMetricValue"] {font-size: 12px !important;}
    [data-testid="stMetricLabel"] {font-size: 9px !important;}
}
</style>
""", unsafe_allow_html=True)

st.title("NIFTY FUTURES | LIQUIDITY TERMINAL")
st.caption("LIVE DOM • TRADE TAPE • LIQUIDITY • VOLUME PROFILE")

# =====================================================
# 2. UPSTOX TOKEN
# =====================================================

try:
    TOKEN = st.secrets["UPSTOX_ACCESS_TOKEN"]
except Exception:
    st.error("UPSTOX_ACCESS_TOKEN is missing in Streamlit Secrets.")
    st.stop()

# =====================================================
# 3. FIND NEAREST NIFTY FUTURES
# =====================================================

@st.cache_data(ttl=1800)
def find_nifty_future():

    url = (
        "https://assets.upstox.com/market-quote/"
        "instruments/exchange/NSE.json.gz"
    )

    response = requests.get(url, timeout=60)
    response.raise_for_status()

    try:
        raw = gzip.decompress(response.content)
    except gzip.BadGzipFile:
        raw = response.content

    instruments = json.loads(raw.decode("utf-8"))

    now_ms = int(
        datetime.now(timezone.utc).timestamp() * 1000
    )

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
        raise ValueError("No active NIFTY Futures contract found.")

    futures.sort(key=lambda x: int(x["expiry"]))

    return futures[0]


try:
    contract = find_nifty_future()
    INSTRUMENT_KEY = contract["instrument_key"]
    SYMBOL = contract.get("trading_symbol", INSTRUMENT_KEY)

except Exception as exc:
    st.error(f"Instrument error: {exc}")
    st.stop()

st.info(f"CONTRACT: {SYMBOL}")

# =====================================================
# 4. SHARED LIVE DATA STORE
# =====================================================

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

# =====================================================
# 5. UPSTOX WEBSOCKET
# =====================================================

@st.cache_resource
def start_streamer(instrument_key, token):

    config = upstox_client.Configuration()
    config.access_token = token

    client = upstox_client.ApiClient(config)

    streamer = upstox_client.MarketDataStreamerV3(
        client,
        [instrument_key],
        "full"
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

            # LTP

            ltpc = market.get("ltpc", {})

            ltp = float(ltpc.get("ltp", 0) or 0)
            ltq = int(ltpc.get("ltq", 0) or 0)
            ltt = str(ltpc.get("ltt", ""))

            # DEPTH

            quotes = (
                market.get("marketLevel", {})
                .get("bidAskQuote", [])
            )

            bids = []
            asks = []

            for quote in quotes:

                bid_price = float(
                    quote.get("bidP", 0) or 0
                )

                ask_price = float(
                    quote.get("askP", 0) or 0
                )

                bid_qty = int(
                    quote.get("bidQ", 0) or 0
                )

                ask_qty = int(
                    quote.get("askQ", 0) or 0
                )

                if bid_price > 0:
                    bids.append({
                        "price": bid_price,
                        "qty": bid_qty
                    })

                if ask_price > 0:
                    asks.append({
                        "price": ask_price,
                        "qty": ask_qty
                    })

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

                # ESTIMATED TRADE DIRECTION

                previous = store["previous_ltp"]
                trade_id = (ltt, ltp, ltq)

                if (
                    ltq > 0
                    and trade_id != store["last_trade_id"]
                ):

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

                # DEPTH SNAPSHOT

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

    thread = threading.Thread(
        target=streamer.connect,
        daemon=True
    )

    thread.start()

    return streamer


try:
    streamer = start_streamer(INSTRUMENT_KEY, TOKEN)
except Exception as exc:
    st.error(f"WebSocket error: {exc}")
    st.stop()

# =====================================================
# 6. READ LIVE DATA
# =====================================================

with store["lock"]:

    data = dict(store["feed"])
    snapshots = list(store["snapshots"])
    trades = list(store["trades"])
    status = store["status"]
    error = store["error"]

if status == "Connected":
    st.success("● WEBSOCKET CONNECTED")
else:
    st.warning(f"CONNECTION: {status}")

if error:
    st.error(error)

if not data:

    st.info("Waiting for live market data...")
    time.sleep(2)
    st.rerun()

ltp = float(data.get("ltp", 0) or 0)
ltq = int(data.get("ltq", 0) or 0)

bids = data.get("bids", [])
asks = data.get("asks", [])

volume = int(data.get("volume") or 0)

# =====================================================
# 7. MARKET OVERVIEW
# =====================================================

st.subheader("MARKET OVERVIEW")

c1, c2 = st.columns(2)

c1.metric("NIFTY FUTURES LTP", f"{ltp:,.2f}")
c2.metric("LAST TRADED QTY", f"{ltq:,}")

c3, c4 = st.columns(2)

c3.metric("TOTAL VOLUME", f"{volume:,}")
c4.metric("DEPTH LEVELS", f"{len(bids)} BID × {len(asks)} ASK")

st.divider()

# =====================================================
# 8. DOM
# =====================================================

st.subheader("LIVE DOM | MARKET DEPTH")

dom_rows = []

for quote in sorted(
    asks,
    key=lambda x: x["price"],
    reverse=True
):

    dom_rows.append({
        "ASK": quote["qty"],
        "PRICE": f'{quote["price"]:,.2f}',
        "BID": ""
    })

dom_rows.append({
    "ASK": "—",
    "PRICE": f"▶ {ltp:,.2f} LTP",
    "BID": "—"
})

for quote in sorted(
    bids,
    key=lambda x: x["price"],
    reverse=True
):

    dom_rows.append({
        "ASK": "",
        "PRICE": f'{quote["price"]:,.2f}',
        "BID": quote["qty"]
    })

dom = pd.DataFrame(dom_rows)


def style_dom_row(row):

    price_text = str(row["PRICE"])

    if "LTP" in price_text:

        style = (
            "background-color: #FACC15;"
            "color: #080B12;"
            "font-weight: 900;"
        )

    elif str(row["BID"]) not in ("", "—"):

        style = (
            "background-color: #102B50;"
            "color: #60A5FA;"
            "font-weight: 700;"
        )

    else:

        style = (
            "background-color: #451820;"
            "color: #F87171;"
            "font-weight: 700;"
        )

    return [style] * len(row)


st.dataframe(
    dom.style
    .apply(style_dom_row, axis=1)
    .set_properties(**{
        "font-size": "10px",
        "padding": "0px 2px",
        "white-space": "nowrap",
        "text-align": "center"
    }),
    use_container_width=True,
    hide_index=True,
    height=280,
    column_config={
        "ASK": st.column_config.TextColumn("ASK", width="small"),
        "PRICE": st.column_config.TextColumn("PRICE", width="small"),
        "BID": st.column_config.TextColumn("BID", width="small")
    }
)

st.caption("RED = ASK | YELLOW = LTP | BLUE = BID")

# =====================================================
# 9. TRADE TAPE - DIRECTLY BELOW DOM
# =====================================================

st.subheader("LIVE TRADE TAPE")

if trades:

    tape_df = pd.DataFrame(trades[::-1])

    tape_df = tape_df[
        ["time", "price", "qty", "side"]
    ].head(25)

    tape_df.columns = [
        "TIME",
        "PRICE",
        "QTY",
        "SIDE ESTIMATE"
    ]

    def style_tape(row):

        side = str(row["SIDE ESTIMATE"])

        if side == "Buy estimate":
            color = "#22C55E"

        elif side == "Sell estimate":
            color = "#F87171"

        else:
            color = "#FACC15"

        return [
            f"color: {color}; font-weight: 700;"
            for _ in row
        ]

    st.dataframe(
        tape_df.style.apply(style_tape, axis=1),
        use_container_width=True,
        hide_index=True,
        height=300
    )

else:
    st.info("Waiting for trade updates...")

st.caption(
    "Buy/Sell are estimates based on LTP movement, not confirmed aggressor-side data."
)

st.divider()

# =====================================================
# 10. LIQUIDITY SUMMARY
# =====================================================

st.subheader("LIQUIDITY SUMMARY")

total_bid = sum(x["qty"] for x in bids)
total_ask = sum(x["qty"] for x in asks)

total_depth = total_bid + total_ask

if total_depth > 0:

    bid_pressure = total_bid / total_depth * 100
    ask_pressure = total_ask / total_depth * 100

else:

    bid_pressure = 0
    ask_pressure = 0

c1, c2 = st.columns(2)

c1.metric("VISIBLE BID LIQUIDITY", f"{total_bid:,}")
c2.metric("VISIBLE ASK LIQUIDITY", f"{total_ask:,}")

c3, c4 = st.columns(2)

c3.metric("BID DEPTH", f"{bid_pressure:.1f}%")
c4.metric("ASK DEPTH", f"{ask_pressure:.1f}%")

st.progress(
    min(max(bid_pressure / 100, 0), 1),
    text=f"Visible Bid Depth: {bid_pressure:.1f}%"
)

# =====================================================
# 11. EXECUTED VOLUME ESTIMATES
# =====================================================

buy_estimate = sum(
    x["qty"] for x in trades
    if x["side"] == "Buy estimate"
)

sell_estimate = sum(
    x["qty"] for x in trades
    if x["side"] == "Sell estimate"
)

neutral_volume = sum(
    x["qty"] for x in trades
    if x["side"] == "Neutral"
)

st.subheader("OBSERVED TRADE ACTIVITY")

c1, c2 = st.columns(2)

c1.metric("BUY ESTIMATE QTY", f"{buy_estimate:,}")
c2.metric("SELL ESTIMATE QTY", f"{sell_estimate:,}")

c3, c4 = st.columns(2)

c3.metric("NEUTRAL QTY", f"{neutral_volume:,}")
c4.metric("CAPTURED UPDATES", f"{len(trades):,}")

st.caption(
    "These quantities are calculated from captured trade updates. "
    "They are not guaranteed exchange-wide buy/sell totals."
)

# =====================================================
# 12. LIQUIDITY CHANGE TRACKER
# =====================================================

st.subheader("LIQUIDITY CHANGE TRACKER")

if len(snapshots) >= 2:

    first = snapshots[0]
    latest = snapshots[-1]

    initial_ask = sum(
        x["qty"] for x in first["asks"]
    )

    remaining_ask = sum(
        x["qty"] for x in latest["asks"]
    )

    initial_bid = sum(
        x["qty"] for x in first["bids"]
    )

    remaining_bid = sum(
        x["qty"] for x in latest["bids"]
    )

    ask_change = remaining_ask - initial_ask
    bid_change = remaining_bid - initial_bid

    c1, c2 = st.columns(2)

    c1.metric(
        "ASK DEPTH CHANGE",
        f"{ask_change:+,}"
    )

    c2.metric(
        "BID DEPTH CHANGE",
        f"{bid_change:+,}"
    )

    st.caption(
        "Change is measured against the oldest retained snapshot, "
        "not confirmed cancellation or replenishment."
    )

else:

    st.info("Collecting depth snapshots...")

# =====================================================
# 13. LIQUIDITY HEATMAP
# =====================================================

st.divider()
st.subheader("LIQUIDITY HEATMAP")

if snapshots:

    heat_rows = []

    for snap in snapshots[-50:]:

        row = {}

        for item in snap["asks"]:
            row[f'ASK {item["price"]:.2f}'] = item["qty"]

        for item in snap["bids"]:
            row[f'BID {item["price"]:.2f}'] = item["qty"]

        heat_rows.append(row)

    heat_df = pd.DataFrame(heat_rows).fillna(0)

    if not heat_df.empty:

        fig_heat = go.Figure(
            data=go.Heatmap(
                z=heat_df.values,
                x=heat_df.columns,
                y=list(range(len(heat_df))),
                colorscale="Viridis",
                colorbar=dict(title="Quantity")
            )
        )

        fig_heat.update_layout(
            template="plotly_dark",
            height=350,
            margin=dict(l=5, r=5, t=25, b=5),
            title="Recent Visible Depth Changes"
        )

        st.plotly_chart(
            fig_heat,
            use_container_width=True
        )

else:

    st.info("Heatmap data is not available yet.")

# =====================================================
# 14. VOLUME PROFILE
# =====================================================

st.divider()
st.subheader("OBSERVED VOLUME PROFILE")

if trades:

    profile_df = pd.DataFrame(trades)

    profile = (
        profile_df
        .groupby("price")["qty"]
        .sum()
        .reset_index()
        .sort_values("price")
    )

    fig_profile = go.Figure()

    fig_profile.add_trace(
        go.Bar(
            x=profile["qty"],
            y=profile["price"],
            orientation="h",
            marker=dict(color="#FACC15"),
            name="Captured quantity"
        )
    )

    fig_profile.update_layout(
        template="plotly_dark",
        height=420,
        title="Volume by Observed Trade Price",
        xaxis_title="Captured Quantity",
        yaxis_title="Price",
        margin=dict(l=5, r=5, t=40, b=5)
    )

    st.plotly_chart(
        fig_profile,
        use_container_width=True
    )

else:

    st.info("Waiting for trade data to build profile.")

# =====================================================
# 15. IMPORTANT LIMITATIONS
# =====================================================

st.divider()
st.subheader("DATA LIMITATIONS")

st.warning("""
1. DOM displays only the depth levels received from Upstox.
2. This code does not create artificial 30-level market depth.
3. Buy/Sell tape direction is estimated using LTP movement.
4. Equal-price trades are classified as Neutral.
5. Exact exchange-wide aggressor-side volume is not confirmed.
6. A decrease in displayed liquidity does not prove cancellation.
7. Replenishment cannot be confirmed from simple depth snapshots.
8. Volume profile uses captured trade updates, not a complete historical exchange feed.
""")

# =====================================================
# 16. AUTO REFRESH
# =====================================================

st.caption(
    f"Last dashboard refresh: {datetime.now().strftime('%H:%M:%S')}"
)

time.sleep(2)
st.rerun()
