
import streamlit as st
import requests
import pandas as pd
from datetime import date
from streamlit_autorefresh import st_autorefresh

# =====================================
# PAGE CONFIGURATION
# =====================================

st.set_page_config(
    page_title="NIFTY Futures DOM",
    page_icon="📊",
    layout="wide"
)

API = "https://api.upstox.com"

TOKEN = st.secrets.get("UPSTOX_ACCESS_TOKEN", "")

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json"
}

# =====================================
# DARK BLOOMBERG STYLE
# =====================================

st.markdown("""
<style>
.stApp {
    background: #0b111b;
    color: #e8edf5;
}

[data-testid="stMetric"] {
    background: #172333;
    border: 1px solid #26364b;
    padding: 12px;
    border-radius: 8px;
}

h1, h2, h3 {
    color: #e8edf5;
}

[data-testid="stDataFrame"] {
    background: #101a28;
}

</style>
""", unsafe_allow_html=True)


# =====================================
# HEADER
# =====================================

st.title("📊 NIFTY FUTURES DOM LADDER")
st.caption("UPSTOX STANDARD | 5 ASK + 5 BID LEVELS")

if not TOKEN:
    st.error("UPSTOX_ACCESS_TOKEN Streamlit Secrets-ൽ ഇല്ല.")
    st.stop()


# =====================================
# NUMBER FORMATTING
# =====================================

def num(value):
    try:
        return float(value or 0)
    except (ValueError, TypeError):
        return 0.0


def qty(value):
    return f"{int(num(value)):,}"


# =====================================
# FIND NIFTY FUTURES
# =====================================

@st.cache_data(ttl=300)
def find_nifty_future(token):

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    }

    url = f"{API}/v2/instruments/search"

    params = {
        "query": "NIFTY",
        "exchanges": "NSE",
        "segments": "FO",
        "instrument_types": "FUT",
        "expiry": "near_month",
        "page_number": 1,
        "records": 30
    }

    response = requests.get(
        url,
        headers=headers,
        params=params,
        timeout=20
    )

    response.raise_for_status()

    result = response.json()
    items = result.get("data", [])

    # Check if actual NIFTY Futures are returned
    futures = []

    for item in items:

        symbol = str(
            item.get("underlying_symbol", "")
        ).upper()

        segment = str(
            item.get("segment", "")
        ).upper()

        instrument_type = str(
            item.get("instrument_type", "")
        ).upper()

        expiry = str(
            item.get("expiry", "")
        )

        if (
            symbol == "NIFTY"
            and segment == "NSE_FO"
            and instrument_type == "FUT"
            and expiry >= date.today().isoformat()
        ):
            futures.append(item)

    if not futures:
        raise ValueError(
            "NIFTY Futures കണ്ടെത്താനായില്ല. "
            "API Results: "
            + str(len(items))
            + ". Search response പരിശോധിക്കണം."
        )

    # Nearest expiry first
    futures.sort(
        key=lambda x: x.get("expiry", "9999-99-99")
    )

    return futures[0]


# =====================================
# GET FULL MARKET QUOTE
# =====================================

def get_quote(instrument_key):

    url = f"{API}/v2/market-quote/quotes"

    response = requests.get(
        url,
        headers=HEADERS,
        params={
            "instrument_key": instrument_key
        },
        timeout=15
    )

    response.raise_for_status()

    data = response.json().get("data", {})

    if not data:
        raise ValueError("Market Quote ലഭിച്ചില്ല.")

    # Single instrument requested
    return next(iter(data.values()))


# =====================================
# MANUAL REFRESH
# =====================================

col_a, col_b = st.columns([3, 1])

with col_b:
    if st.button("🔄 Refresh Contract"):
        find_nifty_future.clear()
        st.rerun()


# =====================================
# MAIN DASHBOARD
# =====================================

try:

    # Find nearest NIFTY Futures contract
    contract = find_nifty_future(TOKEN)

    instrument_key = contract["instrument_key"]

    # Get market data
    quote = get_quote(instrument_key)

    ltp = num(quote.get("last_price"))
    volume = num(quote.get("volume"))
    oi = num(quote.get("oi"))

    # Get depth
    depth = quote.get("depth", {})

    bids = depth.get("buy", [])[:5]
    asks = depth.get("sell", [])[:5]

    # Remove empty levels
    bids = [
        x for x in bids
        if num(x.get("price")) > 0
    ]

    asks = [
        x for x in asks
        if num(x.get("price")) > 0
    ]

    # =================================
    # CONTRACT INFORMATION
    # =================================

    st.subheader(
        contract.get(
            "trading_symbol",
            "NIFTY FUTURES"
        )
    )

    st.caption(
        f"Expiry: {contract.get('expiry', 'N/A')}"
    )

    st.caption(
        f"Instrument Key: {instrument_key}"
    )

    # =================================
    # MARKET METRICS
    # =================================

    c1, c2, c3 = st.columns(3)

    c1.metric(
        "LTP",
        f"{ltp:,.2f}"
    )

    c2.metric(
        "Volume",
        qty(volume)
    )

    c3.metric(
        "Open Interest",
        qty(oi)
    )

    st.divider()

    # =================================
    # CORRECT DOM LADDER
    # =================================

    st.subheader("ORDER BOOK LADDER")

    # Ask: farthest price first,
    # best ask nearest to LTP at bottom
    asks_sorted = sorted(
        asks,
        key=lambda x: num(x.get("price")),
        reverse=True
    )

    # Bid: best bid nearest to LTP at top
    bids_sorted = sorted(
        bids,
        key=lambda x: num(x.get("price")),
        reverse=True
    )

    rows = []

    # ASK SIDE
    for item in asks_sorted:

        price = num(item.get("price"))
        quantity = num(item.get("quantity"))

        rows.append({
            "ASK QTY": qty(quantity),
            "PRICE": f"{price:,.2f}",
            "BID QTY": "—",
            "TYPE": "ASK"
        })

    # LTP ROW
    rows.append({
        "ASK QTY": "—",
        "PRICE": f"LTP {ltp:,.2f}",
        "BID QTY": "—",
        "TYPE": "LTP"
    })

    # BID SIDE
    for item in bids_sorted:

        price = num(item.get("price"))
        quantity = num(item.get("quantity"))

        rows.append({
            "ASK QTY": "—",
            "PRICE": f"{price:,.2f}",
            "BID QTY": qty(quantity),
            "TYPE": "BID"
        })

    df = pd.DataFrame(rows)

    # =================================
    # STYLE THE LADDER
    # =================================

    def style_ladder(row):

        styles = []

        for column in row.index:

            if row["TYPE"] == "ASK":

                if column == "ASK QTY":
                    styles.append(
                        "background-color:#48262d;"
                        "color:#ff8888;font-weight:bold;"
                        "text-align:right"
                    )

                elif column == "PRICE":
                    styles.append(
                        "background-color:#1c2b40;"
                        "color:white;font-weight:bold;"
                        "text-align:center"
                    )

                else:
                    styles.append(
                        "color:#888;text-align:center"
                    )

            elif row["TYPE"] == "BID":

                if column == "BID QTY":
                    styles.append(
                        "background-color:#12372f;"
                        "color:#55e5a5;font-weight:bold;"
                        "text-align:right"
                    )

                elif column == "PRICE":
                    styles.append(
                        "background-color:#1c2b40;"
                        "color:white;font-weight:bold;"
                        "text-align:center"
                    )

                else:
                    styles.append(
                        "color:#888;text-align:center"
                    )

            else:

                styles.append(
                    "background-color:#40371f;"
                    "color:#ffd166;font-weight:bold;"
                    "text-align:center"
                )

        return styles

    styled_df = (
        df.style
        .apply(style_ladder, axis=1)
        .hide(axis="columns", subset=["TYPE"])
    )

    st.dataframe(
        styled_df,
        use_container_width=True,
        hide_index=True,
        height=530
    )

    # =================================
    # TOTAL LIQUIDITY
    # =================================

    bid_total = sum(
        num(x.get("quantity"))
        for x in bids
    )

    ask_total = sum(
        num(x.get("quantity"))
        for x in asks
    )

    st.divider()

    st.subheader("LIQUIDITY SUMMARY")

    c1, c2 = st.columns(2)

    c1.metric(
        "Total Bid Quantity",
        qty(bid_total)
    )

    c2.metric(
        "Total Ask Quantity",
        qty(ask_total)
    )

    total = bid_total + ask_total

    if total > 0:

        bid_percent = bid_total / total * 100
        ask_percent = ask_total / total * 100

        c1.write(
            f"Bid Depth: {bid_percent:.1f}%"
        )

        c2.write(
            f"Ask Depth: {ask_percent:.1f}%"
        )

        st.progress(bid_percent / 100)

    # =================================
    # RAW MARKET DEPTH
    # =================================

    with st.expander("View Raw Market Depth"):

        st.write("ASK SIDE")

        st.dataframe(
            pd.DataFrame(asks),
            use_container_width=True
        )

        st.write("BID SIDE")

        st.dataframe(
            pd.DataFrame(bids),
            use_container_width=True
        )

    # =================================
    # DATA INFORMATION
    # =================================

    st.divider()

    st.caption(
        "Data Source: Upstox Full Market Quote API"
    )

    st.caption(
        "Depth: 5 Bid + 5 Ask Levels"
    )

    st.caption(
        "Refresh: REST snapshot"
    )

except requests.HTTPError as error:

    st.error("UPSTOX API ERROR")

    if error.response is not None:
        st.code(error.response.text)
    else:
        st.code(str(error))

except Exception as error:

    st.error("DASHBOARD ERROR")
    st.code(str(error))


# =====================================
# AUTO REFRESH EVERY 3 SECONDS
# =====================================

st_autorefresh(
    interval=3000,
    key="nifty_futures_refresh"
)
