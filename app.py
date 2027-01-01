
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import requests
import gzip
import json
import threading
import upstox_client

from datetime import datetime
from collections import defaultdict, deque

# =========================================================
# PAGE CONFIGURATION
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
    padding-top:0.5rem;
    padding-bottom:0.5rem;
    padding-left:0.5rem;
    padding-right:0.5rem;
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
@media(max-width:700px) {
    .block-container {
        padding-left:0.25rem;
        padding-right:0.25rem;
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
# LOAD UPSTOX INSTRUMENT MASTER
# =========================================================

@st.cache_data(ttl=1800, show_spinner=False)
def load_instruments():

    response = requests.get(
        MASTER_URL,
        timeout=30,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    response.raise_for_status()

    try:
        raw = gzip.decompress(response.content)
    except OSError:
        raw = response.content

    data = json.loads(raw.decode("utf-8"))

    return pd.DataFrame(data)


# =========================================================
# EXPIRY CONVERSION - CORRECTED
# =========================================================

def parse_expiry(value):

    try:

        if pd.isna(value):
            return pd.NaT

        # Numeric values, including float timestamps
        if isinstance(value, (int, float)):

            number = float(value)

            if number > 10**11:
                return pd.to_datetime(
                    number,
                    unit="ms",
                    errors="coerce",
                    utc=True
                ).tz_convert(None)

            if number > 10**8:
                return pd.to_datetime(
                    number,
                    unit="s",
                    errors="coerce",
                    utc=True
                ).tz_convert(None)

        text = str(value).strip()

        if not text:
            return pd.NaT

        # Numeric timestamp stored as string
        try:

            number = float(text)

            if number > 10**11:
                return pd.to_datetime(
                    number,
                    unit="ms",
                    errors="coerce",
                    utc=True
                ).tz_convert(None)

            if number > 10**8:
                return pd.to_datetime(
                    number,
                    unit="s",
                    errors="coerce",
                    utc=True
                ).tz_convert(None)

        except (ValueError, TypeError):
            pass

        # Date string
        result = pd.to_datetime(
            text,
            errors="coerce",
            utc=True
        )

        if pd.isna(result):
            return pd.NaT

        return result.tz_convert(None)

    except Exception:
        return pd.NaT


# =========================================================
# NIFTY FUTURES LOOKUP - CORRECTED
# =========================================================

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
            f"Instrument master missing columns: {missing}"
        )

    segment = (
        df["segment"]
        .astype(str)
        .str.strip()
        .str.upper()
    )

    instrument_type = (
        df["instrument_type"]
        .astype(str)
        .str.strip()
        .str.upper()
    )

    symbol = (
        df["trading_symbol"]
        .astype(str)
        .str.strip()
        .str.upper()
    )

    # First filter futures in NSE_FO
    base_mask = (
        (segment == "NSE_FO") &
        (instrument_type == "FUT")
    )

    # Prefer exact underlying symbol
    if "underlying_symbol" in df.columns:

        underlying = (
            df["underlying_symbol"]
            .astype(str)
            .str.strip()
            .str.upper()
        )

        exact_mask = (
            base_mask &
            (underlying == "NIFTY")
        )

        if exact_mask.any():
            base_mask = exact_mask
        else:
            base_mask = (
                base_mask &
                symbol.str.startswith("NIFTY")
            )

    else:

        base_mask = (
            base_mask &
            symbol.str.startswith("NIFTY")
        )

    futures = df[base_mask].copy()

    if futures.empty:

        raise ValueError(
            "NIFTY Futures not found. "
            "Check instrument master segment and instrument_type."
        )

    # Parse expiry dates
    futures["expiry_date"] = (
        futures["expiry"].apply(parse_expiry)
    )

    futures = futures[
        futures["expiry_date"].notna()
    ].copy()

    if futures.empty:

        sample = df.loc[
            base_mask,
            ["trading_symbol", "expiry"]
        ].head(10)

        raise ValueError(
            "NIFTY Futures found, but expiry conversion failed. "
            "Raw expiry examples: "
            + sample.to_dict("records").__str__()
        )

    # Compare date only, not time
    today = pd.Timestamp.now().normalize()

    futures["expiry_day"] = (
        futures["expiry_date"].dt.normalize()
    )

    upcoming = futures[
        futures["expiry_day"] >= today
    ].copy()

    if upcoming.empty:

        sample = futures[
            ["trading_symbol", "expiry", "expiry_date"]
        ].head(10)

        raise ValueError(
            "NIFTY Futures found, but no upcoming expiry. "
            "Check raw and converted expiry values: "
            + sample.to_dict("records").__str__()
        )

    upcoming = upcoming.sort_values(
        "expiry_date"
    )

    return upcoming


# =========================================================
# OBJECT TO DICTIONARY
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


# =========================================================
# RECURSIVE FIELD FINDER
# =========================================================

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


# =========================================================
# DEPTH FINDER
# =========================================================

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
            find_value(
                item,
                ["bidP", "bidPrice", "bid_price"]
            )
        )

        bid_qty = safe_int(
            find_value(
                item,
                ["bidQ", "bidQty", "bid_quantity"]
            )
        )

        ask_price = safe_float(
            find_value(
                item,
                ["askP", "askPrice", "ask_price"]
            )
        )

        ask_qty = safe_int(
            find_value(
                item,
                ["askQ", "askQty", "ask_quantity"]
            )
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
# LIVE MARKET UPDATE
# =========================================================

def update_market(message):

    try:

        payload = object_to_dict(message)

        if not isinstance(payload, dict):
            return

        ltp = safe_float(
            find_value(
                payload,
                ["ltp", "lastPrice"]
            )
        )

        ltq = safe_int(
            find_value(
                payload,
                ["ltq", "lastTradedQty"]
            )
        )

        bids, asks = extract_depth(payload)

        with market.lock:

            previous = market.ltp

            if ltp > 0:

                market.previous_ltp = previous
                market.ltp = ltp

            market.ltq = ltq

            now = datetime.now()

            # Trade classification estimate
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

            # Current order-book snapshots
            current_bids = {
                x["price"]: x["qty"]
                for x in bids
            }

            current_asks = {
                x["price"]: x["qty"]
                for x in asks
            }

            # Bid-side liquidity changes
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

            # Ask-side liquidity changes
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
# UPSTOX WEBSOCKET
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

            def on_open(*args):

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
# SIDEBAR CONNECTION SETTINGS
# =========================================================

with st.sidebar:

    st.title("CONNECTION SETTINGS")

    access_token = st.text_input(
        "Upstox Access Token",
        type="password"
    )

    st.caption(
        "Never publish your access token in GitHub."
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

    st.write("Exchange: NSE_FO")
    st.write("Instrument: NIFTY FUTURES")
    st.write("Feed mode: FULL")


# =========================================================
# DISCONNECT
# =========================================================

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
   
