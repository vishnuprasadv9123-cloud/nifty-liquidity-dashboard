
import streamlit as st
import requests
import pandas as pd

# ==================================
# PAGE SETTINGS
# ==================================

st.set_page_config(
    page_title="NIFTY Liquidity Monitor",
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
st.caption("UPSTOX ANALYTICS API")

# ==================================
# TOKEN
# ==================================

access_token = st.secrets.get(
    "UPSTOX_ACCESS_TOKEN", ""
)

# ==================================
# SAFE FORMAT
# ==================================

def safe_number(value, decimals=0):
    try:
        if value is None:
            return "N/A"

        number = float(value)

        if decimals == 0:
            return f"{number:,.0f}"

        return f"{number:,.{decimals}f}"

    except (ValueError, TypeError):
        return "N/A"


# ==================================
# MARKET QUOTE API
# ==================================

def get_market_quote(instrument_key):

    url = (
        "https://api.upstox.com/v2/"
        "market-quote/quotes"
    )

    headers = {
        "Authorization": "Bearer " + access_token,
        "Accept": "application/json"
    }

    params = {
        "instrument_key": instrument_key
    }

    try:
        response = requests.get(
            url,
            headers=headers,
            params=params,
            timeout=15
        )

        if response.status_code != 200:
            st.error(
                "API Error: " +
                str(response.status_code)
            )
            st.code(response.text)
            return None

        return response.json()

    except requests.exceptions.RequestException as error:
        st.error("Connection Error")
        st.code(str(error))
        return None

    except ValueError:
        st.error("Invalid API response")
        return None


# ==================================
# CONNECTION
# ==================================

st.subheader("UPSTOX CONNECTION")

if not access_token:

    st.error("ACCESS TOKEN MISSING")
    st.info("Check Streamlit Settings → Secrets")

else:

    st.success("Analytics Token detected")

    quote = get_market_quote(
        "NSE_INDEX|Nifty 50"
    )

    if quote:

        data = quote.get("data") or {}

        if data:

            st.success("MARKET QUOTE RECEIVED")

            market = next(iter(data.values()))

            ltp = market.get("last_price")
            volume = market.get("volume")
            oi = market.get("oi")

            depth = market.get("depth") or {}

            buy_depth = depth.get("buy") or []
            sell_depth = depth.get("sell") or []

            best_bid = (
                buy_depth[0].get("price")
                if buy_depth else None
            )

            best_ask = (
                sell_depth[0].get("price")
                if sell_depth else None
            )

            # MARKET DATA

            st.subheader("MARKET DATA")

            c1, c2, c3 = st.columns(3)

            c1.metric(
                "NIFTY 50 LTP",
                safe_number(ltp, 2)
            )

            c2.metric(
                "BEST BID",
                safe_number(best_bid, 2)
            )

            c3.metric(
                "BEST ASK",
                safe_number(best_ask, 2)
            )

            c4, c5 = st.columns(2)

            c4.metric(
                "VOLUME",
                safe_number(volume)
            )

            c5.metric(
                "OPEN INTEREST",
                safe_number(oi)
            )

            # MARKET DEPTH

            st.subheader("MARKET DEPTH")

            rows = []

            levels = max(
                len(buy_depth),
                len(sell_depth)
            )

            for i in range(levels):

                bid = (
                    buy_depth[i]
                    if i < len(buy_depth)
                    else {}
                )

                ask = (
                    sell_depth[i]
                    if i < len(sell_depth)
                    else {}
                )

                rows.append({
                    "Level": i + 1,
                    "Bid Quantity": bid.get("quantity", 0),
                    "Bid Price": bid.get("price", 0),
                    "Ask Price": ask.get("price", 0),
                    "Ask Quantity": ask.get("quantity", 0)
                })

            if rows:

                st.dataframe(
                    pd.DataFrame(rows),
                    use_container_width=True,
                    hide_index=True
                )

            else:
                st.warning("Market depth unavailable")

            st.info(
                "Current instrument: NIFTY 50 INDEX. "
                "This is not NIFTY FUTURES."
            )

        else:
            st.warning("No market quote data received")


# ==================================
# LIQUIDITY MONITOR
# ==================================

st.divider()

st.subheader("LIQUIDITY MONITOR")

a, b, c = st.columns(3)

a.metric("EXECUTED BUY", "Waiting")
b.metric("EXECUTED SELL", "Waiting")
c.metric("REPLENISHMENT", "Waiting")

a, b, c = st.columns(3)

a.metric("REMAINING ASK", "Waiting")
b.metric("REMAINING BID", "Waiting")
c.metric("CANCELLATION", "Not calculated")


# ==================================
# REFRESH
# ==================================

st.divider()

if st.button("REFRESH MARKET DATA"):
    st.rerun()

st.caption(
    "Next: NIFTY Futures WebSocket, "
    "30-Level DOM, Executed Buy/Sell, "
    "Liquidity Heatmap."
)
