import streamlit as st
import upstox_client
import pandas as pd
import time

st.set_page_config(
    page_title="NIFTY DOM",
    layout="wide"
)

st.title("NIFTY FUTURES - LIVE DOM")

ACCESS_TOKEN = st.secrets["UPSTOX_ACCESS_TOKEN"]

configuration = upstox_client.Configuration()
configuration.access_token = ACCESS_TOKEN

api_client = upstox_client.ApiClient(configuration)

market_api = upstox_client.MarketQuoteApi(api_client)

instrument_key = "YOUR_NIFTY_FUTURES_INSTRUMENT_KEY"

st.info("Upstox API connected")

if st.button("Refresh DOM"):
    try:
        response = market_api.get_market_quote_ohlc(
            instrument_key,
            "1d"
        )

        st.json(response.to_dict())

    except Exception as e:
        st.error(f"API Error: {e}")
