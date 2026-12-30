
import streamlit as st
import pandas as pd

st.set_page_config(
    page_title="NIFTY Liquidity Dashboard",
    layout="wide"
)

st.title("NIFTY FUTURES LIQUIDITY MONITOR")
st.caption("Upstox API Dashboard - Initial Version")

st.subheader("Market Data")

col1, col2, col3 = st.columns(3)

with col1:
    st.metric("Best Ask", "Waiting")

with col2:
    st.metric("Best Bid", "Waiting")

with col3:
    st.metric("Market Status", "Disconnected")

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

st.info("Waiting for Upstox live market data connection.")
