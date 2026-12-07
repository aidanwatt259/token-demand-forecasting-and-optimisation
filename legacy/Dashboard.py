import streamlit as st
import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
from sqlalchemy import create_engine

# --- 1. PAGE CONFIGURATION ---
st.set_page_config(
    page_title="Datacenter Dispatch Operator",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded"
)

# --- 2. HARDWARE PROFILES (Fixed Electrical Specs per Node) ---
HARDWARE_PROFILES = {
    "NVIDIA DGX H100 (8x H100)": {
        "active_kw": 10.2,
        "idle_kw": 2.5,
        "off_kw": 0.1,
        "tokens_per_sec": 12000,
    },
    "NVIDIA HGX H200 (8x H200)": {
        "active_kw": 10.8,
        "idle_kw": 2.7,
        "off_kw": 0.1,
        "tokens_per_sec": 16500,
    },
    "NVIDIA DGX B200 (8x B200)": {
        "active_kw": 14.3,
        "idle_kw": 3.4,
        "off_kw": 0.15,
        "tokens_per_sec": 28000,
    },
    "NVIDIA DGX A100 (8x A100)": {
        "active_kw": 6.5,
        "idle_kw": 1.6,
        "off_kw": 0.08,
        "tokens_per_sec": 5500,
    },
}

# --- 3. DATA LOADER (Neon DB with Local Fallback) ---
@st.cache_data(ttl=300)
def load_demand_data():
    try:
        db_url = st.secrets["NEON_API"]
        engine = create_engine(db_url)
        # Update table/column names below if your Neon schema differs
        query = "SELECT timestamp, forecasted_tokens FROM token_demand ORDER BY timestamp ASC"
        df = pd.read_sql(query, engine)
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        return df, True
    except Exception:
        # Fallback synthetic 7-day hourly forecast so UI works without DB connection
        dates = pd.date_range(start="2026-12-01", periods=168, freq="h")
        hour_of_day = dates.hour
        diurnal = 0.55 + 0.35 * np.sin((hour_of_day - 6) * np.pi / 12)
        noise = np.random.default_rng(42).normal(0, 0.04, size=len(dates))
        demand = np.clip((diurnal + noise) * 85_000_000, 10_000_000, 110_000_000)
        df = pd.DataFrame({
            "timestamp": dates,
            "forecasted_tokens": demand.astype(int)
        })
        return df, False

# --- 4. SIDEBAR: OPERATOR CONTROLS ---
with st.sidebar:
    st.title("⚙️ Facility Settings")
    st.caption("Configure your datacenter hardware and local utility rates.")
    st.divider()

    # Machine Type
    selected_hw = st.selectbox(
        "Hardware Architecture",
        options=list(HARDWARE_PROFILES.keys()),
        index=0
    )
    hw = HARDWARE_PROFILES[selected_hw]

    # Display fixed electrical specs for the chosen machine
    st.markdown(
        f"""
        **Fixed Power Profile (per node):**
        * Active: `{hw['active_kw']} kW` | Idle: `{hw['idle_kw']} kW` | Off: `{hw['off_kw']} kW`
        * Max Throughput: `{hw['tokens_per_sec']:,} tok/s`
        """
    )
    st.divider()

    # Fleet Size & Utility Cost
    total_nodes = st.number_input(
        "Total Fleet Size (Nodes)",
        min_value=100,
        max_value=100_000,
        value=10_000,
        step=500
    )

    electricity_cost = st.number_input(
        "Electricity Rate ($ / kWh)",
        min_value=0.01,
        max_value=1.00,
        value=0.12,
        step=0.01,
        format="%.2f"
    )

    utilization_cap = st.slider(
        "Max Utilization Cap (%)",
        min_value=50,
        max_value=100,
        value=80,
        help="Maximum percentage of node throughput used before spinning up additional nodes."
    )

    warm_buffer_pct = st.slider(
        "Warm Idle Buffer (%)",
        min_value=0,
        max_value=25,
        value=5,
        help="Percentage of active nodes kept in warm-idle standby for sudden traffic spikes."
    )

# --- 5. VECTORIZED DISPATCH CALCULATION ---
df_raw, is_live_db = load_demand_data()
df = df_raw.copy()

effective_tps_per_node = hw["tokens_per_sec"] * (utilization_cap / 100.0)
max_fleet_capacity = total_nodes * effective_tps_per_node

df["active_nodes"] = np.ceil(df["forecasted_tokens"] / effective_tps_per_node).clip(0, total_nodes).astype(int)
df["idle_nodes"] = np.ceil(df["active_nodes"] * (warm_buffer_pct / 100.0)).clip(0, total_nodes - df["active_nodes"]).astype(int)
df["off_nodes"] = (total_nodes - df["active_nodes"] - df["idle_nodes"]).clip(0, total_nodes).astype(int)

df["power_kw"] = (
    df["active_nodes"] * hw["active_kw"]
    + df["idle_nodes"] * hw["idle_kw"]
    + df["off_nodes"] * hw["off_kw"]
)
df["power_mw"] = df["power_kw"] / 1000.0
df["hourly_cost_usd"] = df["power_kw"] * electricity_cost

# --- 6. MAIN DASHBOARD HEADER & KPIs ---
st.title("⚡ Datacenter Hardware Dispatch")
if not is_live_db:
    st.caption("🟡 Running on simulated forecast data (Neon secret not detected locally).")
else:
    st.caption("🟢 Connected to live Neon PostgreSQL forecast database.")

col1, col2, col3, col4 = st.columns(4)
col1.metric("Peak Token Demand", f"{df['forecasted_tokens'].max() / 1e6:.1f}M /s")
col2.metric("Peak Active Nodes", f"{df['active_nodes'].max():,}", f"of {total_nodes:,} total")
col3.metric("Total Energy (7d)", f"{df['power_mw'].sum():,.0f} MWh")
col4.metric("Est. Power Cost (7d)", f"${df['hourly_cost_usd'].sum():,.0f}")

st.divider()

# --- 7. TABBED OPERATOR VIEWS ---
tab_demand, tab_dispatch, tab_cost = st.tabs([
    "📈 Token Demand Forecast",
    "🖥️ Fleet Dispatch Schedule",
    "💰 Power & Cost Analysis"
])

with tab_demand:
    st.subheader("Forecasted Token Demand vs. Fleet Capacity")
    fig_demand = go.Figure()
    fig_demand.add_trace(go.Scatter(
        x=df["timestamp"],
        y=df["forecasted_tokens"],
        mode="lines",
        name="Forecasted Demand",
        line=dict(color="#2563EB", width=2.5),
        fill="tozeroy",
        fillcolor="rgba(37, 99, 235, 0.1)"
    ))
    fig_demand.add_hline(
        y=max_fleet_capacity,
        line_dash="dash",
        line_color="#DC2626",
        annotation_text=f"Max Capacity ({utilization_cap}% Cap): {max_fleet_capacity/1e6:.1f}M tok/s"
    )
    fig_demand.update_layout(
        xaxis_title="Time",
        yaxis_title="Tokens / Second",
        hovermode="x unified",
        margin=dict(l=0, r=0, t=20, b=0),
        height=420
    )
    st.plotly_chart(fig_demand, use_container_width=True)

with tab_dispatch:
    st.subheader("Node State Allocation Over Time")
    fig_fleet = px.area(
        df,
        x="timestamp",
        y=["active_nodes", "idle_nodes", "off_nodes"],
        labels={"value": "Number of Nodes", "timestamp": "Time", "variable": "Node State"},
        color_discrete_map={
            "active_nodes": "#10B981",
            "idle_nodes": "#F59E0B",
            "off_nodes": "#64748B"
        }
    )
    fig_fleet.update_layout(
        hovermode="x unified",
        margin=dict(l=0, r=0, t=20, b=0),
        height=420
    )
    st.plotly_chart(fig_fleet, use_container_width=True)

with tab_cost:
    st.subheader("Power Draw (MW) & Hourly Utility Spend")
    c1, c2 = st.columns(2)
    with c1:
        fig_mw = px.line(
            df, x="timestamp", y="power_mw",
            title="Total Facility Power Draw (MW)",
            labels={"power_mw": "Megawatts (MW)", "timestamp": "Time"}
        )
        fig_mw.update_traces(line_color="#7C3AED")
        st.plotly_chart(fig_mw, use_container_width=True)
    with c2:
        fig_cost = px.bar(
            df, x="timestamp", y="hourly_cost_usd",
            title="Hourly Electricity Cost ($ USD)",
            labels={"hourly_cost_usd": "Cost ($)", "timestamp": "Time"}
        )
        fig_cost.update_traces(marker_color="#059669")
        st.plotly_chart(fig_cost, use_container_width=True)

    st.download_button(
        label="⬇️ Export Dispatch Schedule (CSV)",
        data=df.to_csv(index=False).encode("utf-8"),
        file_name="datacenter_dispatch_schedule.csv",
        mime="text/csv"
    )