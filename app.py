
import streamlit as st
import upstox_client
import pandas as pd
import plotly.graph_objects as go
import threading
import json
from datetime import datetime
from zoneinfo import ZoneInfo
from collections import deque
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import Message
from streamlit_autorefresh import st_autorefresh

# ==========================================================
# CONFIGURATION
# ==========================================================

st.set_page_config(
    page_title="NIFTY BLOOMBERG TERMINAL",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed"
)

IST = ZoneInfo("Asia/Kolkata")

BG = "#080E14"
PANEL = "#111C27"
PANEL2 = "#172533"
BORDER = "#263747"
TEXT = "#E7EDF5"
MUTED = "#91A6B8"
GREEN = "#16C784"
RED = "#FF5252"
YELLOW = "#FFC107"
BLUE = "#42A5F5"

# ==========================================================
# MOBILE CSS
# ==========================================================

st.markdown("""
<style>
.stApp {
    background: #080E14;
    color: #E7EDF5;
}

header[data-testid="stHeader"] {
    background: #080E14;
    height: 2rem;
}

.block-container {
    padding: 0.35rem 0.45rem 0.5rem 0.45rem;
    max-width: 100%;
}

section[data-testid="stSidebar"] {
    background: #111C27;
}

h1, h2, h3, h4, p, label {
    color: #E7EDF5;
}

h1 {
    font-size: 1.15rem !important;
}

h2 {
    font-size: 1rem !important;
}

h3 {
    font-size: 0.88rem !important;
}

h4 {
    font-size: 0.78rem !important;
}

div[data-testid="stVerticalBlock"] {
    gap: 0.30rem;
}

div[data-testid="stMetric"] {
    background: #111C27;
    border: 1px solid #263747;
    border-radius: 5px;
    padding: 5px 7px;
}

div[data-testid="stMetricLabel"] {
    color: #91A6B8;
    font-size: 0.67rem;
}

div[data-testid="stMetricValue"] {
    color: #E7EDF5;
    font-size: 1.05rem;
}

.stTabs [data-baseweb="tab-list"] {
    background: #111C27;
    border-radius: 5px;
    gap: 2px;
}

.stTabs [data-baseweb="tab"] {
    color: #91A6B8;
    font-size: 0.76rem;
    padding: 7px 9px;
}

.stTabs [aria-selected="true"] {
    color: #16C784 !important;
}

.stDataFrame {
    border: 1px solid #263747;
}

hr {
    border-color: #263747;
    margin: 0.35rem 0;
}

div[data-testid="stAlert"] {
    padding: 0.35rem;
}

[data-testid="stPlotlyChart"] {
    padding: 0 !important;
}

@media (max-width: 600px) {
    .block-container {
        padding: 0.25rem 0.30rem 0.35rem 0.30rem;
    }

    div[data-testid="stMetricValue"] {
        font-size: 0.92rem;
    }

    div[data-testid="stMetricLabel"] {
        font-size: 0.60rem;
    }

    .stTabs [data-baseweb="tab"] {
        font-size: 0.68rem;
        padding: 6px 5px;
    }
}
</style>
""", unsafe_allow_html=True)

# ==========================================================
# SIDEBAR SETTINGS
# ==========================================================

with st.sidebar:

    st.title("TERMINAL SETTINGS")

    instrument_key = st.text_input(
        "NIFTY FUTURES Instrument Key",
        placeholder="NSE_FO|your_instrument_key"
    )

    tick_size = st.number_input(
        "Price Tick Size",
        min_value=0.01,
        value=0.05,
        step=0.05
    )

    refresh_ms = st.select_slider(
        "Dashboard Refresh",
        options=[1000, 1500, 2000, 3000],
        value=1000
    )

    st.caption("Upstox Standard API | 5-level DOM")
    st.caption("Use the current expiry NIFTY Futures key.")

# ==========================================================
# ACCESS TOKEN
# ==========================================================

try:
    ACCESS_TOKEN = st.secrets["UPSTOX_ACCESS_TOKEN"]
except Exception:
    st.error(
        "UPSTOX_ACCESS_TOKEN missing. "
        "Add your token in Streamlit Secrets."
    )
    st.stop()

if not instrument_key.strip():
    st.warning(
        "Open Terminal Settings and enter your "
        "current NIFTY Futures instrument key."
    )
    st.stop()

# ==========================================================
# DATA HELPERS
# ==========================================================

def to_dict(message):

    if isinstance(message, dict):
        return message

    if isinstance(message, Message):
        return MessageToDict(
            message,
            preserving_proto_field_name=False
        )

    if hasattr(message, "to_dict"):
        return message.to_dict()

    if isinstance(message, bytes):
        try:
            return json.loads(message.decode("utf-8"))
        except Exception:
            return {}

    if isinstance(message, str):
        try:
            return json.loads(message)
        except Exception:
            return {}

    return {}


def get_value(data, *names, default=None):

    if not isinstance(data, dict):
        return default

    for name in names:
        if name in data:
            return data[name]

    return default


def get_number(data, *names, default=0):

    value = get_value(data, *names, default=default)

    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def get_feed(data, key):

    feeds = get_value(data, "feeds", default={})

    if not isinstance(feeds, dict):
        return {}

    if key in feeds:
        return feeds[key]

    if len(feeds) == 1:
        return next(iter(feeds.values()))

    return {}


def parse_market_time(value):

    try:
        numeric = float(value)

        if numeric > 0:
            # Upstox LTT is normally Unix milliseconds.
            # Handle seconds as well.
            if numeric > 10**12:
                numeric /= 1000

            return datetime.fromtimestamp(
                numeric,
                tz=IST
            )

    except (TypeError, ValueError, OSError):
        pass

    return datetime.now(IST)


# ==========================================================
# MARKET DATA STORE
# ==========================================================

class MarketStore:

    def __init__(self):

        self.lock = threading.RLock()

        self.snapshot = {}

        self.tape = deque(maxlen=2000)
        self.trades = deque(maxlen=15000)

        self.previous_ltp = None
        self.previous_signature = None

        self.previous_book = {
            "buy": {},
            "sell": {}
        }

        self.executed = {
            "buy": 0,
            "sell": 0,
            "neutral": 0
        }

        self.liquidity = {
            "buy_added": 0,
            "sell_added": 0,
            "buy_pulled": 0,
            "sell_pulled": 0
        }

        self.status = "CONNECTING"
        self.error = ""
        self.streamer = None

    # ------------------------------------------------------
    # PARSE ORDER BOOK
    # ------------------------------------------------------

    def parse_depth(self, feed):

        full = get_value(
            feed,
            "fullFeed",
            "full_feed",
            default={}
        )

        market = get_value(
            full,
            "marketFF",
            "market_ff",
            default={}
        )

        level = get_value(
            market,
            "marketLevel",
            "market_level",
            default={}
        )

        quotes = get_value(
            level,
            "bidAskQuote",
            "bid_ask_quote",
            default=[]
        )

        bids = []
        asks = []

        for quote in quotes or []:

            bp = get_number(
                quote, "bidP", "bid_p"
            )

            bq = get_number(
                quote, "bidQ", "bid_q"
            )

            ap = get_number(
                quote, "askP", "ask_p"
            )

            aq = get_number(
                quote, "askQ", "ask_q"
            )

            if bp > 0:
                bids.append({
                    "price": bp,
                    "quantity": bq
                })

            if ap > 0:
                asks.append({
                    "price": ap,
                    "quantity": aq
                })

        # Alternate depth format

        if not bids and not asks:

            depth = get_value(
                feed, "depth", default={}
            )

            for item in get_value(
                depth, "buy", default=[]
            ) or []:

                bids.append({
                    "price": get_number(item, "price"),
                    "quantity": get_number(item, "quantity")
                })

            for item in get_value(
                depth, "sell", default=[]
            ) or []:

                asks.append({
                    "price": get_number(item, "price"),
                    "quantity": get_number(item, "quantity")
                })

        bids = sorted(
            bids,
            key=lambda x: x["price"],
            reverse=True
        )[:5]

        asks = sorted(
            asks,
            key=lambda x: x["price"]
        )[:5]

        return bids, asks

    # ------------------------------------------------------
    # LIQUIDITY CHANGE ESTIMATES
    # ------------------------------------------------------

    def update_liquidity(
        self,
        bids,
        asks,
        trade_price,
        trade_qty,
        side
    ):

        current = {
            "buy": {
                x["price"]: x["quantity"]
                for x in bids
            },
            "sell": {
                x["price"]: x["quantity"]
                for x in asks
            }
        }

        executions = {
            "buy": trade_qty if side == "sell" else 0,
            "sell": trade_qty if side == "buy" else 0
        }

        for book_side in ["buy", "sell"]:

            previous = self.previous_book[book_side]
            now = current[book_side]

            if not previous:
                continue

            for price in set(previous) | set(now):

                old_qty = previous.get(price, 0)
                new_qty = now.get(price, 0)

                executed_here = (
                    executions[book_side]
                    if abs(price - trade_price) < 0.00001
                    else 0
                )

                added = max(
                    0,
                    new_qty - old_qty + executed_here
                )

                pulled = max(
                    0,
                    old_qty - new_qty - executed_here
                )

                if book_side == "buy":

                    self.liquidity["buy_added"] += added
                    self.liquidity["buy_pulled"] += pulled

                else:

                    self.liquidity["sell_added"] += added
                    self.liquidity["sell_pulled"] += pulled

        self.previous_book = current

    # ------------------------------------------------------
    # INGEST LIVE FEED
    # ------------------------------------------------------

    def ingest(self, message, key):

        data = to_dict(message)

        feed = get_feed(data, key)

        if not feed:
            return

        full = get_value(
            feed, "fullFeed", "full_feed", default={}
        )

        market = get_value(
            full, "marketFF", "market_ff", default={}
        )

        ltpc = get_value(
            market, "ltpc", default={}
        )

        if not ltpc:
            ltpc = get_value(
                feed, "ltpc", default={}
            )

        ltp = get_number(ltpc, "ltp")

        ltq = get_number(ltpc, "ltq")

        ltt = get_value(ltpc, "ltt", default="")

        if ltp <= 0:
            return

        bids, asks = self.parse_depth(feed)

        best_bid = bids[0]["price"] if bids else 0
        best_ask = asks[0]["price"] if asks else 0

        # Estimated aggressor side

        side = "neutral"

        if best_ask > 0 and ltp >= best_ask:
            side = "buy"

        elif best_bid > 0 and ltp <= best_bid:
            side = "sell"

        elif self.previous_ltp is not None:

            if ltp > self.previous_ltp:
                side = "buy"

            elif ltp < self.previous_ltp:
                side = "sell"

        signature = (str(ltt), ltp, ltq)

        with self.lock:

            new_trade = (
                ltq > 0
                and signature != self.previous_signature
            )

            trade_time = parse_market_time(ltt)

            # Only process a unique observed LTPC update once.

            if new_trade:

                trade = {
                    "time": trade_time,
                    "price": ltp,
                    "quantity": ltq,
                    "side": side
                }

                self.tape.appendleft(trade)
                self.trades.append(trade)

                self.executed[side] += ltq

                self.previous_signature = signature

            # Do not repeatedly subtract the same LTQ
            # from liquidity on every WebSocket update.

            book_trade_qty = ltq if new_trade else 0

            self.update_liquidity(
                bids,
                asks,
                ltp,
                book_trade_qty,
                side
            )

            self.previous_ltp = ltp

            self.snapshot = {
                "ltp": ltp,
                "ltq": ltq,
                "ltt": str(ltt),
                "bids": bids,
                "asks": asks,
                "volume": get_number(market, "vtt"),
                "timestamp": datetime.now(IST)
            }

            self.status = "CONNECTED"


# ==========================================================
# UPSTOX WEBSOCKET
# ==========================================================

@st.cache_resource
def start_market_feed(token, key):

    store = MarketStore()

    try:

        configuration = upstox_client.Configuration()
        configuration.access_token = token

        api_client = upstox_client.ApiClient(
            configuration
        )

        streamer = upstox_client.MarketDataStreamerV3(
            api_client,
            [key],
            "full"
        )

        store.streamer = streamer

        def on_message(message):

            try:
                store.ingest(message, key)

            except Exception as error:
                with store.lock:
                    store.error = str(error)

        def on_error(error):

            with store.lock:
                store.status = "ERROR"
                store.error = str(error)

        def on_open():

            with store.lock:
                store.status = "CONNECTED"
                store.error = ""

        def on_close(*args):

            with store.lock:
                store.status = "DISCONNECTED"

        streamer.on("message", on_message)
        streamer.on("error", on_error)
        streamer.on("open", on_open)
        streamer.on("close", on_close)

        def run():

            try:
                streamer.connect()

            except Exception as error:

                with store.lock:
                    store.status = "ERROR"
                    store.error = str(error)

        thread = threading.Thread(
            target=run,
            daemon=True
        )

        thread.start()

        return store

    except Exception as error:

        store.status = "ERROR"
        store.error = str(error)

        return store


store = start_market_feed(
    ACCESS_TOKEN,
    instrument_key.strip()
)

# ==========================================================
# AUTO REFRESH
# ==========================================================

st_autorefresh(
    interval=refresh_ms,
    key="nifty_mobile_refresh"
)

with store.lock:

    snapshot = dict(store.snapshot)

    tape_data = list(store.tape)
    trades_data = list(store.trades)

    executed = dict(store.executed)
    liquidity = dict(store.liquidity)

    feed_status = store.status
    feed_error = store.error

# ==========================================================
# HEADER
# ==========================================================

head1, head2 = st.columns([3, 1])

with head1:
    st.markdown("### NIFTY FUTURES | BLOOMBERG")

with head2:

    if feed_status == "CONNECTED":
        st.markdown(
            '<p style="color:#16C784;font-size:12px;'
            'text-align:right;">● LIVE</p>',
            unsafe_allow_html=True
        )

    elif feed_status == "ERROR":
        st.markdown(
            '<p style="color:#FF5252;font-size:12px;'
            'text-align:right;">● ERROR</p>',
            unsafe_allow_html=True
        )

    else:
        st.markdown(
            '<p style="color:#FFC107;font-size:12px;'
            'text-align:right;">● CONNECTING</p>',
            unsafe_allow_html=True
        )

if feed_error:
    st.error(feed_error)

st.caption("UPSTOX STANDARD API | 5 LEVEL MARKET DEPTH")

# ==========================================================
# COMMON MARKET DATA
# ==========================================================

ltp = snapshot.get("ltp", 0)

bids = snapshot.get("bids", [])
asks = snapshot.get("asks", [])

best_bid = bids[0]["price"] if bids else 0
best_ask = asks[0]["price"] if asks else 0

total_bid = sum(x["quantity"] for x in bids)
total_ask = sum(x["quantity"] for x in asks)

buy_volume = executed["buy"]
sell_volume = executed["sell"]

delta = buy_volume - sell_volume

total_executed = buy_volume + sell_volume

if total_executed > 0:

    buy_pct = buy_volume / total_executed * 100
    sell_pct = sell_volume / total_executed * 100

else:

    buy_pct = 0
    sell_pct = 0

# ==========================================================
# TABS
# ==========================================================

tab_market, tab_tape, tab_footprint = st.tabs([
    "📊 MARKET",
    "📋 TAPE",
    "🔥 FOOTPRINT"
])

# ==========================================================
# TAB 1: MARKET + DOM
# ==========================================================

with tab_market:

    st.markdown("#### MARKET OVERVIEW")

    c1, c2, c3 = st.columns(3)

    c1.metric(
        "FUTURES LTP",
        f"{ltp:,.2f}" if ltp else "--"
    )

    c2.metric(
        "BEST BID",
        f"{best_bid:,.2f}" if best_bid else "--"
    )

    c3.metric(
        "BEST ASK",
        f"{best_ask:,.2f}" if best_ask else "--"
    )

    c4, c5, c6 = st.columns(3)

    c4.metric("BID DEPTH", f"{total_bid:,.0f}")
    c5.metric("ASK DEPTH", f"{total_ask:,.0f}")
    c6.metric("EST. DELTA", f"{delta:+,.0f}")

    st.divider()

    st.markdown("#### MARKET DEPTH | 5 LEVEL DOM")

    dom_left, dom_right = st.columns(2)

    # ------------------------------------------------------
    # ASK DOM
    # ------------------------------------------------------

    with dom_left:

        st.markdown(
            '<p style="color:#FF5252;font-weight:bold;'
            'font-size:13px;">ASK / SELL</p>',
            unsafe_allow_html=True
        )

        ask_html = """
        <div style="background:#111C27;padding:6px;
        border:1px solid #263747;border-radius:5px;
        font-size:11px;">
        <div style="display:flex;justify-content:space-between;
        color:#91A6B8;border-bottom:1px solid #263747;
        padding-bottom:5px;">
        <span>PRICE</span><span>QTY</span></div>
        """

        for item in reversed(asks):

            ask_html += f"""
            <div style="display:flex;justify-content:space-between;
            padding:5px 1px;border-bottom:1px solid #263747;">
            <span style="color:#FF5252;font-weight:bold;">
            {item['price']:,.2f}</span>
            <span style="color:#FFFFFF;">
            {item['quantity']:,.0f}</span></div>
            """

        ask_html += "</div>"

        st.markdown(
            ask_html,
            unsafe_allow_html=True
        )

    # ------------------------------------------------------
    # BID DOM
    # ------------------------------------------------------

    with dom_right:

        st.markdown(
            '<p style="color:#16C
