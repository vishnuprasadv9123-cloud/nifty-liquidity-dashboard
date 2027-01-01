
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import requests
import gzip
import json
import time
import upstox_client

from datetime import datetime
from streamlit_autorefresh import st_autorefresh

# =========================================================
# NIFTY FUTURES LIQUIDITY DASHBOARD
# UPSTOX API
# =========================================================

st.set_page_config(
    page_title="NIFTY Futures Liquidity",
    layout="wide",
    initial_sidebar_state="collapsed"
)

st.markdown("""
<style>
.stApp {
    background:#080d16;
    color:#ffffff;
}
[data-testid="stHeader"] {
    background:#080d16;
}
.block-container {
    padding-top:0.8rem;
    padding-bottom:0.5rem;
}
[data-testid="stMetric"] {
    background:#111a29;
    border:1px solid #26364d;
    padding:8px;
    border-radius:7px;
}
h1,h2,h3 {
    color:#ffffff;
}
div[data-testid="stDataFrame"] {
    border:1px solid #26364d;
}
</style>
""", unsafe_allow_html=True)

# =========================================================
# SETTINGS
# =========================================================

MASTER_URL = (
    "https://assets.upstox.com/market-quote/"
    "instruments/exchange/NSE.json.gz"
)

REFRESH_MS = 1000
MAX_TICKS = 10000
PROFILE_BUCKET = 5

# =========================================================
# MARKET STATE
# =========================================================

class MarketData:

    def __init__(self):

        self.ltp = 0
        self.ltq = 0

        self.bids = []
        self.asks = []

        self.ticks = []

        self.executed_buy = 0
        self.executed_sell = 0

        self.connected = False
        self.status = "Disconnected"
        self.error = None

        self.streamer = None
        self.instrument_key = None

        self.depth_history = {
            "bids": {},
            "asks": {}
        }

        self.lock = __import__("threading").RLock()


@st.cache_resource
def get_market():
    return MarketData()


market = get_market()

# =========================================================
# INSTRUMENT MASTER
# =========================================================

@st.cache_data(ttl=3600)
def get_nifty_future():

    response = requests.get(
        MASTER_URL,
        timeout=30
    )

    response.raise_for_status()

    data = gzip.decompress(response.content)

    df = pd.DataFrame(
        json.loads(data.decode("utf-8"))
    )

    futures = df[
        (df["segment"] == "NSE_FO") &
        (df["instrument_type"] == "FUT") &
        (df["underlying_symbol"] == "NIFTY")
    ].copy()

    futures["expiry_date"] = pd.to_datetime(
        futures["expiry"],
        errors="coerce"
    )

    today = pd.Timestamp.now().normalize()

    futures = futures[
        futures["expiry_date"] >= today
    ].sort_values("expiry_date")

    if futures.empty:
        raise ValueError("NIFTY Futures not found")

    first = futures.iloc[0]

    return (
        first["instrument_key"],
        first["trading_symbol"]
    )


# =========================================================
# UPSTOX DATA PARSING
# =========================================================

def to_dict(value):

    if isinstance(value, dict):
        return value

    if hasattr(value, "to_dict"):
        try:
            return value.to_dict()
        except Exception:
            pass

    if hasattr(value, "__dict__"):
        return vars(value)

    return {}


def extract_ltp(feed):

    full = feed.get("fullFeed", {})
    market_feed = full.get("marketFF", {})
    ltpc = market_feed.get("ltpc", {})

    return (
        float(ltpc.get("ltp", 0) or 0),
        int(ltpc.get("ltq", 0) or 0)
    )


def extract_depth(feed):

    full = feed.get("fullFeed", {})
    market_feed = full.get("marketFF", {})

    level = market_feed.get(
        "marketLevel", {}
    )

    quotes = level.get(
        "bidAskQuote", []
    )

    bids = []
    asks = []

    for quote in quotes:

        quote = to_dict(quote)

        bp = float(quote.get("bidP", 0) or 0)
        bq = int(quote.get("bidQ", 0) or 0)

        ap = float(quote.get("askP", 0) or 0)
        aq = int(quote.get("askQ", 0) or 0)

        if bp > 0:
            bids.append({
                "price": bp,
                "qty": bq
            })

        if ap > 0:
            asks.append({
                "price": ap,
                "qty": aq
            })

    bids.sort(
        key=lambda x: x["price"],
        reverse=True
    )

    asks.sort(
        key=lambda x: x["price"]
    )

    return bids, asks


# =========================================================
# REPLENISHMENT AND PULLING
# =========================================================

def update_liquidity(bids, asks, ltp, ltq, previous_ltp):

    now = time.time()

    trade_side = "Neutral"

    if previous_ltp:

        if ltp > previous_ltp:
            trade_side = "Buy"

        elif ltp < previous_ltp:
            trade_side = "Sell"

    for side, rows in [
        ("bids", bids),
        ("asks", asks)
    ]:

        old_data = market.depth_history[side]
        new_data = {}

        for row in rows:

            price = round(row["price"], 2)
            qty = row["qty"]

            previous = old_data.get(price)

            if previous is None:

                new_data[price] = {
                    "initial": qty,
                    "remaining": qty,
                    "added": 0,
                    "executed": 0,
                    "replenishment": 0,
                    "pulling": 0,
                    "qty": qty
                }

                continue

            old_qty = previous["qty"]

            added = max(0, qty - old_qty)

            executed = 0

            if abs(price - ltp) < 0.011:

                if side == "asks" and trade_side == "Buy":
                    executed = min(old_qty, ltq)

                elif side == "bids" and trade_side == "Sell":
                    executed = min(old_qty, ltq)

            decrease = max(0, old_qty - qty)

            pulling = max(
                0,
                decrease - executed
            )

            replenishment = added

            new_data[price] = {
                "initial": previous["initial"],
                "remaining": qty,
                "added": previous["added"] + added,
                "executed": previous["executed"] + executed,
                "replenishment": replenishment,
                "pulling": pulling,
                "qty": qty
            }

        market.depth_history[side] = new_data


# =========================================================
# WEBSOCKET CALLBACKS
# =========================================================

def on_open():
    market.connected = True
    market.status = "CONNECTED"
    market.error = None


def on_error(error):
    market.connected = False
    market.status = "ERROR"
    market.error = str(error)


def on_close(*args):
    market.connected = False
    market.status = "DISCONNECTED"


def on_message(message):

    payload = to_dict(message)

    if not payload and isinstance(message, str):
        try:
            payload = json.loads(message)
        except Exception:
            return

    feeds = payload.get("feeds", {})

    for key, raw in feeds.items():

        feed = to_dict(raw)

        ltp, ltq = extract_ltp(feed)

        bids, asks = extract_depth(feed)

        with market.lock:

            previous_ltp = market.ltp

            if ltp > 0:

                if previous_ltp:

                    if ltp > previous_ltp:
                        market.executed_buy += ltq

                    elif ltp < previous_ltp:
                        market.executed_sell += ltq

                market.ltp = ltp
                market.ltq = ltq

                market.ticks.append({
                    "time": time.time(),
                    "price": ltp,
                    "qty": ltq
                })

                market.ticks = market.ticks[-MAX_TICKS:]

            if bids or asks:

                market.bids = bids
                market.asks = asks

                update_liquidity(
                    bids,
                    asks,
                    ltp,
                    ltq,
                    previous_ltp
                )


# =========================================================
# CONNECT UPSTOX
# =========================================================

def connect_feed(token, instrument_key):

    if (
        market.streamer is not None
        and market.instrument_key == instrument_key
    ):
        return

    if market.streamer is not None:

        try:
            market.streamer.disconnect()
        except Exception:
            pass

    configuration = upstox_client.Configuration()
    configuration.access_token = token

    api_client = upstox_client.ApiClient(
        configuration
    )

    streamer = upstox_client.MarketDataStreamerV3(
        api_client,
        [instrument_key],
        "full"
    )

    streamer.on("open", on_open)
    streamer.on("message", on_message)
    streamer.on("error", on_error)
    streamer.on("close", on_close)

    market.streamer = streamer
    market.instrument_key = instrument_key

    streamer.connect()


# =========================================================
# DOM TABLE
# =========================================================

def create_dom():

    bids = market.bids
    asks = market.asks

    rows = []

    count = max(len(bids), len(asks))

    for i in range(count):

        bid = bids[i] if i < len(bids) else {}
        ask = asks[i] if i < len(asks) else {}

        bp = round(bid.get("price", 0), 2)
        ap = round(ask.get("price", 0), 2)

        bh = market.depth_history["bids"].get(bp, {})
        ah = market.depth_history["asks"].get(ap, {})

        rows.append({

            "Bid Qty": bid.get("qty", ""),
            "Bid Repl.": bh.get("replenishment", ""),
            "Bid Pull": bh.get("pulling", ""),

            "PRICE": ap if ap else bp,

            "Ask Qty": ask.get("qty", ""),
            "Ask Repl.": ah.get("replenishment", ""),
            "Ask Pull": ah.get("pulling", "")
        })

    return pd.DataFrame(rows)


# =========================================================
# MOUNTAIN CHART
# =========================================================

def mountain_chart():

    if not market.ticks:
        return go.Figure()

    df = pd.DataFrame(market.ticks)

    df["time"] = pd.to_datetime(
        df["time"],
        unit="s"
    )

    df = df.set_index("time")

    prices = df["price"].resample("3min").last().dropna()

    if prices.empty:
        prices = df["price"]

    fig = go.Figure()

    fig.add_trace(
        go.Scatter(
            x=prices.index,
            y=prices.values,
            mode="lines",
            line=dict(
                color="#00d68f",
                width=2
            ),
            fill="tozeroy",
            fillcolor="rgba(0,214,143,0.18)",
            name="NIFTY FUTURES"
        )
    )

    fig.update_layout(

        title="3 MINUTE MOUNTAIN CHART",

        height=300,

        template="plotly_dark",

        paper_bgcolor="#080d16",
        plot_bgcolor="#080d16",

        margin=dict(
            l=10,
            r=10,
            t=40,
            b=10
        ),

        showlegend=False
    )

    return fig


# =========================================================
# VOLUME PROFILE
# =========================================================

def volume_profile():

    if not market.ticks:
        return go.Figure()

    df = pd.DataFrame(market.ticks)

    df = df[df["qty"] > 0]

    if df.empty:
        return go.Figure()

    df["price_level"] = (
        df["price"] / PROFILE_BUCKET
    ).round() * PROFILE_BUCKET

    profile = (
        df.groupby("price_level")["qty"]
        .sum()
        .sort_index()
    )

    fig = go.Figure()

    fig.add_trace(
        go.Bar(
            x=profile.values,
            y=profile.index,
            orientation="h",
            marker_color="#f5b942"
        )
    )

    fig.update_layout(

        title="OBSERVED VOLUME PROFILE",

        height=300,

        template="plotly_dark",

        paper_bgcolor="#080d16",
        plot_bgcolor="#080d16",

        margin=dict(
            l=10,
            r=10,
            t=40,
            b=10
        )
    )

    return fig


# =========================================================
# LIQUIDITY HEATMAP DATA
# =========================================================

def liquidity_table():

    rows = []

    for side in ["asks", "bids"]:

        for price, data in market.depth_history[side].items():

            rows.append({

                "Side": side.upper(),

                "Price": price,

                "Initial": data["initial"],

                "Remaining": data["remaining"],

                "Added": data["added"],

                "Executed": data["executed"],

                "Replenishment": data["replenishment"],

                "Pulling": data["pulling"]

            })

    return pd.DataFrame(rows)


# =========================================================
# USER INTERFACE
# =========================================================

st.title("NIFTY FUTURES LIQUIDITY MONITOR")

st.caption(
    "UPSTOX LIVE DATA | DOM | TAPE | LIQUIDITY"
)

with st.sidebar:

    st.subheader("UPSTOX CONNECTION")

    token = st.text_input(
        "Access Token",
        type="password",
        value=st.secrets.get(
            "UPSTOX_ACCESS_TOKEN",
            ""
        )
    )

    connect = st.button(
        "CONNECT FEED",
        use_container_width=True
    )

try:

    instrument_key, trading_symbol = get_nifty_future()

    st.caption(
        f"CURRENT INSTRUMENT: {trading_symbol}"
    )

except Exception as e:

    st.error(str(e))
    st.stop()


if connect:

    if token:

        try:

            connect_feed(
                token,
                instrument_key
            )

            st.success("Connection requested")

        except Exception as e:

            st.error(str(e))

    else:

        st.warning("Enter Upstox access token")


if token and market.streamer is None:

    try:

        connect_feed(
            token,
            instrument_key
        )

    except Exception as e:

        st.error(str(e))


st_autorefresh(
    interval=REFRESH_MS,
    key="refresh"
)


# =========================================================
# LIVE STATUS
# =========================================================

if market.connected:

    st.success("● LIVE CONNECTION")

else:

    st.warning(
        f"● {market.status}"
    )

if market.error:
    st.error(market.error)


# =========================================================
# TOP METRICS
# =========================================================

c1, c2, c3, c4 = st.columns(4)

c1.metric(
    "NIFTY FUTURES",
    f"{market.ltp:,.2f}" if market.ltp else "—"
)

c2.metric(
    "EXECUTED BUY EST.",
    f"{market.executed_buy:,}"
)

c3.metric(
    "EXECUTED SELL EST.",
    f"{market.executed_sell:,}"
)

c4.metric(
    "LAST TRADE QTY",
    f"{market.ltq:,}"
)


# =========================================================
# DOM
# =========================================================

st.divider()

st.subheader(
    "01 | LIVE DOM"
)

dom = create_dom()

if not dom.empty:

    st.dataframe(

        dom,

        use_container_width=True,

        hide_index=True,

        height=280

    )

else:

    st.info("Waiting for live market depth")


st.caption(
    "Replenishment and Pulling are snapshot-based estimates, "
    "not confirmed order-level events."
)


# =========================================================
# MOUNTAIN CHART
# =========================================================

st.divider()

st.subheader(
    "02 | THREE MINUTE MOUNTAIN CHART"
)

st.plotly_chart(

    mountain_chart(),

    use_container_width=True,

    config={
        "displayModeBar": False,
        "scrollZoom": False
    }

)


# =========================================================
# VOLUME PROFILE
# =========================================================

st.divider()

left, right = st.columns(2)

with left:

    st.subheader(
        "03 | VOLUME PROFILE"
    )

    st.plotly_chart(

        volume_profile(),

        use_container_width=True,

        config={
            "displayModeBar": False
        }

    )


# =========================================================
# LIQUIDITY HEATMAP / TABLE
# =========================================================

with right:

    st.subheader(
        "04 | LIQUIDITY MONITOR"
    )

    liquidity = liquidity_table()

    if not liquidity.empty:

        st.dataframe(

            liquidity,

            use_container_width=True,

            hide_index=True,

            height=300

        )

    else:

        st.info(
            "Waiting for liquidity updates"
        )


# =========================================================
# VISIBLE LIQUIDITY SUMMARY
# =========================================================

st.divider()

bid_total = sum(
    row["qty"] for row in market.bids
)

ask_total = sum(
    row["qty"] for row in market.asks
)

s1, s2, s3 = st.columns(3)

s1.metric(
    "VISIBLE BID LIQUIDITY",
    f"{bid_total:,}"
)

s2.metric(
    "VISIBLE ASK LIQUIDITY",
    f"{ask_total:,}"
)

s3.metric(
    "BID / ASK RATIO",
    f"{bid_total / ask_total:.2f}"
    if ask_total else "—"
)


# =========================================================
# DATA LIMITATIONS
# =========================================================

st.caption(
    "DATA NOTE: Upstox Full mode generally provides up to "
    "5 depth levels, not 30. This dashboard displays received "
    "levels only. Trade-side classification, replenishment "
    "and pulling are estimates. Volume Profile uses locally "
    "received last-traded quantities and is not a complete "
    "exchange historical volume-at-price feed. Initial and "
    "remaining quantities are tracked while price levels "
    "remain visible; disappeared levels are not retained "
    "as confirmed cancellation events."
)
