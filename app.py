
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
            '<p style="color:#16C784;font-weight:bold;'
            'font-size:13px;">BID / BUY</p>',
            unsafe_allow_html=True
        )

        bid_html = """
        <div style="background:#111C27;padding:6px;
        border:1px solid #263747;border-radius:5px;
        font-size:11px;">
        <div style="display:flex;justify-content:space-between;
        color:#91A6B8;border-bottom:1px solid #263747;
        padding-bottom:5px;">
        <span>PRICE</span><span>QTY</span></div>
        """

        for item in bids:

            bid_html += f"""
            <div style="display:flex;justify-content:space-between;
            padding:5px 1px;border-bottom:1px solid #263747;">
            <span style="color:#16C784;font-weight:bold;">
            {item['price']:,.2f}</span>
            <span style="color:#FFFFFF;">
            {item['quantity']:,.0f}</span></div>
            """

        bid_html += "</div>"

        st.markdown(
            bid_html,
            unsafe_allow_html=True
        )

    st.caption(
        "DOM quantities are resting liquidity snapshots. "
        "They are not individual order IDs."
    )

    st.divider()

    # ------------------------------------------------------
    # LIQUIDITY MONITOR
    # ------------------------------------------------------

    st.markdown("#### LIQUIDITY MONITOR")

    a1, a2 = st.columns(2)

    a1.metric(
        "EXECUTED BUY EST.",
        f"{buy_volume:,.0f}",
        delta=f"{buy_pct:.1f}%"
    )

    a2.metric(
        "EXECUTED SELL EST.",
        f"{sell_volume:,.0f}",
        delta=f"{sell_pct:.1f}%"
    )

    a3, a4 = st.columns(2)

    a3.metric(
        "ASK ADDED",
        f"{liquidity['sell_added']:,.0f}"
    )

    a4.metric(
        "BID ADDED",
        f"{liquidity['buy_added']:,.0f}"
    )

    a5, a6 = st.columns(2)

    a5.metric(
        "ASK PULLING EST.",
        f"{liquidity['sell_pulled']:,.0f}"
    )

    a6.metric(
        "BID PULLING EST.",
        f"{liquidity['buy_pulled']:,.0f}"
    )

    st.markdown("#### BUY / SELL PRESSURE")

    pressure_fig = go.Figure()

    pressure_fig.add_trace(
        go.Bar(
            x=[buy_pct],
            y=["BUY"],
            orientation="h",
            marker_color=GREEN,
            text=[f"{buy_pct:.1f}%"],
            textposition="inside"
        )
    )

    pressure_fig.add_trace(
        go.Bar(
            x=[sell_pct],
            y=["SELL"],
            orientation="h",
            marker_color=RED,
            text=[f"{sell_pct:.1f}%"],
            textposition="inside"
        )
    )

    pressure_fig.update_layout(
        barmode="stack",
        height=115,
        paper_bgcolor=BG,
        plot_bgcolor=BG,
        font_color=TEXT,
        margin=dict(l=0, r=0, t=3, b=3),
        showlegend=False,
        xaxis=dict(
            range=[0, 100],
            visible=False
        ),
        yaxis=dict(
            tickfont=dict(size=10)
        )
    )

    st.plotly_chart(
        pressure_fig,
        use_container_width=True,
        config={"displayModeBar": False}
    )

    st.caption(
        "All execution-side and liquidity change figures are "
        "estimates from available feed updates."
    )

# ==========================================================
# TAB 2: TIME AND SALES
# ==========================================================

with tab_tape:

    st.markdown("#### TIME & SALES")

    st.caption(
        "Latest observed LTPC updates | Estimated aggressor side"
    )

    if tape_data:

        tape_df = pd.DataFrame(tape_data)

        tape_df["Time"] = tape_df["time"].apply(
            lambda x: x.strftime("%H:%M:%S")
        )

        tape_df["Price"] = tape_df["price"].map(
            lambda x: f"{x:,.2f}"
        )

        tape_df["Quantity"] = tape_df["quantity"].map(
            lambda x: f"{x:,.0f}"
        )

        tape_df["Side"] = tape_df["side"].str.upper()

        tape_df = tape_df[
            ["Time", "Price", "Quantity", "Side"]
        ].head(40)

        st.dataframe(
            tape_df,
            hide_index=True,
            use_container_width=True,
            height=430,
            column_config={
                "Time": st.column_config.TextColumn(
                    width="small"
                ),
                "Price": st.column_config.TextColumn(
                    width="small"
                ),
                "Quantity": st.column_config.TextColumn(
                    width="small"
                ),
                "Side": st.column_config.TextColumn(
                    width="small"
                )
            }
        )

    else:

        st.info("Waiting for live trade updates.")

    st.divider()

    st.markdown("#### EXECUTION SUMMARY")

    t1, t2 = st.columns(2)

    t1.metric(
        "BUY ESTIMATE",
        f"{buy_volume:,.0f}"
    )

    t2.metric(
        "SELL ESTIMATE",
        f"{sell_volume:,.0f}"
    )

    t3, t4 = st.columns(2)

    t3.metric(
        "NET DELTA",
        f"{delta:+,.0f}"
    )

    t4.metric(
        "TOTAL OBSERVED",
        f"{total_executed:,.0f}"
    )

# ==========================================================
# TAB 3: 3-MINUTE FOOTPRINT
# ==========================================================

with tab_footprint:

    st.markdown("#### 3-MINUTE FOOTPRINT")

    st.caption(
        "Price-level buy volume × sell volume | "
        "Built from observed LTPC updates"
    )

    if trades_data:

        trades_df = pd.DataFrame(trades_data)

        trades_df["time"] = pd.to_datetime(
            trades_df["time"]
        )

        trades_df["bar"] = (
            trades_df["time"].dt.floor("3min")
        )

        trades_df["price_level"] = (
            (trades_df["price"] / tick_size).round()
            * tick_size
        ).round(2)

        trades_df["buy_volume"] = (
            trades_df["quantity"].where(
                trades_df["side"] == "buy", 0
            )
        )

        trades_df["sell_volume"] = (
            trades_df["quantity"].where(
                trades_df["side"] == "sell", 0
            )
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

        # Last 10 three-minute bars

        last_bars = sorted(
            footprint["bar"].unique()
        )[-10:]

        footprint = footprint[
            footprint["bar"].isin(last_bars)
        ]

        # Keep price levels around current LTP

        price_levels = sorted(
            footprint["price_level"].unique()
        )

        if ltp > 0 and len(price_levels) > 20:

            price_levels = sorted(
                price_levels,
                key=lambda p: abs(p - ltp)
            )[:20]

        price_levels = sorted(price_levels)

        footprint = footprint[
            footprint["price_level"].isin(price_levels)
        ]

        # Pivot delta

        delta_matrix = footprint.pivot_table(
            index="price_level",
            columns="bar",
            values="Delta",
            aggfunc="sum",
            fill_value=0
        )

        buy_matrix = footprint.pivot_table(
            index="price_level",
            columns="bar",
            values="Buy",
            aggfunc="sum",
            fill_value=0
        )

        sell_matrix = footprint.pivot_table(
            index="price_level",
            columns="bar",
            values="Sell",
            aggfunc="sum",
            fill_value=0
        )

        delta_matrix = delta_matrix.reindex(
            index=price_levels,
            columns=last_bars,
            fill_value=0
        )

        buy_matrix = buy_matrix.reindex(
            index=price_levels,
            columns=last_bars,
            fill_value=0
        )

        sell_matrix = sell_matrix.reindex(
            index=price_levels,
            columns=last_bars,
            fill_value=0
        )

        x_labels = [
            pd.Timestamp(x).strftime("%H:%M")
            for x in delta_matrix.columns
        ]

        y_labels = [
            f"{x:,.2f}"
            for x in delta_matrix.index
        ]

        hover_text = []

        for i, price in enumerate(delta_matrix.index):

            row = []

            for j, bar in enumerate(delta_matrix.columns):

                b = buy_matrix.iloc[i, j]
                s = sell_matrix.iloc[i, j]
                d = delta_matrix.iloc[i, j]

                row.append(
                    f"Price: {price:,.2f}<br>"
                    f"Buy: {b:,.0f}<br>"
                    f"Sell: {s:,.0f}<br>"
                    f"Delta: {d:+,.0f}"
                )

            hover_text.append(row)

        footprint_fig = go.Figure(
            data=go.Heatmap(
                z=delta_matrix.values,
                x=x_labels,
                y=y_labels,
                text=hover_text,
                hovertemplate="%{text}<extra></extra>",
                colorscale=[
                    [0.0, "#B71C1C"],
                    [0.45, "#54232B"],
                    [0.5, "#182432"],
                    [0.55, "#145B43"],
                    [1.0, "#00C781"]
                ],
                zmid=0,
                colorbar=dict(
                    title="DELTA",
                    tickfont=dict(color=TEXT, size=9),
                    titlefont=dict(color=TEXT, size=9)
                )
            )
        )

        footprint_fig.update_layout(
            height=430,
            paper_bgcolor=BG,
            plot_bgcolor=BG,
            font_color=TEXT,
            margin=dict(l=45, r=10, t=10, b=35),
            xaxis=dict(
                title="3-MINUTE BAR",
                tickfont=dict(size=9),
                gridcolor=BORDER
            ),
            yaxis=dict(
                title="PRICE",
                tickfont=dict(size=9),
                gridcolor=BORDER
            )
        )

        st.plotly_chart(
            footprint_fig,
            use_container_width=True,
            config={"displayModeBar": False}
        )

        st.caption(
            "Green = positive estimated delta | "
            "Red = negative estimated delta"
        )

        # Detailed footprint table

        st.markdown("#### FOOTPRINT NUMBERS")

        display_fp = footprint.copy()

        display_fp["Time"] = display_fp["bar"].apply(
            lambda x: x.strftime("%H:%M")
        )

        display_fp["Price"] = display_fp[
            "price_level"
        ].map(lambda x: f"{x:,.2f}")

        display_fp["Buy"] = display_fp["Buy"].map(
            lambda x: f"{x:,.0f}"
        )

        display_fp["Sell"] = display_fp["Sell"].map(
            lambda x: f"{x:,.0f}"
        )

        display_fp["Delta"] = display_fp["Delta"].map(
            lambda x: f"{x:+,.0f}"
        )

        display_fp = display_fp[
            ["Time", "Price", "Buy", "Sell", "Delta"]
        ].sort_values(
            ["Time", "Price"],
            ascending=[False, False]
        )

        st.dataframe(
            display_fp.head(40),
            hide_index=True,
            use_container_width=True,
            height=280
        )

    else:

        st.info(
            "Footprint will appear after live LTPC updates arrive."
        )

    st.caption(
        "This is an estimated footprint, not a complete "
        "exchange trade-by-trade footprint."
    )

# ==========================================================
# FOOTER
# ==========================================================

st.divider()

st.markdown(
    """
    <div style="text-align:center;color:#71869A;
    font-size:10px;padding:3px;">
    NIFTY ORDER FLOW TERMINAL |
    UPSTOX STANDARD API |
    DECISION SUPPORT ONLY
    </div>
    """,
    unsafe_allow_html=True
)
