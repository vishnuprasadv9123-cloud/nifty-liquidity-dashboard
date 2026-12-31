
import streamlit as st
import requests
import pandas as pd

# --------------------------------
# PAGE SETTINGS
# --------------------------------

st.set_page_config(
    page_title="NIFTY Liquidity Dashboard",
    page_icon="📊",
    layout="wide"
)

st.markdown("""
<style>
.stApp {
    background-color: #080d18;
    color: white;
}
[data-testid="stMetric"] {
    background-color: #131d2d;
    padding: 15px;
    border-radius: 10px;
    border: 1px solid #26364d;
}
</style>
""", unsafe_allow_html=True)

st.title("NIFTY FUTURES LIQUIDITY MONITOR")
st.caption("UPSTOX ANALYTICS API | LIVE MARKET DATA TEST")

# --------------------------------
# TOKEN
# --------------------------------

access_token = st.secrets.get(
    "UPSTOX_ACCESS_TOKEN", ""
)

# --------------------------------
# API FUNCTION
# --------------------------------

def get_market_quote(instrument_key):

    url = "https://api.upstox.com/v2/market-quote/quotes"

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json"
    }

    params = {
        "instrument_key": instrument_key
    }

    response = requests.get(
        url,
        headers=headers,
        params=params,
        timeout=15
    )

    if response.status_code != 200:
        st.error(f"HTTP Error: {response.status_code}")
        st.code(response.text)
        return None

    return response.json()


# --------------------------------
# CONNECTION
# --------------------------------

st.subheader("UPSTOX CONNECTION")

if not access_token:

    st.error("ACCESS TOKEN MISSING")
    st.info("Check Streamlit Settings → Secrets")

else:

    st.success("Analytics Token found in Streamlit Secrets")

    # NIFTY 50 INDEX QUOTE
    quote = get_market_quote(
        "NSE_INDEX|Nifty 50"
    )

    if quote and quote.get("data"):

        st.success("MARKET QUOTE API CONNECTED")

        quote_data = list(
            quote["data"].values()
        )[0]

        ltp = quote_data.get("last_price", 0)
        volume = quote_data.get("volume", 0)
        oi = quote_data.get("oi", 0)

        depth = quote_data.get("depth", {})

        buy_depth = depth.get("buy", [])
        sell_depth = depth.get("sell", [])

        best_bid = (
            buy_depth[0].get("price", 0)
            if buy_depth else 0
        )

        best_ask = (
            sell_depth[0].get("price", 0)
            if sell_depth else 0
        )

        # --------------------------------
        # MARKET DATA
        # --------------------------------

        st.subheader("MARKET DATA")

        c1, c2, c3 = st.columns(3)

        c1.metric("NIFTY 50 LTP", f"{ltp:,.2f}")
        c2.metric("Best Bid", f"{best_bid:,.2f}")
        c3.metric("Best Ask", f"{best_ask:,.2f}")

        c4, c5 = st.columns(2)

        c4.metric("Volume", f"{volume:,}")
        c5.metric("Open Interest", f"{oi:,}")

        # --------------------------------
        # ORDER BOOK
        # --------------------------------

        st.subheader("MARKET DEPTH")

        depth_rows = []

        for i in range(
            max(len(buy_depth), len(sell_depth))
        ):

            bid = (
                buy_depth[i]
                if i < len(buy_depth) else {}
            )

            ask = (
                sell_depth[i]
                if i < len(sell_depth) else {}
            )

            depth_rows.append({
                "Level": i + 1,
                "Bid Quantity": bid.get("quantity", 0),
                "Bid Price": bid.get("price", 0),
                "Ask Price": ask.get("price", 0),
                "Ask Quantity": ask.get("quantity", 0)
            })

        if depth_rows:
            st.dataframe(
                pd.DataFrame(depth_rows),
                use_container_width=True,
                hide_index=True
            )

        st.info(
            "This is NIFTY 50 index data, not NIFTY Futures data."
        )

    else:
        st.warning(
            "No market quote data received. Check API response."
        )

# --------------------------------
# LIQUIDITY DASHBOARD PLACEHOLDERS
# --------------------------------

st.divider()

st.subheader("LIQUIDITY MONITOR")

a, b, c = st.columns(3)

a.metric("Executed Buy", "Waiting")
b.metric("Executed Sell", "Waiting")
c.metric("Replenishment", "Waiting")

a, b, c = st.columns(3)

a.metric("Remaining Ask", "Waiting")
b.metric("Remaining Bid", "Waiting")
c.metric("Cancellation", "Not calculated")

st.caption(
    "Live WebSocket, NIFTY Futures DOM and liquidity calculations "
    "will be added in the next development stage."
)

# --------------------------------
# REFRESH
# --------------------------------

if st.button("REFRESH MARKET DATA"):
    st.rerun()
