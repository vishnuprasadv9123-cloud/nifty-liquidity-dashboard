
import streamlit as st
import requests
from datetime import date
from streamlit_autorefresh import st_autorefresh

# ==========================================
# PAGE SETTINGS
# ==========================================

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

# ==========================================
# DARK BLOOMBERG STYLE
# ==========================================

st.markdown("""
<style>
.stApp {
    background-color: #0b111b;
    color: #e8edf5;
}

[data-testid="stMetric"] {
    background-color: #172333;
    border: 1px solid #26364b;
    padding: 12px;
    border-radius: 8px;
}

.dom-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 15px;
}

.dom-table th {
    background: #26364b;
    padding: 12px 5px;
    text-align: center;
}

.dom-table td {
    padding: 11px 5px;
    border-bottom: 1px solid #26364b;
    text-align: center;
}

.bid {
    color: #55e5a5;
    background: #12372f;
    text-align: right !important;
    font-weight: bold;
}

.ask {
    color: #ff8888;
    background: #48262d;
    text-align: right !important;
    font-weight: bold;
}

.price {
    color: white;
    background: #1c2b40;
    font-weight: bold;
}

.ltp {
    color: #ffd166;
    font-weight: bold;
    background: #40371f;
}
</style>
""", unsafe_allow_html=True)


# ==========================================
# HEADER
# ==========================================

st.title("📊 NIFTY FUTURES DOM LADDER")
st.caption("UPSTOX STANDARD | 5 LEVEL MARKET DEPTH")

if not TOKEN:
    st.error(
        "UPSTOX_ACCESS_TOKEN ലഭിച്ചില്ല. "
        "Streamlit Secrets പരിശോധിക്കുക."
    )
    st.stop()


# ==========================================
# FIND NIFTY FUTURES CONTRACT
# ==========================================

@st.cache_data(ttl=300)
def find_nifty_future(token):

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    }

    search_attempts = [

        {
            "query": "NIFTY",
            "exchanges": "NSE",
            "segments": "FO",
            "instrument_types": "FUT",
            "expiry": "near_month",
            "page_number": 1,
            "records": 30
        },

        {
            "query": "NIFTY",
            "exchanges": "NSE",
            "segments": "FO",
            "instrument_types": "FUT",
            "page_number": 1,
            "records": 30
        },

        {
            "query": "NIFTY FUT",
            "exchanges": "NSE",
            "segments": "FO",
            "expiry": "near_month",
            "page_number": 1,
            "records": 30
        }
    ]

    last_error = ""
    all_results = []

    for params in search_attempts:

        try:
            response = requests.get(
                f"{API}/v2/instruments/search",
                headers=headers,
                params=params,
                timeout=20
            )

            response.raise_for_status()

            result = response.json()
            items = result.get("data", [])

            all_results.extend(items)

            futures = []

            for item in items:

                segment = str(
                    item.get("segment", "")
                ).upper()

                instrument_type = str(
                    item.get("instrument_type", "")
                ).upper()

                underlying = str(
                    item.get("underlying_symbol", "")
                ).upper()

                symbol = str(
                    item.get("trading_symbol", "")
                ).upper()

                expiry = str(
                    item.get("expiry", "")
                )

                is_nifty = (
                    underlying == "NIFTY"
                    or symbol.startswith("NIFTY FUT")
                )

                if (
                    segment == "NSE_FO"
                    and instrument_type == "FUT"
                    and is_nifty
                    and expiry
                ):

                    if expiry >= date.today().isoformat():
                        futures.append(item)

            if futures:

                futures.sort(
                    key=lambda x: x.get("expiry", "9999-99-99")
                )

                return futures[0]

        except Exception as error:
            last_error = str(error)

    # No matching contract found
    sample = []

    for item in all_results[:10]:
        sample.append({
            "symbol": item.get("trading_symbol"),
            "segment": item.get("segment"),
            "type": item.get("instrument_type"),
            "underlying": item.get("underlying_symbol"),
            "expiry": item.get("expiry")
        })

    raise ValueError(
        "NIFTY Futures contract കണ്ടെത്താനായില്ല.\n"
        f"Last API error: {last_error}\n"
        f"Search results received: {len(all_results)}\n"
        f"Sample results: {sample}"
    )


# ==========================================
# GET MARKET QUOTE
# ==========================================

def get_market_quote(instrument_key):

    response = requests.get(
        f"{API}/v2/market-quote/quotes",
        headers=HEADERS,
        params={
            "instrument_key": instrument_key
        },
        timeout=15
    )

    response.raise_for_status()

    result = response.json().get("data", {})

    if not result:
        raise ValueError("Market Quote ലഭിച്ചില്ല.")

    # Match the quote with the selected instrument
    for key, value in result.items():

        if value.get("instrument_token") == instrument_key:
            return value

    # Fallback for a single-instrument response
    return next(iter(result.values()))


# ==========================================
# FORMAT NUMBERS
# ==========================================

def number(value):

    try:
        return float(value or 0)
    except (ValueError, TypeError):
        return 0.0


def quantity(value):

    return f"{int(number(value)):,}"


# ==========================================
# REFRESH CONTROL
# ==========================================

if st.button("🔄 Reload Contract"):

    find_nifty_future.clear()
    st.rerun()


# ==========================================
# MAIN DASHBOARD
# ==========================================

try:

    # Find nearest active NIFTY Futures
    contract = find_nifty_future(TOKEN)

    instrument_key = contract["instrument_key"]

    # Get market quote
    quote = get_market_quote(instrument_key)

    ltp = number(quote.get("last_price"))
    volume = number(quote.get("volume"))
    oi = number(quote.get("oi"))

    depth = quote.get("depth", {})

    bids = depth.get("buy", [])[:5]
    asks = depth.get("sell", [])[:5]

    # Sort price levels
    bids = sorted(
        bids,
        key=lambda x: number(x.get("price")),
        reverse=True
    )

    asks = sorted(
        asks,
        key=lambda x: number(x.get("price"))
    )

    # ======================================
    # CONTRACT DETAILS
    # ======================================

    st.subheader(
        contract.get("trading_symbol", "NIFTY FUTURES")
    )

    st.caption(
        f"Expiry: {contract.get('expiry', 'N/A')} "
        f"| Instrument: {instrument_key}"
    )

    # ======================================
    # MARKET METRICS
    # ======================================

    c1, c2, c3 = st.columns(3)

    c1.metric(
        "LTP",
        f"{ltp:,.2f}"
    )

    c2.metric(
        "Volume",
        quantity(volume)
    )

    c3.metric(
        "Open Interest",
        quantity(oi)
    )

    st.divider()

    # ======================================
    # DOM PRICE LADDER
    # ======================================

    st.subheader("5-Level DOM Ladder")

    # Combine bid and ask prices into
    # one central price ladder

    levels = {}

    for item in bids:

        price = number(item.get("price"))

        if price <= 0:
            continue

        key = round(price, 2)

        levels[key] = {
            "bid_qty": number(item.get("quantity")),
            "ask_qty": 0
        }

    for item in asks:

        price = number(item.get("price"))

        if price <= 0:
            continue

        key = round(price, 2)

        if key not in levels:
            levels[key] = {
                "bid_qty": 0,
                "ask_qty": 0
            }

        levels[key]["ask_qty"] = number(
            item.get("quantity")
        )

    sorted_prices = sorted(
        levels.keys(),
        reverse=True
    )

    table = """
    <table class="dom-table">
    <tr>
        <th style="color:#55e5a5">BID QTY</th>
        <th>PRICE</th>
        <th style="color:#ff8888">ASK QTY</th>
    </tr>
    """

    for price in sorted_prices:

        bid_qty = levels[price]["bid_qty"]
        ask_qty = levels[price]["ask_qty"]

        price_class = "price"

        if abs(price - ltp) < 0.001:
            price_class = "ltp"

        table += f"""
        <tr>
            <td class="bid">
                {quantity(bid_qty) if bid_qty else "—"}
            </td>

            <td class="{price_class}">
                {price:,.2f}
            </td>

            <td class="ask">
                {quantity(ask_qty) if ask_qty else "—"}
            </td>
        </tr>
        """

    table += "</table>"

    st.markdown(
        table,
        unsafe_allow_html=True
    )

    # ======================================
    # TOTAL BID / ASK LIQUIDITY
    # ======================================

    bid_total = sum(
        number(x.get("quantity"))
        for x in bids
    )

    ask_total = sum(
        number(x.get("quantity"))
        for x in asks
    )

    st.divider()

    st.subheader("Market Depth Summary")

    c1, c2 = st.columns(2)

    c1.metric(
        "Total Bid Quantity",
        quantity(bid_total)
    )

    c2.metric(
        "Total Ask Quantity",
        quantity(ask_total)
    )

    total = bid_total + ask_total

    if total > 0:

        bid_percent = bid_total / total * 100
        ask_percent = ask_total / total * 100

        st.write(
            f"Bid Depth: {bid_percent:.1f}% "
            f"| Ask Depth: {ask_percent:.1f}%"
        )

        st.progress(bid_percent / 100)

    # ======================================
    # RAW DEPTH TABLE
    # ======================================

    with st.expander("View Raw 5-Level Depth"):

        st.write("BID SIDE")

        st.dataframe(
            bids,
            use_container_width=True
        )

        st.write("ASK SIDE")

        st.dataframe(
            asks,
            use_container_width=True
        )

    st.caption(
        "Data source: Upstox Full Market Quote API"
    )

    st.caption(
        "Refresh: 3 seconds | REST snapshot"
    )

except requests.HTTPError as error:

    st.error("Upstox API Error")

    try:
        st.code(error.response.text)
    except Exception:
        st.write(str(error))

except Exception as error:

    st.error("Dashboard Error")
    st.code(str(error))


# ==========================================
# AUTOMATIC REFRESH
# ==========================================

st_autorefresh(
    interval=3000,
    key="nifty_dom_refresh"
)
