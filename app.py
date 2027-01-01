
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import requests
import gzip
import json
import time
import threading
import upstox_client

from datetime import datetime, date
from streamlit_autorefresh import st_autorefresh
from collections import defaultdict, deque


# =========================================================
# NIFTY FUTURES LIQUIDITY DASHBOARD
# UPSTOX API - COMPLETE APP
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

REFRESH_MS = 1500
MAX_TICKS = 10000
PROFILE_BUCKET = 5


# =========================================================
# INSTRUMENT MASTER - FIXED
# =========================================================

@st.cache_data(ttl=1800, show_spinner=False)
def get_nifty_future():

    response = requests.get(
        MASTER_URL,
        timeout=30
    )

    response.raise_for_status()

    raw_data = gzip.decompress(response.content)

    instruments = json.loads(
        raw_data.decode("utf-8")
    )

    df = pd.DataFrame(instruments)

    required = [
        "segment",
        "instrument_type",
        "underlying_symbol",
        "instrument_key",
        "trading_symbol",
        "expiry"
    ]

    missing = [
        col for col in required
        if col not in df.columns
    ]

    if missing:
        raise ValueError(
            f"Instrument master missing columns: {missing}"
        )

    # NIFTY FUTURES ONLY
    futures = df[
        (df["segment"].astype(str).str.upper() == "NSE_FO") &
        (df["instrument_type"].astype(str).str.upper() == "FUT") &
        (df["underlying_symbol"].astype(str).str.upper() == "NIFTY")
    ].copy()

    if futures.empty:
        raise ValueError(
            "NIFTY Futures not found in instrument master. "
            "Check NSE_FO / FUT / NIFTY fields."
        )

    # EXPIRY CONVERSION
    def convert_expiry(value):

        if pd.isna(value):
            return pd.NaT

        try:

            if isinstance(value, (int, float)):

                return pd.to_datetime(
                    value,
                    unit="ms",
                    errors="coerce"
                )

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
        convert_expiry
    )

    today = pd.Timestamp.now().normalize()

    futures = futures[
        futures["expiry_date"].notna() &
        (futures["expiry_date"] >= today)
    ].copy()

    futures = futures.sort_values(
        "expiry_date"
    )

    if futures.empty:

        raise ValueError(
            "NIFTY Futures found, but no valid upcoming expiry. "
            "Please inspect the expiry values in the instrument master."
        )

    first = futures.iloc[0]

    return (
        first["instrument_key"],
        first["trading_symbol"]
    )


# =========================================================
# MARKET STATE
# =========================================================

class MarketData:

    def __init__(self):

        self.ltp = 0
        self.ltq = 0

        self.bids = []
        self.asks = []

        self.ticks = deque(maxlen=MAX_TICKS)
        self.tape = deque(maxlen=100)

        self.executed_buy = 0
        self.executed_sell = 0
        self.neutral_volume = 0

        self.connected = False
        self.status = "Disconnected"
        self.error = None

        self.streamer = None
        self.instrument_key = None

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
# DEPTH PARSING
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

            added = max(
                0,
                qty - old_qty
            )

            decrease = max(
                0,
                old_qty - qty
            )

            executed = 0

            if abs(price - ltp) < 0.011:

                if side == "asks" and ltp > previous_ltp:
                    executed = min(old_qty, ltq)

                elif side == "bids" and ltp < previous_ltp:
                    executed = min(old_qty, ltq)

            pulling = max(
                0,
                decrease - executed
            )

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

        # Ignore any unexpected instrument
        if key != market.instrument_key:
            continue

        try:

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

                            side = "NEUTRAL"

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

                        bucket = round(
                            ltp / PROFILE_BUCKET
                        ) * PROFILE_BUCKET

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

            market.error = str(e)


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

    market.status = "CONNECTING"

    streamer.connect()


# =========================================================
# DOM TABLE
# =========================================================

def create_dom():

    with market.lock:

        bids = list(market.bids)

        asks = list(market.asks)

        bid_history = dict(
            market.depth_history["bids"]
        )

        ask_history = dict(
            market.depth_history["asks"]
        )

    rows = []

    count = max(
        len(bids),
        len(asks)
    )

    for i in range(count):

        bid = bids[i] if i < len(bids) else {}

        ask = asks[i] if i < len(asks) else {}

        bp = round(
            bid.get("price", 0), 2
        )

        ap = round(
            ask.get("price", 0), 2
        )

        bh = bid_history.get(bp, {})

        ah = ask_history.get(ap, {})

        rows.append({

            "Bid Pull": bh.get("pulling", ""),

            "Bid Repl.": bh.get("replenishment", ""),

            "Bid Qty": bid.get("qty", ""),

            "BID": bp if bp else "",

            "ASK": ap if ap else "",

            "Ask Qty": ask.get("qty", ""),

            "Ask Repl.": ah.get("replenishment", ""),

            "Ask Pull": ah.get("pulling", "")

        })

    return pd.DataFrame(rows)


# =========================================================
# MOUNTAIN CHART - 3 MINUTES
# =========================================================

def mountain_chart():

    with market.lock:
        tick_data = list(market.ticks)

    if not tick_data:
        return go.Figure()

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

    with market.lock:
        tick_data = list(market.ticks)

    if not tick_data:
        return go.Figure()

    df = pd.DataFrame(tick_data)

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
# LIQUIDITY TABLE
# =========================================================

def liquidity_table():

    rows = []

    with market.lock:

        history = {
            "bids": dict(market.depth_history["bids"]),
            "asks": dict(market.depth_history["asks"])
        }

    for side in ["asks", "bids"]:

        for price, data in history[side].items():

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

st.title(
    "NIFTY FUTURES LIQUIDITY MONITOR"
)

st.caption(
    "UPSTOX LIVE DATA | DOM | TAPE | LIQUIDITY"
)


# =========================================================
# CONNECTION SETTINGS
# =========================================================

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


# =========================================================
# FIND NIFTY FUTURES
# =========================================================

try:

    instrument_key, trading_symbol = get_nifty_future()

    st.caption(
        f"CURRENT INSTRUMENT: {trading_symbol}"
    )

except Exception as e:

    st.error(
        f"NIFTY FUTURES INSTRUMENT ERROR: {e}"
    )

    st.stop()


# =========================================================
# START FEED
# =========================================================

if connect:

    if token:

        try:

            connect_feed(
                token,
                instrument_key
            )

            st.success(
                "Connection requested"
            )

        except Exception as e:

            st.error(str(e))

    else:

        st.warning(
            "Enter Upstox access token"
        )


if token and (
    market.streamer is None
    or market.instrument_key != instrument_key
):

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

with market.lock:

    ltp = market.ltp

    ltq = market.ltq

    executed_buy = market.executed_buy

    executed_sell = market.executed_sell

    neutral = market.neutral_volume

c1, c2, c3, c4, c5 = st.columns(5)

c1.metric(
    "NIFTY FUTURES",
    f"{ltp:,.2f}" if ltp else "—"
)

c2.metric(
    "EST. EXECUTED BUY",
    f"{executed_buy:,}"
)

c3.metric(
    "EST. EXECUTED SELL",
    f"{executed_sell:,}"
)

c4.metric(
    "NEUTRAL VOLUME",
    f"{neutral:,}"
)

c5.metric(
    "LAST TRADE QTY",
    f"{ltq:,}"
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

    st.info(
        "Waiting for live market depth"
    )

st.caption(
    "Bid/Ask Replenishment and Pulling are snapshot-based estimates."
)


# =========================================================
# TAPE
# =========================================================
