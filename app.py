
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import requests
import gzip
import json
import time
import threading
import queue
import upstox_client
import math

from datetime import datetime
from collections import defaultdict, deque

# =========================================================
# PAGE CONFIG
# =========================================================

st.set_page_config(
    page_title="NIFTY FUTURES LIQUIDITY TERMINAL",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed"
)

st.markdown("""
<style>
.stApp {
    background:#080B12;
    color:#E6EDF3;
}
[data-testid="stHeader"] {
    background:#080B12;
}
.block-container {
    padding-top:.5rem;
    padding-bottom:.5rem;
    padding-left:.5rem;
    padding-right:.5rem;
}
h1 {
    color:#FFD43B !important;
    font-size:22px !important;
}
h2,h3 {
    color:#00C8FF !important;
}
[data-testid="stMetric"] {
    background:#111B2A;
    border:1px solid #34445B;
    border-radius:5px;
    padding:6px;
}
[data-testid="stMetricLabel"] {
    color:#91A7C0 !important;
    font-size:10px !important;
}
[data-testid="stMetricValue"] {
    color:#FFD43B !important;
    font-size:18px !important;
}
[data-testid="stSidebar"] {
    background:#0D1420;
}
.stButton button {
    background:#173653;
    color:white;
    border:1px solid #249BFF;
}
div[data-testid="stDataFrame"] {
    border:1px solid #26364B;
}
small {
    color:#91A7C0;
}
@media(max-width:700px) {
    .block-container {
        padding-left:.25rem;
        padding-right:.25rem;
    }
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
MAX_TICKS = 15000
MAX_TAPE = 100
PROFILE_BUCKET = 5


# =========================================================
# MARKET DATA STORAGE
# =========================================================

class MarketData:

    def __init__(self):

        self.lock = threading.RLock()

        self.ltp = 0.0
        self.ltq = 0
        self.previous_ltp = 0.0

        self.bids = []
        self.asks = []

        self.ticks = deque(maxlen=MAX_TICKS)
        self.tape = deque(maxlen=MAX_TAPE)

        self.profile = defaultdict(int)

        self.executed_buy = 0
        self.executed_sell = 0
        self.neutral_volume = 0

        self.initial_bid = {}
        self.initial_ask = {}

        self.bid_added = defaultdict(int)
        self.ask_added = defaultdict(int)

        self.bid_pull = defaultdict(int)
        self.ask_pull = defaultdict(int)

        self.last_bid_depth = {}
        self.last_ask_depth = {}

        self.connected = False
        self.status = "DISCONNECTED"
        self.error = None

        self.streamer = None
        self.instrument_key = None
        self.token_signature = None

        self.last_update = None


@st.cache_resource
def get_market():

    return MarketData()


market = get_market()


# =========================================================
# INSTRUMENT MASTER
# =========================================================

@st.cache_data(ttl=1800, show_spinner=False)
def load_instruments():

    response = requests.get(
        MASTER_URL,
        timeout=30
    )

    response.raise_for_status()

    try:
        raw = gzip.decompress(response.content)
    except OSError:
        raw = response.content

    return pd.DataFrame(
        json.loads(raw.decode("utf-8"))
    )


def parse_expiry(value):

    try:

        if pd.isna(value):
            return pd.NaT

        text = str(value).strip()

        if text.isdigit():

            number = int(text)

            unit = "ms" if number > 10**11 else "s"

            return pd.to_datetime(
                number,
                unit=unit,
                errors="coerce"
            )

        return pd.to_datetime(
            text,
            errors="coerce"
        )

    except Exception:

        return pd.NaT


@st.cache_data(ttl=900, show_spinner=False)
def get_nifty_futures():

    df = load_instruments()

    required = [
        "segment",
        "instrument_type",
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
            "Instrument master missing columns: "
            + str(missing)
        )

    segment = (
        df["segment"]
        .astype(str)
        .str.upper()
    )

    instrument_type = (
        df["instrument_type"]
        .astype(str)
        .str.upper()
    )

    if "underlying_symbol" in df.columns:

        underlying = (
            df["underlying_symbol"]
            .astype(str)
            .str.upper()
        )

        mask = (
            (segment == "NSE_FO") &
            (instrument_type == "FUT") &
            (underlying == "NIFTY")
        )

    else:

        symbol = (
            df["trading_symbol"]
            .astype(str)
            .str.upper()
        )

        mask = (
            (segment == "NSE_FO") &
            (instrument_type == "FUT") &
            symbol.str.startswith("NIFTY")
        )

    futures = df[mask].copy()

    if futures.empty:

        raise ValueError(
            "NIFTY Futures not found in instrument master."
        )

    futures["expiry_date"] = (
        futures["expiry"].apply(parse_expiry)
    )

    today = pd.Timestamp.now().normalize()

    futures = futures[
        futures["expiry_date"].notna() &
        (futures["expiry_date"] >= today)
    ]

    if futures.empty:

        raise ValueError(
            "No upcoming NIFTY Futures expiry found."
        )

    futures = futures.sort_values("expiry_date")

    return futures


# =========================================================
# GENERIC DATA CONVERSION
# =========================================================

def object_to_dict(obj):

    if obj is None:
        return {}

    if isinstance(obj, dict):
        return obj

    if isinstance(obj, list):

        return [
            object_to_dict(x)
            for x in obj
        ]

    if hasattr(obj, "DESCRIPTOR"):

        try:

            from google.protobuf.json_format import MessageToDict

            return MessageToDict(
                obj,
                preserving_proto_field_name=False
            )

        except Exception:
            pass

    if hasattr(obj, "to_dict"):

        try:
            return obj.to_dict()
        except Exception:
            pass

    if hasattr(obj, "__dict__"):

        try:

            result = {}

            for key, value in vars(obj).items():

                if not key.startswith("_"):

                    result[key] = object_to_dict(value)

            return result

        except Exception:
            pass

    return obj


def find_value(data, names):

    wanted = {
        str(x).lower()
        for x in names
    }

    if isinstance(data, dict):

        for key, value in data.items():

            if str(key).lower() in wanted:
                return value

        for value in data.values():

            found = find_value(value, names)

            if found is not None:
                return found

    elif isinstance(data, list):

        for value in data:

            found = find_value(value, names)

            if found is not None:
                return found

    return None


def find_depth(data):

    if isinstance(data, dict):

        for key, value in data.items():

            if str(key).lower() in (
                "bidaskquote",
                "bid_ask_quote",
                "bidaskquotes"
            ):

                if isinstance(value, list):
                    return value

            result = find_depth(value)

            if result is not None:
                return result

    elif isinstance(data, list):

        for value in data:

            result = find_depth(value)

            if result is not None:
                return result

    return None


def safe_float(value, default=0.0):

    try:

        if value is None:
            return default

        return float(value)

    except Exception:

        return default


def safe_int(value, default=0):

    try:

        if value is None:
            return default

        return int(float(value))

    except Exception:

        return default


# =========================================================
# DEPTH PARSER
# =========================================================

def extract_depth(data):

    depth = find_depth(data)

    bids = []
    asks = []

    if not depth:
        return bids, asks

    for item in depth:

        if not isinstance(item, dict):
            continue

        bid_price = safe_float(
            find_value(item, ["bidP", "bidPrice", "bid_price"])
        )

        bid_qty = safe_int(
            find_value(item, ["bidQ", "bidQty", "bid_quantity"])
        )

        ask_price = safe_float(
            find_value(item, ["askP", "askPrice", "ask_price"])
        )

        ask_qty = safe_int(
            find_value(item, ["askQ", "askQty", "ask_quantity"])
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

    bids.sort(
        key=lambda x: x["price"],
        reverse=True
    )

    asks.sort(
        key=lambda x: x["price"]
    )

    return bids, asks


# =========================================================
# MARKET DATA UPDATE
# =========================================================

def update_market(data):

    try:

        payload = object_to_dict(data)

        if not isinstance(payload, dict):
            return

        ltp = safe_float(
            find_value(payload, ["ltp", "lastPrice"])
        )

        ltq = safe_int(
            find_value(payload, ["ltq", "lastTradedQty"])
        )

        bids, asks = extract_depth(payload)

        with market.lock:

            previous = market.ltp

            if ltp > 0:

                market.previous_ltp = previous
                market.ltp = ltp

            market.ltq = ltq

            now = datetime.now()

            if ltp > 0 and ltq > 0:

                side = "NEUTRAL"

                if previous > 0:

                    if ltp > previous:

                        side = "BUY"

                        market.executed_buy += ltq

                    elif ltp < previous:

                        side = "SELL"

                        market.executed_sell += ltq

                    else:

                        market.neutral_volume += ltq

                market.tape.appendleft({

                    "time": now.strftime("%H:%M:%S"),

                    "price": ltp,

                    "qty": ltq,

                    "side": side

                })

                market.ticks.append({

                    "time": now,

                    "price": ltp,

                    "qty": ltq

                })

                bucket = (
                    round(ltp / PROFILE_BUCKET)
                    * PROFILE_BUCKET
                )

                market.profile[bucket] += ltq

            # ---------------------------------------------
            # LIQUIDITY SNAPSHOT COMPARISON
            # ---------------------------------------------

            current_bids = {
                x["price"]: x["qty"]
                for x in bids
            }

            current_asks = {
                x["price"]: x["qty"]
                for x in asks
            }

            # BID SIDE

            for price, qty in current_bids.items():

                if price not in market.initial_bid:

                    market.initial_bid[price] = qty

                old_qty = market.last_bid_depth.get(
                    price,
                    qty
                )

                if qty > old_qty:

                    market.bid_added[price] += (
                        qty - old_qty
                    )

                elif qty < old_qty:

                    market.bid_pull[price] += (
                        old_qty - qty
                    )

            # ASK SIDE

            for price, qty in current_asks.items():

                if price not in market.initial_ask:

                    market.initial_ask[price] = qty

                old_qty = market.last_ask_depth.get(
                    price,
                    qty
                )

                if qty > old_qty:

                    market.ask_added[price] += (
                        qty - old_qty
                    )

                elif qty < old_qty:

                    market.ask_pull[price] += (
                        old_qty - qty
                    )

            market.last_bid_depth = current_bids
            market.last_ask_depth = current_asks

            market.bids = bids
            market.asks = asks

            market.last_update = now

    except Exception as e:

        with market.lock:
            market.error = str(e)


# =========================================================
# UPSTOX CONNECTION
# =========================================================

def connect_upstox(access_token, instrument_key):

    with market.lock:

        if (
            market.connected and
            market.instrument_key == instrument_key and
            market.token_signature == hash(access_token)
        ):

            return

        old_streamer = market.streamer

        market.streamer = None
        market.connected = False

        market.status = "CONNECTING"

        market.instrument_key = instrument_key
        market.token_signature = hash(access_token)

    if old_streamer is not None:

        try:
            old_streamer.disconnect()
        except Exception:
            pass

    def worker():

        try:

            configuration = (
                upstox_client.Configuration()
            )

            configuration.access_token = access_token

            api_client = (
                upstox_client.ApiClient(configuration)
            )

            streamer = (
                upstox_client.MarketDataStreamerV3(
                    api_client,
                    [instrument_key],
                    "full"
                )
            )

            with market.lock:
                market.streamer = streamer

            def on_open():

                with market.lock:

                    market.connected = True
                    market.status = "CONNECTED"
                    market.error = None

            def on_message(message):

                update_market(message)

            def on_error(error):

                with market.lock:

                    market.connected = False
                    market.status = "ERROR"
                    market.error = str(error)

            def on_close(*args):

                with market.lock:

                    market.connected = False
                    market.status = "DISCONNECTED"

            streamer.on("open", on_open)
            streamer.on("message", on_message)
            streamer.on("error", on_error)
            streamer.on("close", on_close)

            streamer.connect()

        except Exception as e:

            with market.lock:

                market.connected = False
                market.status = "ERROR"
                market.error = str(e)

    thread = threading.Thread(
        target=worker,
        daemon=True
    )

    thread.start()


# =========================================================
# SIDEBAR
# =========================================================

with st.sidebar:

    st.title("CONNECTION SETTINGS")

    access_token = st.text_input(
        "Upstox Access Token",
        type="password"
    )

    st.caption(
        "Do not publish your access token in GitHub."
    )

    connect_button = st.button(
        "CONNECT LIVE DATA",
        use_container_width=True
    )

    disconnect_button = st.button(
        "DISCONNECT",
        use_container_width=True
    )

    st.divider()

    st.write("Data mode: FULL")
    st.write("Exchange: NSE_FO")
    st.write("Instrument: NIFTY FUTURES")

    if disconnect_button:

        with market.lock:

            streamer = market.streamer

            market.streamer = None
            market.connected = False
            market.status = "DISCONNECTED"

        if streamer is not None:

            try:
                streamer.disconnect()
            except Exception:
                pass


# =========================================================
# INSTRUMENT SELECTION
# =========================================================

st.title("NIFTY FUTURES | LIQUIDITY TERMINAL")

try:

    futures = get_nifty_futures()

    symbols = futures[
        "trading_symbol"
    ].tolist()

    selected_symbol = st.selectbox(
        "Select NIFTY Futures Contract",
        symbols,
        index=0
    )

    selected_row = futures[
        futures["trading_symbol"] == selected_symbol
    ].iloc[0]

    instrument_key = str(
        selected_row["instrument_key"]
    )

    if connect_button:

        if not access_token.strip():

            st.error("Enter your Upstox access token.")

        else:

            connect_upstox(
                access_token.strip(),
                instrument_key
            )

except Exception as e:

    st.error(
        "Instrument lookup error: " + str(e)
    )

    st.stop()


# =========================================================
# REFRESH
# =========================================================

st_autorefresh(
    interval=REFRESH_MS,
    key="market_refresh"
)


# =========================================================
# SNAPSHOT
# =========================================================

with market.lock:

    ltp = market.ltp
    ltq = market.ltq

    bids = list(market.bids)
    asks = list(market.asks)

    tape = list(market.tape)
    ticks = list(market.ticks)

    profile = dict(market.profile)

    buy_volume = market.executed_buy
    sell_volume = market.executed_sell
    neutral_volume = market.neutral_volume

    status = market.status
    error = market.error

    bid_added = dict(market.bid_added)
    ask_added = dict(market.ask_added)

    bid_pull = dict(market.bid_pull)
    ask_pull = dict(market.ask_pull)

    initial_bid = dict(market.initial_bid)
    initial_ask = dict(market.initial_ask)


# =========================================================
# CONNECTION STATUS
# =========================================================

col1, col2, col3 = st.columns(3)

with col1:

    st.metric(
        "CONNECTION",
        status
    )

with col2:

    st.metric(
        "NIFTY FUTURES LTP",
        f"{ltp:,.2f}"
    )

with col3:

    st.metric(
        "LAST TRADED QTY",
        f"{ltq:,}"
    )

if error:

    st.warning(
        "Feed diagnostic: " + str(error)
    )


# =========================================================
# MARKET PRESSURE
# =========================================================

total_volume = buy_volume + sell_volume

if total_volume > 0:

    buy_percent = (
        buy_volume / total_volume
    ) * 100

    sell_percent = (
        sell_volume / total_volume
    ) * 100

else:

    buy_percent = 0
    sell_percent = 0


st.subheader("MARKET PRESSURE")

p1, p2, p3 = st.columns(3)

with p1:

    st.metric(
        "ESTIMATED BUY",
        f"{buy_volume:,}"
    )

with p2:

    st.metric(
        "ESTIMATED SELL",
        f"{sell_volume:,}"
    )

with p3:

    st.metric(
        "BUY PRESSURE",
        f"{buy_percent:.1f}%"
    )

st.progress(
    min(max(buy_percent / 100, 0.0), 1.0)
)


# =========================================================
# NORMAL DOM
# =========================================================

st.subheader("NORMAL MARKET DEPTH")

normal_rows = []

levels = max(
    len(bids),
    len(asks),
    5
)

for i in range(levels):

    bid = (
        bids[i]
        if i < len(bids)
        else {}
    )

    ask = (
        asks[i]
        if i < len(asks)
        else {}
    )

    normal_rows.append({

        "BID QTY": bid.get("qty", ""),

        "BID PRICE": bid.get("price", ""),

        "ASK PRICE": ask.get("price", ""),

        "ASK QTY": ask.get("qty", "")

    })


normal_df = pd.DataFrame(normal_rows)

st.dataframe(
    normal_df,
    use_container_width=True,
    hide_index=True,
    height=210
)


# =========================================================
# ADVANCED DOM
# =========================================================

st.subheader("ADVANCED LIQUIDITY DOM")

advanced_rows = []

for i in range(levels):

    bid = (
        bids[i]
        if i < len(bids)
        else {}
    )

    ask = (
        asks[i]
        if i < len(asks)
        else {}
    )

    bp = bid.get("price", 0)
    bq = bid.get("qty", 0)

    ap = ask.get("price", 0)
    aq = ask.get("qty", 0)

    advanced_rows.append({

        "BID PULL": bid_pull.get(bp, 0),

        "BID ADD": bid_added.get(bp, 0),

        "BID QTY": bq,

        "BID PRICE": bp,

        "ASK PRICE": ap,

        "ASK QTY": aq,

        "ASK ADD": ask_added.get(ap, 0),

        "ASK PULL": ask_pull.get(ap, 0)

    })


advanced_df = pd.DataFrame(
    advanced_rows
)

st.dataframe(
    advanced_df,
    use_container_width=True,
    hide_index=True,
    height=230
)


# =========================================================
# LIQUIDITY SUMMARY
# =========================================================

st.subheader("LIQUIDITY MONITOR")

best_bid = bids[0] if bids else {}
best_ask = asks[0] if asks else {}

bb_price = best_bid.get("price", 0)
ba_price = best_ask.get("price", 0)

bb_qty = best_bid.get("qty", 0)
ba_qty = best_ask.get("qty", 0)

bid_initial = initial_bid.get(
    bb_price,
    bb_qty
)

ask_initial = initial_ask.get(
    ba_price,
    ba_qty
)

l1, l2, l3, l4 = st.columns(4)

with l1:

    st.metric(
        "BEST BID QTY",
        f"{bb_qty:,}"
    )

with l2:

    st.metric(
        "BEST ASK QTY",
        f"{ba_qty:,}"
    )

with l3:

    st.metric(
        "BID INITIAL",
        f"{bid_initial:,}"
    )

with l4:

    st.metric(
        "ASK INITIAL",
        f"{ask_initial:,}"
    )

l5, l6, l7, l8 = st.columns(4)

with l5:

    st.metric(
        "BID ADDED",
        f"{bid_added.get(bb_price, 0):,}"
    )

with l6:

    st.metric(
        "ASK ADDED",
        f"{ask_added.get(ba_price, 0):,}"
    )

with l7:

    st.metric(
        "BID PULL EST.",
        f"{bid_pull.get(bb_price, 0):,}"
    )

with l8:

    st.metric(
        "ASK PULL EST.",
        f"{ask_pull.get(ba_price, 0):,}"
    )


# =========================================================
# TAPE
# =========================================================

st.subheader("LIVE TIME & SALES TAPE")

tape_rows = []

for item in tape:

    tape_rows.append({

        "TIME": item["time"],

        "PRICE": item["price"],

        "QTY": item["qty"],

        "SIDE": item["side"]

    })

if tape_rows:

    tape_df = pd.DataFrame(tape_rows)

    def color_tape(row):

        if row["SIDE"] == "BUY":

            return [
                "color:#00E676;font-weight:bold"
            ] * len(row)

        if row["SIDE"] == "SELL":

            return [
                "color:#FF5252;font-weight:bold"
            ] * len(row)

        return [
            "color:#FFD43B"
        ] * len(row)

    st.dataframe(
        tape_df,
        use_container_width=True,
        hide_index=True,
        height=260
    )

else:

    st.info("Waiting for live trades...")


# =========================================================
# 3-MINUTE MOUNTAIN CHART
# =========================================================

st.subheader("3-MINUTE PRICE CHART")

if ticks:

    chart_df = pd.DataFrame(ticks)

    chart_df["time"] = pd.to_datetime(
        chart_df["time"]
    )

    chart_df = chart_df.set_index(
        "time"
    )

    chart_3m = (
        chart_df
        .resample("3min")
        .agg({
            "price": "last",
            "qty": "sum"
        })
        .dropna(subset=["price"])
        .reset_index()
    )

    fig = go.Figure()

    fig.add_trace(
        go.Scatter(
            x=chart_3m["time"],
            y=chart_3m["price"],
            mode="lines",
            name="NIFTY FUTURES",
            line=dict(
                color="#00C8FF",
                width=2
            ),
            fill="tozeroy",
            fillcolor="rgba(0,200,255,0.12)"
        )
    )

    fig.update_layout(
        height=300,
        template="plotly_dark",
        paper_bgcolor="#080B12",
        plot_bgcolor="#080B12",
        margin=dict(
            l=10,
            r=10,
            t=10,
            b=10
        ),
        showlegend=False,
        xaxis=dict(
            title="TIME",
            showgrid=False
        ),
        yaxis=dict(
            title="PRICE",
            side="right",
            gridcolor="#243247"
        )
    )

    st.plotly_chart(
        fig,
        use_container_width=True,
        config={"displayModeBar": False}
    )

else:

    st.info("Waiting for chart data...")


# =========================================================
# VOLUME PROFILE
# =========================================================

st.subheader("VOLUME PROFILE")

if profile:

    profile_df = pd.DataFrame([

        {
            "PRICE": price,
            "VOLUME": volume
        }

        for price, volume in profile.items()

    ])

    profile_df = profile_df.sort_values(
        "PRICE"
    )

    vp_fig = go.Figure()

    vp_fig.add_trace(
        go.Bar(
            x=profile_df["VOLUME"],
            y=profile_df["PRICE"],
            orientation="h",
            marker_color="#249BFF",
            name="VOLUME"
        )
    )

    vp_fig.update_layout(
        height=350,
        template="plotly_dark",
        paper_bgcolor="#080B12",
        plot_bgcolor="#080B12",
        margin=dict(
            l=10,
            r=10,
            t=10,
            b=10
        ),
        xaxis_title="TRADED VOLUME",
        yaxis_title="PRICE",
        yaxis=dict(
            side="right",
            gridcolor="#243247"
        ),
        showlegend=False
    )

    st.plotly_chart(
        vp_fig,
        use_container_width=True,
        config={"displayModeBar": False}
    )

else:

    st.info(
        "Volume profile will build from trades observed after connection."
    )


# =========================================================
# LIQUIDITY HEATMAP
# =========================================================

st.subheader("LIQUIDITY HEATMAP")

heat_rows = []

for item in bids:

    price = item["price"]

    heat_rows.append({

        "PRICE": price,

        "SIDE": "BID",

        "RESTING QTY": item["qty"],

        "ADDED": bid_added.get(price, 0),

        "PULL EST.": bid_pull.get(price, 0)

    })


for item in asks:

    price = item["price"]

    heat_rows.append({

        "PRICE": price,

        "SIDE": "ASK",

        "RESTING QTY": item["qty"],

        "ADDED": ask_added.get(price, 0),

        "PULL EST.": ask_pull.get(price, 0)

    })


if heat_rows:

    heat_df = pd.DataFrame(heat_rows)

    heat_df = heat_df.sort_values(
        "PRICE",
        ascending=False
    )

    def heat_style(row):

        if row["SIDE"] == "BID":

            return [
                "background-color:#103B2C;color:#00E676"
            ] * len(row)

        return [
            "background-color:#451B25;color:#FF5252"
        ] * len(row)

    st.dataframe(
        heat_df.style.apply(
            heat_style,
            axis=1
        ),
        use_container_width=True,
        hide_index=True,
        height=300
    )

else:

    st.info("Waiting for liquidity levels...")


# =========================================================
# DATA LIMITATIONS
# =========================================================

st.divider()

st.caption(
    "DATA NOTES: Upstox depth is displayed as received. "
    "The feed may provide fewer than 30 depth levels. "
    "Buy/Sell aggressor classification uses LTP movement and is an estimate. "
    "Pulling and replenishment are snapshot-based estimates, not confirmed "
    "exchange order events. Volume Profile is built from locally observed "
    "trades after connection, not complete historical exchange volume-at-price."
)

st.caption(
    "This dashboard is a decision-support tool. "
    "It does not guarantee breakout, absorption or market direction."
)
