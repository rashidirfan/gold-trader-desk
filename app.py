
import streamlit as st
from datetime import datetime
import json
from urllib.request import Request, urlopen
@st.cache_data(ttl=60)
def get_gold_spot():
    url = "https://xaus.com/api/v1/spot?compact=1"
    request = Request(
        url,
        headers={"User-Agent": "GoldTraderDesk/1.0"}
    )

    with urlopen(request, timeout=10) as response:
        data = json.loads(response.read().decode("utf-8"))

    price = data.get("spot_usd_oz")
    if price is None:
        price = data.get("xau", {}).get("price")

    if price is None:
        raise ValueError("Gold price not found in API response")

    state = data.get("data_state", {})

    return (
        float(price),
        data.get("updated_at") or state.get("as_of", "Unknown"),
        state.get("status", "unknown"),
        state.get("age_seconds")
    )

st.set_page_config(
    page_title="Gold Trader Desk",
    page_icon="🟡",
    layout="wide"
)

st.title("🟡 Gold Trader Desk")
st.caption("Professional XAUUSD Analysis Dashboard | Analysis Only")
@st.fragment(run_every="10s")
def live_gold_panel():
    st.subheader("🌍 Public XAU/USD Spot Price")

    try:
        spot, updated, status, age = get_gold_spot()

        col1, col2, col3 = st.columns(3)

        col1.metric("Gold Spot (USD/oz)", f"${spot:,.2f}")
        col2.metric("Feed Status", str(status).upper())
        col3.metric("Price Age", f"{age} seconds" if age is not None else "Unknown")

        st.caption(f"Source: XAUS | Updated: {updated}")
        st.caption("Indicative public spot price — not Exness MT5 Bid/Ask. Auto-refresh: 10 seconds.")

    except Exception as e:
        st.error(f"Gold price feed unavailable: {e}")

live_gold_panel()

st.sidebar.title("Workspace")
st.sidebar.write("Instrument: XAUUSD")
st.sidebar.write("Broker: Exness MT5")
st.sidebar.info("Manual price input only. No trading execution.")

st.sidebar.subheader("Exness Market Quote")
bid = st.sidebar.number_input("Bid Price", min_value=0.0, value=0.0)
ask = st.sidebar.number_input("Ask Price", min_value=0.0, value=0.0)

if bid > 0 and ask >= bid and ask > 0:
    st.metric("Current Spread", f"{ask-bid:.2f}")
elif bid > 0 or ask > 0:
    st.warning("Please enter valid Bid and Ask prices.")

if bid > 0 and ask >= bid and ask > 0:
    a, b, c = st.columns(3)
    a.metric("Bid", f"{bid:,.2f}")
    b.metric("Ask", f"{ask:,.2f}")
    c.metric("Spread", f"{ask-bid:.2f}")
else:
    st.warning("Enter your Exness MT5 quote to display the market snapshot.")

st.divider()
st.subheader("11 Analysis Modules")

tabs = st.tabs([
    "Analyst", "Scanner", "Alerts", "Entry", "Exit",
    "Risk", "News", "Broker", "Budget", "Backtest", "Research"
])

with tabs[0]:
    st.header("Multi-Timeframe Analysis")
    for tf in ["D1", "H4", "H1", "M15"]:
        with st.expander(f"{tf} Market Structure"):
            st.selectbox(
                f"{tf} Trend",
                ["Not assessed", "Bullish", "Bearish", "Sideways"],
                key=f"trend_{tf}"
            )
            st.text_area("Structure, BOS / CHoCH and liquidity observations",
                         key=f"structure_{tf}")

with tabs[1]:
    st.header("XAUUSD Market Scanner")
    st.write("Scanner is not connected to a live market feed yet.")
    st.text_area("Market observations")

with tabs[2]:
    st.header("Alert Levels")
    upper = st.number_input("Upper alert", min_value=0.0, value=0.0)
    lower = st.number_input("Lower alert", min_value=0.0, value=0.0)
    st.caption("Alert notifications are not configured yet.")

with tabs[3]:
    st.header("Entry Conditions")
    st.checkbox("Liquidity sweep confirmed")
    st.checkbox("BOS / CHoCH confirmed")
    st.checkbox("Retest confirmed")
    st.checkbox("Risk-to-reward checked")
    st.text_area("Entry thesis and invalidation")

with tabs[4]:
    st.header("Exit Planning")
    st.text_area("Take-profit levels")
    st.text_area("Stop-loss and invalidation conditions")

with tabs[5]:
    st.header("Risk Calculator")
    balance = st.number_input("Account balance (USD)", min_value=0.0, value=1000.0)
    risk = st.number_input("Risk percentage", min_value=0.0, max_value=100.0, value=1.0)
    stop = st.number_input("Stop distance (USD)", min_value=0.0, value=5.0)
    contract = st.number_input("Contract size (oz per lot)", min_value=0.0, value=100.0)

    cash_risk = balance * risk / 100
    st.metric("Risk Amount", f"${cash_risk:.2f}")

    if stop > 0 and contract > 0:
        lots = cash_risk / (stop * contract)
        st.metric("Illustrative Lot Size", f"{lots:.3f}")

    st.caption("Verify Exness contract specifications before using this estimate.")

with tabs[6]:
    st.header("News & Macro Analysis")
    st.text_area("Fed, USD, inflation, yields and geopolitical developments")

with tabs[7]:
    st.header("Broker Monitor")
    st.write("Broker: Exness MT5")
    st.write("Mode: Manual quote entry")
    st.write("No MT5 login or order execution.")

with tabs[8]:
    st.header("Trading Budget")
    daily_limit = st.number_input("Daily loss limit (USD)", min_value=0.0, value=30.0)
    daily_loss = st.number_input("Today's loss (USD)", min_value=0.0, value=0.0)
    remaining = max(0, daily_limit - daily_loss)
    st.metric("Remaining Risk Budget", f"${remaining:.2f}")

    if daily_limit > 0 and daily_loss >= daily_limit:
        st.error("Daily loss limit reached.")

with tabs[9]:
    st.header("Historical Backtesting")
    st.write("Planned strategy: Liquidity Sweep → BOS/CHoCH → Retest")
    st.write("Planned metrics: Win rate, Profit Factor, Expectancy, Drawdown and Trade Log.")
    st.info("Backtesting engine will be added in a later step.")

with tabs[10]:
    st.header("Research & Intelligence")
    st.text_input("Source URL")
    st.text_area("Confirmed facts and source claims")
    st.text_area("Alternative explanations")
    st.text_area("Information gaps")
    st.selectbox("Assessment Confidence", ["Low", "Moderate", "High"])

st.divider()
st.caption("Gold Trader Desk | Analysis only | No automatic trading")

