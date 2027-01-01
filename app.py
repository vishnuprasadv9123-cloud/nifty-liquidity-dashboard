
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import requests
import gzip
import json
import time
import threading
import upstox_client

from datetime import datetime
from collections import defaultdict, deque


# =========================================================
# NIFTY FUTURES LIQUIDITY DASHBOARD
# UPSTOX API | NORMAL DOM | ADVANCED DOM | TAPE
# =========================================================

st.set_page_config(
    page_title="NIFTY Futures | Bloomberg Liquidity",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed"
)

# =========================================================
# BLOOMBERG-INSPIRED DARK THEME
# =========================================================

st.markdown("""
<style>
.stApp {
    background: #080B12;
    color: #E6EDF3;
}
[data-testid="stHeader"] {
    background: #080B12;
}
.block-container {
    padding-top: 0.45rem;
    padding-bottom: 0.5rem;
    padding-left: 0.8rem;
    padding-right: 0.8rem;
}
h1 {
    color: #FFD43B !important;
    font-size: 25px !important;
    font-weight: 800 !important;
}
h2, h3 {
    color: #00C8FF !important;
    font-weight: 700 !important;
}
p, label, span {
    color: #D5DCE5;
}
[data-testid="stMetric"] {
    background: #111B2A;
    border: 1px solid #34445B;
    border-radius: 5px;
    padding: 7px;
}
[data-testid="stMetricLabel"] {
    color: #8FA7C2 !important;
    font-size: 11px !important;
}
[data-testid="stMetricValue"] {
    color: #FFD43B !important;
    font-size: 22px !important;
}
[data-testid="stDataFrame"] {
    border: 1px solid #34445B;
    border-radius: 5px;
}
[data-testid="stSidebar"] {
    background: #0D1420;
}
hr {
    border-color: #34445B;
}
.stButton button {
    background: #173653;
    color: #FFFFFF;
    border: 1px solid #249BFF;
    font-weight: bold;
}
.stButton button:hover {
    background: #20527D;
    color: #FFFFFF;
    border: 1px solid #FFD43B;
}
[data-testid="stAlert"] {
    background: #111B2A;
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

REFRESH_MS = 1500
MAX_TICKS = 10000
MAX_TAPE = 100
PROFILE_BUCKET = 5


# =========================================================
# INSTRUMENT MASTER
# =========================================================

@st.cache_data(ttl=1800, show_spinner=False)
def get_nifty_future():

    response = requests.get(
        MASTER_URL,
        timeout=30
    )
    response.raise_for_status()

    raw_data = gzip.decompress(response.content)
    instruments = json.loads(raw_data.decode("utf-8"))

    df = pd.DataFrame(instruments)

    required = [
        "segment",
        "instrument_type",
        "underlying_symbol",
        "instrument_key",
        "trading_symbol",
        "expiry"
    ]

    missing = [c for c in required if c not in df.columns]

    if missing:
        raise ValueError(
            f"Instrument master missing columns: {missing}"
        )

    futures = df[
        (df["segment"].astype(str).str.upper() == "NSE_FO") &
        (df["instrument_type"].astype(str).str.upper() == "FUT") &
        (df["underlying_symbol"].astype(str).str.upper() == "NIFTY")
    ].copy()

    if futures.empty:
        raise ValueError(
            "NIFTY Futures not found. Instrument master fields "
            "did not match NSE_FO / FUT / NIFTY."
        )

    def parse_expiry(value):

        if pd.isna(value):
            return pd.NaT

        try:
            text = str(value).strip()

            if text.isdigit():
                return pd.to_datetime(
                    int(text),
                    unit="ms",
                    errors="coerce"
                )

            return pd.to_datetime(
                text,
                errors="coerce"
            )

        except Exception:
            return pd.NaT

    futures["expiry_date"] = futures["expiry"].apply(
        parse_expiry
    )

    today = pd.Timestamp.now().normalize()

    futures = futures[
        futures["expiry_date"].notna() &
        (futures["expiry_date"] >= today)
    ].copy()

    futures = futures.sort_values("expiry_date")

    if futures.empty:
        raise ValueError(
            "NIFTY Futures found, but no valid upcoming expiry."
        )

    first = futures.iloc[0]

    return (
        str(first["instrument_key"]),
        str(first["trading_symbol"])
    )


# =========================================================
# MARKET DATA STATE
# =========================================================

class MarketData:

    def __init__(self):

        self.ltp = 0.0
        self.ltq = 0

        self.bids = []
        self.asks = []

        self.ticks = deque(maxlen=MAX_TICKS)
        self.tape = deque(maxlen=MAX_TAPE)

        self.executed_buy = 0
        self.executed_sell = 0
        self.neutral_volume = 0

        self.connected = False
        self.status = "DISCONNECTED"
        self.error = None

        self.streamer = None
        self.instrument_key = None
        self.token_signature = None

        self.depth_history = {
            "bids": {},
            "asks": {}
        }

        self.profile = defaultdict(int)

        self.lock = threading.RLock()


@st.cache_resource
def get_market():
    return MarketData()


market = get_market()


# =========================================================
# RECURSIVE DATA CONVERSION
# =========================================================

def to_dict(value):

    if isinstance(value, dict):
        return {
            k: to_dict(v)
            for k, v in value.items()
        }

    if isinstance(value, list):
        return [to_dict(v) for v in value]

    if isinstance(value, tuple):
        return [to_dict(v) for v in value]

    if hasattr(value, "to_dict"):
        try:
            return to_dict(value.to_dict())
        except Exception:
            pass

    if hasattr(value, "__dict__"):
        try:
            return to_dict(vars(value))
        except Exception:
            pass

    return value


# =========================================================
# EXTRACT LTP AND MARKET DEPTH
# =========================================================

def extract_ltp(feed):

    full = feed.get("fullFeed", {})
    market_feed = full.get("marketFF", {})
    ltpc = market_feed.get("ltpc", {})

    ltp = float(ltpc.get("ltp", 0) or 0)
    ltq = int(ltpc.get("ltq", 0) or 0)

    return ltp, ltq


def extract_depth(feed):

    full = feed.get("fullFeed", {})
    market_feed = full.get("marketFF", {})

    level = market_feed.get("marketLevel", {})
    quotes = level.get("bidAskQuote", [])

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
# LIQUIDITY CHANGE ESTIMATES
# =========================================================

def update_liquidity(
    bids,
    asks,
    ltp,
    ltq,
    previous_ltp
):

    for side, rows in [
        ("bids", bids),
        ("asks", asks)
    ]:

        old_data = market.depth_history[side]
        new_data = {}

        for row in rows:

            price = round(row["price"], 2)
            qty = int(row["qty"])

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

            old_qty = int(previous["qty"])

            added = max(0, qty - old_qty)
            decrease = max(0, old_qty - qty)

            executed = 0

            # Approximate trade-side inference.
            # Not confirmed exchange execution attribution.
            if abs(price - ltp) < 0.011:

                if side == "asks" and ltp > previous_ltp:
                    executed = min(old_qty, ltq)

                elif side == "bids" and ltp < previous_ltp:
                    executed = min(old_qty, ltq)

            pulling = max(0, decrease - executed)

            new_data[price] = {
                "initial": previous["initial"],
                "remaining": qty,
                "added": previous["added"] + added,
                "executed": previous["executed"] + executed,
                "replenishment": added,
                "pulling": pulling,
                "qty": qty
            }

        market.depth_history[side] = new_data


# =========================================================
# WEBSOCKET CALLBACKS
# =========================================================

def on_open(*args):

    with market.lock:
        market.connected = True
        market.status = "CONNECTED"
        market.error = None


def on_error(error, *args):

    with market.lock:
        market.connected = False
        market.status = "ERROR"
        market.error = str(error)


def on_close(*args):

    with market.lock:
        market.connected = False
        market.status = "DISCONNECTED"


def on_message(message, *args):

    payload = to_dict(message)

    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return

    if not isinstance(payload, dict):
        return

    feeds = payload.get("feeds", {})

    if not isinstance(feeds, dict):
        return

    for key, raw_feed in feeds.items():

        if key != market.instrument_key:
            continue

        try:

            feed = to_dict(raw_feed)

            ltp, ltq = extract_ltp(feed)
            bids, asks = extract_depth(feed)

            with market.lock:

                previous_ltp = market.ltp

                if ltp > 0:

                    side = "NEUTRAL"

                    if previous_ltp > 0:

                        if ltp > previous_ltp:
                            side = "BUY"
                            market.executed_buy += ltq

                        elif ltp < previous_ltp:
                            side = "SELL"
                            market.executed_sell += ltq

                        else:
                            market.neutral_volume += ltq

                    market.ltp = ltp
                    market.ltq = ltq

                    market.ticks.append({
                        "time": time.time(),
                        "price": ltp,
                        "qty": ltq,
                        "side": side
                    })

                    market.tape.appendleft({
                        "Time": datetime.now().strftime("%H:%M:%S"),
                        "Price": ltp,
                        "Qty": ltq,
                        "Side": side
                    })

                    if ltq > 0:

                        bucket = (
                            round(ltp / PROFILE_BUCKET)
                            * PROFILE_BUCKET
                        )

                        market.profile[bucket] += ltq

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

        except Exception as e:

            with market.lock:
                market.error = f"Feed parsing error: {e}"


# =========================================================
# CONNECT UPSTOX
# =========================================================

def connect_feed(token, instrument_key):

    token_signature = hash(token)

    if (
        market.streamer is not None
        and market.instrument_key == instrument_key
        and market.token_signature == token_signature
    ):
        return

    if market.streamer is not None:

        try:
            market.streamer.disconnect()
        except Exception:
            pass

    configuration = upstox_client.Configuration()
    configuration.access_token = token

    api_client = upstox_client.ApiClient(configuration)

    streamer = upstox_client.MarketDataStreamerV3(
        api_client,
        [instrument_key],
        "full"
    )

    streamer.on("open", on_open)
    streamer.on("message", on_message)
    streamer.on("error", on_error)
    streamer.on("close", on_close)

    with market.lock:
        market.streamer = streamer
        market.instrument_key = instrument_key
        market.token_signature = token_signature
        market.connected = False
        market.status = "CONNECTING"
        market.error = None

    streamer.connect()


# =========================================================
# NORMAL UPSTOX DOM
# =========================================================

def create_normal_dom():

    with market.lock:
        bids = list(market.bids)
        asks = list(market.asks)

    rows = []
    count = max(len(bids), len(asks))

    for i in range(count):

        bid = bids[i] if i < len(bids) else {}
        ask = asks[i] if i < len(asks) else {}

        rows.append({
            "BID QTY": bid.get("qty", ""),
            "BID": round(bid.get("price", 0), 2) if bid else "",
            "ASK": round(ask.get("price", 0), 2) if ask else "",
            "ASK QTY": ask.get("qty", "")
        })

    return pd.DataFrame(rows)


# =========================================================
# ADVANCED DOM
# =========================================================

def create_advanced_dom():

    with market.lock:

        bids = list(market.bids)
        asks = list(market.asks)

        bid_history = dict(market.depth_history["bids"])
        ask_history = dict(market.depth_history["asks"])

    rows = []
    count = max(len(bids), len(asks))

    for i in range(count):

        bid = bids[i] if i < len(bids) else {}
        ask = asks[i] if i < len(asks) else {}

        bp = round(bid.get("price", 0), 2) if bid else 0
        ap = round(ask.get("price", 0), 2) if ask else 0

        bh = bid_history.get(bp, {})
        ah = ask_history.get(ap, {})

        rows.append({
            "BID PULL": bh.get("pulling", ""),
            "BID REPL.": bh.get("replenishment", ""),
            "BID QTY": bid.get("qty", ""),
            "BID": bp if bp else "",
            "ASK": ap if ap else "",
            "ASK QTY": ask.get("qty", ""),
            "ASK REPL.": ah.get("replenishment", ""),
            "ASK PULL": ah.get("pulling", "")
        })

    return pd.DataFrame(rows)


# =========================================================
# TABLE COLOUR FORMATTING
# =========================================================

def style_normal_dom(df):

    def apply_style(column):

        if column.name in ["BID", "BID QTY"]:
            return [
                "background-color:#063D32;color:#00E6A0;font-weight:bold"
                for _ in column
            ]

        if column.name in ["ASK", "ASK QTY"]:
            return [
                "background-color:#481D29;color:#FF667A;font-weight:bold"
                for _ in column
            ]

        return ["" for _ in column]

    return df.style.apply(apply_style, axis=0)


def style_advanced_dom(df):

    def apply_style(column):

        name = column.name

        if name in ["BID", "BID QTY"]:
            colour = (
                "background-color:#063D32;"
                "color:#00E6A0;font-weight:bold"
            )

        elif name in ["ASK", "ASK QTY"]:
            colour = (
                "background-color:#481D29;"
                "color:#FF667A;font-weight:bold"
            )

        elif "REPL" in name:
            colour = (
                "background-color:#102E50;"
                "color:#39A9FF;font-weight:bold"
            )

        elif "PULL" in name:
            colour = (
                "background-color:#493218;"
                "color:#FFB547;font-weight:bold"
            )

        else:
            colour = (
                "background-color:#111B2A;"
                "color:#E6EDF3"
            )

        return [colour for _ in column]

    return df.style.apply(apply_style, axis=0)


# =========================================================
# TAPE
# =========================================================

def create_tape():

    with market.lock:
        rows = list(market.tape)

    return pd.DataFrame(rows)


def style_tape(df):

    if df.empty:
        return df

    def apply_side(column):

        if column.name != "Side":
            return ["" for _ in column]

        styles = []

        for value in column:

            if value == "BUY":
                styles.append(
                    "background-color:#063D32;"
                    "color:#00E6A0;font-weight:bold"
                )

            elif value == "SELL":
                styles.append(
                    "background-color:#481D29;"
                    "color:#FF667A;font-weight:bold"
                )

            else:
                styles.append(
                    "background-color:#303744;"
                    "color:#D5DCE5"
                )

        return styles

    return df.style.apply(apply_side, axis=0)


# =========================================================
# 3-MINUTE MOUNTAIN CHART
# =========================================================

def mountain_chart():

    with market.lock:
        tick_data = list(market.ticks)

    fig = go.Figure()

    if not tick_data:
        return fig

    df = pd.DataFrame(tick_data)

    df["time"] = pd.to_datetime(
        df["time"],
        unit="s"
    )

    df = df.set_index("time")

    prices = (
        df["price"]
        .resample("3min")
        .last()
        .dropna()
    )

    if prices.empty:
        return fig

    fig.add_trace(
        go.Scatter(
            x=prices.index,
            y=prices.values,
            mode="lines",
            line=dict(
                color="#00D68F",
                width=2
            ),
            fill="tozeroy",
            fillcolor="rgba(0,214,143,0.18)",
            name="NIFTY FUTURES"
        )
    )

    fig.update_layout(
        title="3-MINUTE NIFTY FUTURES MOUNTAIN CHART",
        height=310,
        template="plotly_dark",
        paper_bgcolor="#080B12",
        plot_bgcolor="#080B12",
        font=dict(color="#D5DCE5"),
        margin=dict(l=10, r=10, t=45, b=10),
        showlegend=False,
        xaxis=dict(
            gridcolor="#1E2B3C",
            title=""
        ),
        yaxis=dict(
            gridcolor="#1E2B3C",
            title="Price"
        )
    )

    return fig


# =========================================================
# OBSERVED VOLUME PROFILE
# =========================================================

def volume_profile():

    with market.lock:
        tick_data = list(market.ticks)

    fig = go.Figure()

    if not tick_data:
        return fig

    df = pd.DataFrame(tick_data)
    df = df[df["qty"] > 0]

    if df.empty:
        return fig

    df["price_level"] = (
        df["price"] / PROFILE_BUCKET
    ).round() * PROFILE_BUCKET

    profile = (
        df.groupby("price
