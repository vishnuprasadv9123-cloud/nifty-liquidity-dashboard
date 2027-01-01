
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
# 1. PAGE CONFIGURATION
# =========================================================

st.set_page_config(
    page_title="NIFTY Futures Mobile Terminal",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed"
)

# =========================================================
# 2. MOBILE-FIRST BLOOMBERG THEME
# =========================================================

st.markdown("""
<style>

.stApp {
    background: #080B12;
    color: #E5E7EB;
}

.block-container {
    max-width: 100%;
    padding: 0.45rem 0.45rem 1rem 0.45rem;
}

h1 {
    color: #FACC15 !important;
    font-size: 19px !important;
}

h2, h3 {
    color: #FACC15 !important;
    font-size: 15px !important;
}

p {
    font-size: 12px;
}

[data-testid="stMetric"] {
    background: #111827;
    border: 1px solid #263449;
    border-radius: 7px;
    padding: 7px 5px;
}

[data-testid="stMetricValue"] {
    color: #FACC15 !important;
    font-size: 16px !important;
}

[data-testid="stMetricLabel"] {
    color: #94A3B8 !important;
    font-size: 10px !important;
}

[data-testid="stHorizontalBlock"] {
    gap: 5px;
}

[data-testid="stDataFrame"] {
    border: 1px solid #263449;
    border-radius: 7px;
}

[data-testid="stTabs"] button {
    font-size: 12px;
}

.stTabs [data-baseweb="tab-list"] {
    gap: 4px;
}

.stTabs [data-baseweb="tab"] {
    background: #111827;
    border-radius: 5px;
    padding: 7px 10px;
}

.stTabs [aria-selected="true"] {
    color: #FACC15 !important;
}

section[data-testid="stSidebar"] {
    background: #0B1220;
}

hr {
    border-color: #263449;
}

@media (max-width: 768px) {

    .block-container {
        padding: 0.3rem 0.25rem 0.8rem 0.25rem;
    }

    h1 {
        font-size: 16px !important;
    }

    h2, h3 {
        font-size: 13px !important;
    }

    [data-testid="stMetric"] {
        padding: 5px 3px;
    }

    [data-testid="stMetricValue"] {
        font-size: 13px !important;
    }

    [data-testid="stMetricLabel"] {
        font-size: 9px !important;
    }

    [data-testid="stHorizontalBlock"] {
        gap: 3px;
    }

    [data-testid="stDataFrame"] {
        font-size: 10px;
    }

    .stTabs [data-baseweb="tab"] {
        padding: 5px 6px;
        font-size: 10px;
    }
}

</style>
""", unsafe_allow_html=True)


# =========================================================
# 3. HEADER
# =========================================================

st.title("NIFTY FUTURES | MOBILE TERMINAL")

st.caption(
    "LIVE DOM  •  TRADE TAPE  •  LIQUIDITY  •  VOLUME PROFILE"
)


# =========================================================
# 4. UPSTOX ACCESS TOKEN
# =========================================================

try:
    TOKEN = st.secrets["UPSTOX_ACCESS_TOKEN"]

except Exception:
    st.error(
        "UPSTOX_ACCESS_TOKEN missing. "
        "Add your token in Streamlit Secrets."
    )
    st.stop()


# =========================================================
# 5. FIND NEAREST NIFTY FUTURES CONTRACT
# =========================================================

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
        raise ValueError("NIFTY Futures contract not found.")

    futures.sort(key=lambda x: int(x["expiry"]))

    return futures[0]


try:

    contract = find_nifty_future()

    INSTRUMENT_KEY = contract["instrument_key"]

    SYMBOL = contract.get(
        "trading_symbol",
        INSTRUMENT_KEY
    )

except Exception as exc:

    st.error(f"Instrument Error: {exc}")
    st.stop()


st.info(f"CONTRACT: {SYMBOL}")


# =========================================================
# 6. SHARED LIVE DATA STORE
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
# 7. UPSTOX MARKET DATA WEBSOCKET
# =========================================================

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

            # -----------------------------
            # LTP
            # -----------------------------

            ltpc = market.get("ltpc", {})

            ltp = float(
                ltpc.get("ltp", 0) or 0
            )

            ltq = int(
                ltpc.get("ltq", 0) or 0
            )

            ltt = str(
                ltpc.get("ltt", "")
            )

            # -----------------------------
            # MARKET DEPTH
            # -----------------------------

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

            # Only retain levels supplied by the feed.
            bids = bids[:5]
            asks = asks[:5]

            # -----------------------------
            # UPDATE SHARED DATA
            # -----------------------------

            with store["lock"]:

                store["feed"] = {

                    "ltp": ltp,
                    "ltq": ltq,
                    "ltt": ltt,

                    "bids": bids,
                    "asks": asks,

                    "volume": market.get("vtt", 0)
                }

                # -------------------------
                # ESTIMATED TRADE DIRECTION
                # -------------------------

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

                        "time": datetime.now().strftime(
                            "%H:%M:%S"
                        ),

                        "price": ltp,
                        "qty": ltq,
                        "side": side
                    })

                    store["trades"] = (
                        store["trades"][-500:]
                    )

                    store["last_trade_id"] = trade_id

                if ltp > 0:
                    store["previous_ltp"] = ltp

                # -------------------------
                # DEPTH SNAPSHOTS
                # -------------------------

                store["snapshots"].append({

                    "time": time.time(),

                    "bids": bids,
                    "asks": asks

                })

                store["snapshots"] = (
                    store["snapshots"][-300:]
                )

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

    streamer = start_streamer(
        INSTRUMENT_KEY,
        TOKEN
    )

except Exception as exc:

    st.error(f"WebSocket Error: {exc}")
    st.stop()


# =========================================================
# 8. READ LIVE DATA
# =========================================================

with store["lock"]:

    data = dict(store["feed"])

    snapshots = list(store["snapshots"])

    trades = list(store["trades"])

    status = store["status"]

    error = store["error"]


if status == "Connected":

    st.success("● LIVE CONNECTION")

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


# =========================================================
# 9. MOBILE TOP METRICS
# =========================================================

st.subheader("MARKET OVERVIEW")

c1, c2 = st.columns(2)

c1.metric(
    "NIFTY FUTURES LTP",
    f"{ltp:,.2f}"
)

c2.metric(
    "LAST TRADED QTY",
    f"{ltq:,}"
)

c3, c4 = st.columns(2)

c3.metric(
    "TOTAL VOLUME",
    f"{volume:,}"
)

c4.metric(
    "DEPTH LEVELS",
    f"{len(bids)} BID × {len(asks)} ASK"
)


# =========================================================
# 10. DOM - MOBILE COMPACT LAYOUT
# =========================================================

st.divider()

st.subheader("LIVE MARKET DEPTH | DOM")

dom_rows = []

# ASK LEVELS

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


# LTP LEVEL

dom_rows.append({

    "ASK": "—",

    "PRICE": f"▶ {ltp:,.2f} LTP",

    "BID": "—"

})


# BID LEVELS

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

        return [
            "background-color: #FACC15;"
            "color: #080B12;"
            "font-weight: 900;"
        ] * len(row)

    if row["BID"] != "":

        return [
            "background-color: #102B50;"
            "color: #60A5FA;"
            "font-weight: 700;"
        ] * len(row)

    return [
        "background-color: #451820;"
        "color: #F87171;"
        "font-weight: 700;"
    ] * len(row)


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

    height=290,

    column_config={

        "ASK": st.column_config.TextColumn(
            "ASK",
            width="small"
        ),

        "PRICE": st.column_config.TextColumn(
            "PRICE",
            width="small"
        ),

        "BID": st.column_config.TextColumn(
            "BID",
            width="small"
        )

    }

)


st.caption(
    "RED = ASK  |  YELLOW = LTP  |  BLUE = BID"
)


# =========================================================
# 11. TRADE TAPE - IMMEDIATELY BELOW DOM
# =========================================================

st.divider()

st.subheader("LIVE TRADE TAPE")

if trades:

    trade_df = pd.DataFrame(trades)

    buy_qty = int(
        trade_df.loc[
            trade_df["side"] == "Buy estimate",
            "qty"
        ].sum()
    )

    sell_qty = int(
        trade_df.loc[
            trade_df["side"] == "Sell estimate",
            "qty"
        ].sum()
    )

    neutral_qty = int(
        trade_df.loc[
            trade_df["side"] == "Neutral",
            "qty"
        ].sum()
    )

    t1, t2 = st.columns(2)

    t1.metric(
        "BUY ESTIMATE",
        f"{buy_qty:,}"
    )

    t2.metric(
        "SELL ESTIMATE",
        f"{sell_qty:,}"
    )

    t3, t4 = st.columns(2)

    t3.metric(
        "NEUTRAL",
        f"{neutral_qty:,}"
    )

    t4.metric(
        "UPDATES",
        len(trade_df)
    )

    tape = trade_df.tail(30).iloc[::-1].copy()

    tape = tape[
        ["time", "price", "qty", "side"]
    ]

    tape.columns = [
        "TIME",
        "PRICE",
        "QTY",
        "DIRECTION"
    ]

    st.dataframe(

        tape,

        use_container_width=True,

        hide_index=True,

        height=280,

        column_config={

            "TIME": st.column_config.TextColumn(
                "TIME",
                width="small"
            ),

            "PRICE": st.column_config.NumberColumn(
                "PRICE",
                format="%.2f",
                width="small"
            ),

            "QTY": st.column_config.NumberColumn(
                "QTY",
                width="small"
            ),

            "DIRECTION": st.column_config.TextColumn(
                "SIDE",
                width="small"
            )

        }

    )

else:

    st.info("Waiting for trade updates...")


st.caption(
    "BUY / SELL are LTP-movement estimates, "
    "not confirmed exchange aggressor-side classifications."
)


# =========================================================
# 12. LIQUIDITY SUMMARY
# =========================================================

st.divider()

st.subheader("LIQUIDITY SUMMARY")

ask_total = sum(
    x["qty"] for x in asks
)

bid_total = sum(
    x["qty"] for x in bids
)

total_depth = ask_total + bid_total

bid_share = (
    bid_total / total_depth * 100
    if total_depth else 0
)

ask_share = (
    ask_total / total_depth * 100
    if total_depth else 0
)

l1, l2 = st.columns(2)

l1.metric(
    "REMAINING ASK",
    f"{ask_total:,}"
)

l2.metric(
    "REMAINING BID",
    f"{bid_total:,}"
)

l3, l4 = st.columns(2)

l3.metric(
    "BID DEPTH SHARE",
    f"{bid_share:.1f}%"
)

l4.metric(
    "ASK DEPTH SHARE",
    f"{ask_share:.1f}%"
)


# DEPTH CHANGE

if snapshots:

    first = snapshots[0]

    initial_ask = sum(
        x["qty"] for x in first["asks"]
    )

    initial_bid = sum(
        x["qty"] for x in first["bids"]
    )

    d1, d2 = st.columns(2)

    d1.metric(
        "ASK DEPTH CHANGE",
        f"{ask_total - initial_ask:+,}"
    )

    d2.metric(
        "BID DEPTH CHANGE",
        f"{bid_total - initial_bid:+,}"
    )


st.caption(
    "Depth change is not confirmed cancellation, "
    "execution or replenishment."
)


# =========================================================
# 13. ANALYSIS TABS
# =========================================================

st.divider()

st.subheader("ADVANCED MARKET ANALYSIS")

tab1, tab2 = st.tabs([
    "HEATMAP",
    "VOLUME PROFILE"
])


# =========================================================
# TAB 1 - LIQUIDITY HEATMAP
# =========================================================

with tab1:

    st.caption("VISIBLE ORDER BOOK LIQUIDITY")

    ask_sorted = sorted(
        asks,
        key=lambda x: x["price"]
    )

    bid_sorted = sorted(
        bids,
        key=lambda x: x["price"],
        reverse=True
    )

    heat_prices = [
        f'{q["price"]:,.2f}'
        for q in ask_sorted
    ]

    heat_prices += [
        f'{q["price"]:,.2f}'
        for q in bid_sorted
    ]

    ask_values = (
        [q["qty"] for q in ask_sorted]
        + [0] * len(bid_sorted)
    )

    bid_values = (
        [0] * len(ask_sorted)
        + [q["qty"] for q in bid_sorted]
    )

    if heat_prices:

        fig_heat = go.Figure()

        fig_heat.add_trace(
            go.Bar(

                x=heat_prices,

                y=ask_values,

                name="ASK",

                marker_color="#EF4444"

            )
        )

        fig_heat.add_trace(
            go.Bar(

                x=heat_prices,

                y=bid_values,

                name="BID",

                marker_color="#3B82F6"

            )
        )

        fig_heat.update_layout(

            template="plotly_dark",

            paper_bgcolor="#080B12",

            plot_bgcolor="#080B12",

            barmode="overlay",

            height=300,

            margin=dict(
                l=5,
                r=5,
                t=25,
                b=35
            ),

            xaxis_title="PRICE",

            yaxis_title="QUANTITY",

            legend=dict(
                orientation="h",
                y=1.12
            )

        )

        st.plotly_chart(
            fig_heat,
            use_container_width=True
        )

    else:

        st.info("Waiting for order book data.")


# =========================================================
# TAB 2 - OBSERVED VOLUME PROFILE
# =========================================================

with tab2:

    st.caption(
        "TRADED QUANTITY BY OBSERVED PRICE"
    )

    if trades:

        volume_df = pd.DataFrame(trades)

        profile = (

            volume_df.groupby(
                "price",
                as_index=False
            )["qty"]

            .sum()

            .sort_values("price")

        )

        profile_fig = go.Figure(

            go.Bar(

                x=profile["qty"],

                y=profile["price"],

                orientation="h",

                marker_color="#FACC15",

                name="Observed volume"

            )

        )

        profile_fig.update_layout(

            template="plotly_dark",

            paper_bgcolor="#080B12",

            plot_bgcolor="#080B12",

            
