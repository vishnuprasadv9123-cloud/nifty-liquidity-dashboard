
import streamlit as st
import requests

st.set_page_config(
    page_title="NIFTY Liquidity Dashboard",
    layout="wide"
)

st.title("NIFTY FUTURES LIQUIDITY MONITOR")
st.caption("Upstox API Authentication Test")

# Read token from Streamlit Secrets
access_token = st.secrets.get("UPSTOX_ACCESS_TOKEN", "")

st.subheader("Upstox Connection")

if not access_token:
    st.error("UPSTOX ACCESS TOKEN MISSING")
    st.info("Check Streamlit Settings → Secrets")

else:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json"
    }

    try:
        response = requests.get(
            "https://api.upstox.com/v2/user/profile",
            headers=headers,
            timeout=15
        )

        if response.status_code == 200:
            st.success("UPSTOX AUTHENTICATION SUCCESSFUL")
            st.write("API connection is working.")

        else:
            st.error("UPSTOX AUTHENTICATION FAILED")
            st.error(f"HTTP Error: {response.status_code}")
            st.code(response.text)

    except requests.exceptions.RequestException as e:
        st.error("Connection Error")
        st.code(str(e))


st.divider()

st.subheader("Market Data")

col1, col2, col3 = st.columns(3)

with col1:
    st.metric("Best Ask", "Waiting")

with col2:
    st.metric("Best Bid", "Waiting")

with col3:
    st.metric("Market Status", "Not Connected")

st.subheader("Order Flow")

col1, col2 = st.columns(2)

with col1:
    st.metric("Executed Buy", "0")

with col2:
    st.metric("Executed Sell", "0")

st.subheader("Liquidity Monitor")

col1, col2, col3 = st.columns(3)

with col1:
    st.metric("Remaining Ask", "0")

with col2:
    st.metric("Remaining Bid", "0")

with col3:
    st.metric("Replenishment", "0")

st.info("Live NIFTY market data is not connected yet.")
