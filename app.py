
import streamlit as st
import upstox_client
import pandas as pd
import plotly.graph_objects as go
import threading
import time
import json
from datetime import datetime
from collections import deque, defaultdict
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import Message
from streamlit_autorefresh import st_autorefresh

# ==========================================================
# PAGE CONFIGURATION
# ==========================================================

st.set_page_config(
    page_title="NIFTY BLOOMBERG TERMINAL",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed"
)

st.markdown("""
<style>
.stApp {
    background-color: #080E14;
    color: #DCE6EF;
}
header[data-testid="stHeader"] {
    background: #080E14;
}
.block-container {
    padding: 0.7rem 1rem 0.5rem 1rem;
    max-width: 100%;
}
section[data-testid="stSidebar"] {
    background: #111B26;
}
div[data-testid="stMetric"] {
    background: #111C27;
    border: 1px solid #263747;
    padding: 8px;
    border-radius: 5px;
}
div[data-testid="stMetricValue"] {
    color: #E7EDF5;
    font-size: 22px;
}
div[data-testid="stMetricLabel"] {
    color: #91A6B8;
}
h1, h2, h3 {
    color: #E7EDF5 !important;
}
.stDataFrame {
    border: 1px solid #263747;
}
div[data-testid="stVerticalBlock"] {
    gap: 0.45rem;
}
hr {
    border-color: #293947;
}
</style>
""", unsafe_allow_html=True)

# ==========================================================
# SETTINGS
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

    st.caption("Standard Upstox API: 5-level DOM")
    st.caption("Use your actual current NIFTY Futures contract key.")

# ==========================================================
# TOKEN
# ==========================================================

try:
    ACCESS_TOKEN = st.secrets["UPSTOX_ACCESS_TOKEN"]
except Exception:
    st.error(
        "UPSTOX_ACCESS_TOKEN missing. "
        "Add it in Streamlit App Settings → Secrets."
    )
    st.stop()

if not instrument_key.strip():
    st.warning(
        "Enter your current NIFTY Futures instrument key "
        "in the sidebar."
    )
    st.stop()

# ==========================================================
# DATA CONVERSION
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
    feeds = data.get("feeds", {})
    if key in feeds:
        return feeds[key]

    if len(feeds) == 1:
        return next(iter(feeds.values()))

    return {}

# ==========================================================
# MARKET DATA ENGINE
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

        self.initial_book = {
            "buy": {},
            "sell": {}
        }

        self.liquidity = {
            "buy_added": 0,
            "sell_added": 0,
            "buy_pulled": 0,
            "sell_pulled": 0
        }

        self.executed = {
            "buy": 0,
            "sell": 0,
            "neutral": 0
        }

        self.status = "CONNECTING"
        self.error = ""
        self.streamer = None

    def parse_depth(self, feed):

        market_ff = get_value(
            feed, "fullFeed", "full_feed", default={}
        )

        market_ff = get_value(
            market_ff,
            "marketFF",
            "market_ff",
            default={}
        )

        market_level = get_value(
            market_ff,
            "marketLevel",
            "market_level",
            default={}
        )

        quotes = get_value(
            market_level,
            "bidAskQuote",
            "bid_ask_quote",
            default=[]
        )

        bids = []
        asks = []

        for q in quotes or []:

            bid_price = get_number(q, "bidP", "bid_p")
            bid_qty = get_number(q, "bidQ", "bid_q")

            ask_price = get_number(q, "askP", "ask_p")
            ask_qty = get_number(q, "askQ", "ask_q")

            if bid_price > 0:
                bids.append({
                    "price": bid_price,
                    "quantity": bid_qty
                })

            if ask_price > 0:
                asks.append({
                    "price": ask_price,
                    "quantity": ask_qty
                })

        # Fallback for alternate payload layouts
        if not bids and not asks:
            depth = get_value(feed, "depth", default={})

            for q in get_value(depth, "buy", default=[]) or []:
                bids.append({
                    "price": get_number(q, "price"),
                    "quantity": get_number(q, "quantity")
                })

            for q in get_value(depth, "sell", default=[]) or []:
                asks.append({
                    "price": get_number(q, "price"),
                    "quantity": get_number(q, "quantity")
                })

        bids = sorted(bids, key=lambda x: x["price"], reverse=True)[:5]
        asks = sorted(asks, key=lambda x: x["price"])[:5]

        return bids, asks

    def update_liquidity(self, bids, asks, trade_price, trade_qty, side):

        current = {
            "buy": {
                x["price"]: x["quantity"] for x in bids
            },
            "sell": {
                x["price"]: x["quantity"] for x in asks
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
                for price, qty in now.items():
                    self.initial_book[book_side].setdefault(price, qty)
                continue

            for price in set(previous) | set(now):

                old_qty = previous.get(price, 0)
                new_qty = now.get(price, 0)

                executed_here = (
                    executions[book_side]
                    if abs(price - trade_price) < 0.00001
                    else 0
                )

                # Positive change after estimated execution
                added = max(
                    0,
                    new_qty - old_qty + executed_here
                )

                # Quantity removed beyond estimated execution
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

                if new_qty > 0:
                    self.initial_book[book_side].setdefault(
                        price, new_qty
                    )

        self.previous_book = current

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
            ltpc = get_value(feed, "ltpc", default={})

        ltp = get_number(
            ltpc, "ltp", default=0
        )

        ltq = get_number(
            ltpc, "ltq", default=0
        )

        ltt = get_value(
            ltpc, "ltt", default=""
        )

        bids, asks = self.parse_depth(feed)

        if ltp <= 0:
            return

        previous_ltp = self.previous_ltp

        best_bid = bids[0]["price"] if bids else 0
        best_ask = asks[0]["price"] if asks else 0

        side = "neutral"

        if best_ask > 0 and ltp >= best_ask:
            side = "buy"
        elif best_bid > 0 and ltp <= best_bid:
            side = "sell"
        elif previous_ltp is not None:
            if ltp > previous_ltp:
                side = "buy"
            elif ltp < previous_ltp:
                side = "sell"

        signature = (str(ltt), ltp, ltq)

        with self.lock:

            # Add observed last-trade updates to tape.
            # This is not a complete exchange trade-by-trade feed.
            if (
                ltq > 0
                and signature != self.previous_signature
            ):

                timestamp = datetime.now()

                try:
                    numeric_time = float(ltt)
                    if numeric_time > 0:
                        timestamp = datetime.fromtimestamp(
                            numeric_time / 1000
                        )
                except (TypeError, ValueError):
                    pass

                trade = {
                    "time": timestamp,
                    "price": ltp,
                    "quantity": ltq,
                    "side": side
                }

                self.tape.appendleft(trade)
                self.trades.append(trade)

                self.executed[side] += ltq

                self.previous_signature = signature

            self.update_liquidity(
                bids, asks, ltp, ltq, side
            )

            self.previous_ltp = ltp

            self.snapshot = {
                "ltp": ltp,
                "ltq": ltq,
                "ltt": str(ltt),
                "bids": bids,
                "asks": asks,
                "volume": get_number(market, "vtt"),
                "timestamp": datetime.now()
            }

            self.status = "CONNECTED"

# ==========================================================
# WEBSOCKET CONNECTION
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
            except Exception as e:
                store.error = str(e)

        def on_error(error):
            store.status = "ERROR"
            store.error = str(error)

        def on_open():
            store.status = "CONNECTED"

        def on_close(*args):
            store.status = "DISCONNECTED"

        streamer.on("message", on_message)
        streamer.on("error", on_error)
        streamer.on("open", on_open)
        streamer.on("close", on_close)

        def run():
            try:
                streamer.connect()
            except Exception as e:
                store.status = "ERROR"
                store.error = str(e)

        thread = threading.Thread(
            target=run,
            daemon=True
        )
        thread.start()

        return store

    except Exception as e:
        store.status = "ERROR"
        store.error = str(e)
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
    key="terminal_refresh"
)

with store.lock:
    snapshot = dict(store.snapshot)
    tape_data = list(store.tape)
    trades_data = list(store.trades)
    liquidity = dict(store.liquidity)
    executed = dict(store.executed)
    initial_book = {
        side: dict(values)
        for side, values in store.initial_book.items()
    }
    feed_status = store.status
    feed_error = store.error

# ==========================================================
# HEADER
# ==========================================================

h1, h2, h3 = st.columns([2, 1, 1])

with h1:
    st.markdown("## NIFTY FUTURES | ORDER FLOW TERMINAL")

with h2:
    if feed_status == "CONNECTED":
        st.success("● LIVE FEED")
    elif feed_status == "ERROR":
        st.error("● FEED ERROR")
    else:
        st.warning("● CONNECTING")

with h3:
    st.caption(
        "STANDARD API | 5 LEVEL DOM"
    )

if feed_error:
    st.error(feed_error)

st.markdown("---")

# ==========================================================
# MARKET OVERVIEW
# ==========================================================

ltp = snapshot.get("ltp", 0)
bids = snapshot.get("bids", [])
asks = snapshot.get("asks", [])

best_bid = bids[0]["price"] if bids else 0
best_ask = asks[0]["price"] if asks else 0

total_bid = sum(x["quantity"] for x in bids)
total_ask = sum(x["quantity"] for x in asks)

delta = executed["buy"] - executed["sell"]

m1, m2, m3, m4, m5, m6 = st.columns(6)

m1.metric("NIFTY FUTURES LTP", f"{ltp:,.2f}")
m2.metric("BEST BID", f"{best_bid:,.2f}" if best_bid else "--")
m3.metric("BEST ASK", f"{best_ask:,.2f}" if best_ask else "--")
m4.metric("BID DEPTH", f"{total_bid:,.0f}")
m5.metric("ASK DEPTH", f"{total_ask:,.0f}")
m6.metric("EST. DELTA", f"{delta:+,.0f}")

# ==========================================================
# DOM
# ==========================================================

st.markdown("### MARKET DEPTH | DOM")

dom_left, dom_right, dom_analysis = st.columns(
    [1.15, 1.15, 1.1]
)

def depth_frame(levels, side):

    result = []

    for i, item in enumerate(levels):

        result.append({
            "Level": i + 1,
            "Price": item["price"],
            "Quantity": item["quantity"]
        })

    return pd.DataFrame(result)

with dom_left:

    st.markdown("#### ASK / SELL")

    ask_df = depth_frame(asks, "sell")

    if not ask_df.empty:
        ask_df = ask_df.iloc[::-1].reset_index(drop=True)

        st.dataframe(
            ask_df,
            hide_index=True,
            use_container_width=True,
            height=220
        )
    else:
        st.info("Waiting for ask depth")

with dom_right:

    st.markdown("#### BID / BUY")

    bid_df = depth_frame(bids, "buy")

    if not bid_df.empty:

        st.dataframe(
            bid_df,
            hide_index=True,
            use_container_width=True,
            height=220
        )
    else:
        st.info("Waiting for bid depth")

# ==========================================================
# LIQUIDITY ANALYSIS
# ==========================================================

with dom_analysis:

    st.markdown("#### LIQUIDITY MONITOR")

    st.metric(
        "Executed Buy (estimated)",
        f'{executed["buy"]:,.0f}'
    )

    st.metric(
        "Executed Sell (estimated)",
        f'{executed["sell"]:,.0f}'
    )

    st.metric(
        "Ask Added",
        f'{liquidity["sell_added"]:,.0f}'
    )

    st.metric(
        "Bid Added",
        f'{liquidity["buy_added"]:,.0f}'
    )

    st.metric(
        "Ask Pulling Estimate",
        f'{liquidity["sell_pulled"]:,.0f}'
    )

    st.metric(
        "Bid Pulling Estimate",
        f'{liquidity["buy_pulled"]:,.0f}'
    )

st.caption(
    "Liquidity additions and pulling are estimates from observed "
    "depth changes, not confirmed exchange cancellation events."
)

st.markdown("---")

# ==========================================================
# TAPE - BELOW DOM
# ==========================================================

st.markdown("### TIME & SALES | EXECUTION TAPE")

tape_col, pressure_col = st.columns([2, 1])

with tape_col:

    if tape_data:

        tape_df = pd.DataFrame(tape_data)

        tape_df["Time"] = tape_df["time"].dt.strftime(
            "%H:%M:%S"
        )

        tape_df["Side"] = tape_df["side"].str.upper()

        tape_df = tape_df[
            ["Time", "price", "quantity", "Side"]
        ]

        tape_df.columns = [
            "Time",
            "Price",
            "Quantity",
            "Estimated Side"
        ]

        st.dataframe(
            tape_df.head(25),
            hide_index=True,
            use_container_width=True,
            height=260
        )

    else:
        st.info("Waiting for trade updates")

with pressure_col:

    st.markdown("#### MARKET PRESSURE")

    buy = executed["buy"]
    sell = executed["sell"]
    total = buy + sell

    if total > 0:
        buy_pct = buy / total * 100
        sell_pct = sell / total * 100
    else:
        buy_pct = 0
        sell_pct = 0

    st.metric("BUY ESTIMATE", f"{buy_pct:.1f}%")
    st.metric("SELL ESTIMATE", f"{sell_pct:.1f}%")

    fig_pressure = go.Figure(
        go.Bar(
            x=[buy_pct, sell_pct],
            y=["Estimated Buy", "Estimated Sell"],
            orientation="h",
            marker_color=["#16B982", "#EF5350"]
        )
    )

    fig_pressure.update_layout(
        height=180,
        paper_bgcolor="#080E14",
        plot_bgcolor="#080E14",
        font_color="#DCE6EF",
        margin=dict(l=5, r=5, t=5, b=5),
        xaxis=dict(range=[0, 100])
    )

    st.plotly_chart(
        fig_pressure,
        use_container_width=True,
        config={"displayModeBar": False}
    )

st.markdown("---")

# ==========================================================
# 3 MINUTE FOOTPRINT
# ==========================================================

st.markdown("### 3-MINUTE FOOTPRINT CHART")

if trades_data:

    trades_df = pd.DataFrame(trades_data)

    trades_df["time"] = pd.to_datetime(
        trades_df["time"]
    )

    trades_df["bar"] = trades_df["time"].dt.floor("3min")

    trades_df["price_level"] = (
        trades_df["price"] / tick_size
    ).round() * tick_size

    trades_df["buy_volume"] = trades_df.apply(
        lambda r: r["quantity"]
        if r["side"] == "buy" else 0,
        axis=1
    )

    trades_df["sell_volume"] = trades_df.apply(
        lambda r: r["quantity"]
        if r["side"] == "sell" else 0,
        axis=1
    )

    footprint = trades_df.groupby(
        ["bar", "price_level"]
    ).agg(
        Buy=("buy_volume", "sum"),
        Sell=("sell_volume", "sum")
    ).reset_index()

    
footprint["Delta"] = (
    footprint["Buy"] - footprint["Sell"]
)

      
