"""
DataCo Global - لوحة التحكم في حالات تأخر التسليم
==================================================
لوحة تفاعلية باستخدام Streamlit تعمل على مستودع بيانات سلسلة الإمداد لمشروع BIDM
(`warehouse_bidm.sqlite`، ويتم إنشاؤه بواسطة `etl_build_warehouse.py`).

سؤال العمل الذي تجيب عنه اللوحة
-------------------------------
تعد شركة DataCo Global العملاء بمدة محددة للتوصيل، لكنها تتجاوز هذه المدة في
54.8% من سطور الطلبات. أين تتركز حالات التأخير؟ وما تكلفتها؟ وما الإجراء الذي
يمكن أن يقللها؟

طريقة التشغيل
-------------
    streamlit run app.py

تقرأ اللوحة مستودع البيانات الموجود في المجلد نفسه الذي يوجد به هذا الملف،
ولا تتعامل مطلقًا مع ملف CSV الخام. هناك حقلان لا يظهران عمدًا في أي شاشة:
`actual_shipping_days` والحقل الأصلي `Delivery Status`. فكلاهما يكاد يطابق
هدف التنبؤ بالتأخير تمامًا (بنسبة اتفاق 97.55% و100%)؛ لذلك فإن استخدامهما
كمرشح أو رسم بياني أو مؤشر أداء سيعيد عرض الإجابة بدلًا من تفسيرها.
راجع قسم "ملاحظات البيانات".
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

# --------------------------------------------------------------------------- #
# الإعدادات
# --------------------------------------------------------------------------- #
_HERE = Path(__file__).resolve().parent
_DB_CANDIDATES = [_HERE / "warehouse_bidm.sqlite", _HERE / "bidm" / "warehouse_bidm.sqlite"]
DB_PATH = next((p for p in _DB_CANDIDATES if p.exists()), _DB_CANDIDATES[0])

COLOR_GOOD = "#0F766E"      # تركوازي - تم التسليم في الموعد / حالة جيدة
COLOR_BAD = "#B42318"       # أحمر - تسليم متأخر
COLOR_NEUTRAL = "#1F4E79"   # أزرق داكن - السلسلة الرئيسية
COLOR_BASELINE = "#9AA5B1"  # رمادي - سلسلة المقارنة
PALETTE = ["#1F4E79", "#0F766E", "#B42318", "#B54708", "#5925DC", "#0E7490"]

PLOT_LAYOUT = dict(
    template="plotly_white",
    font=dict(family="Segoe UI, Helvetica, Arial, sans-serif", size=13, color="#1A1A1A"),
    margin=dict(l=60, r=40, t=60, b=50),
    hoverlabel=dict(bgcolor="white", font_size=12),
)

st.set_page_config(
    page_title="DataCo Global - Late Delivery Control Tower",
    page_icon="🚚",
    layout="wide",
    initial_sidebar_state="expanded",
)

# --------------------------------------------------------------------------- #
# الوصول إلى البيانات
# --------------------------------------------------------------------------- #
LOAD_COLUMNS = [
    "source_order_id", "order_date", "year_quarter", "order_year", "order_quarter",
    "segment", "department_name", "category_name", "product_name",
    "market", "region", "country", "shipping_mode", "scheduled_shipping_days",
    "sales", "quantity", "discount_amount", "profit_per_line", "late_delivery_risk",
]


@st.cache_data(show_spinner="Loading the warehouse ...")
def load_warehouse(db_path: str) -> pd.DataFrame:
    """قراءة العرض الموحّد لمخطط النجمة مرة واحدة والاحتفاظ به في الذاكرة.

    تساعد أنواع البيانات التصنيفية في إبقاء إطار البيانات الذي يحتوي على
    180,519 سطرًا بحجم يقارب 80 ميجابايت بدلًا من 250 ميجابايت، وهو أمر مهم
    عند تشغيل التطبيق على خادم Streamlit محدود الموارد.
    """
    con = sqlite3.connect(db_path)
    try:
        df = pd.read_sql_query(
            f"SELECT {', '.join(LOAD_COLUMNS)} FROM v_fact_denormalized", con
        )
    finally:
        con.close()

    df["order_date"] = pd.to_datetime(df["order_date"])
    df["late_flag"] = df["late_delivery_risk"].astype("int8")
    for col in ["year_quarter", "segment", "department_name", "category_name",
                "product_name", "market", "region", "country", "shipping_mode"]:
        df[col] = df[col].astype("category")
    return df


# --------------------------------------------------------------------------- #
# دوال تنسيق البيانات
# --------------------------------------------------------------------------- #
def money(value: float) -> str:
    """تنسيق المبالغ بالدولار الأمريكي بشكل مختصر لبطاقات مؤشرات الأداء، مع وضع إشارة السالب قبل رمز الدولار."""
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1_000_000:
        return f"{sign}${value / 1_000_000:,.2f}M"
    if value >= 1_000:
        return f"{sign}${value / 1_000:,.0f}K"
    return f"{sign}${value:,.0f}"


def pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:,.{digits}f}%"


def delta_pct(current: float, previous: float) -> str | None:
    """حساب نسبة التغير، أو إرجاع None عند عدم وجود قيمة سابقة للمقارنة."""
    if previous is None or pd.isna(previous) or previous == 0:
        return None
    return f"{(current - previous) / abs(previous) * 100:+,.1f}%"


def delta_pp(current_rate: float, previous_rate: float) -> str | None:
    """حساب التغير بالنقاط المئوية لأحد المعدلات."""
    if previous_rate is None or pd.isna(previous_rate):
        return None
    return f"{(current_rate - previous_rate) * 100:+,.1f} pp"


# --------------------------------------------------------------------------- #
# تجميع البيانات
# --------------------------------------------------------------------------- #
def summarise(df: pd.DataFrame) -> dict:
    """حساب جميع الأرقام والمؤشرات الرئيسية في الصفحة من إطار البيانات نفسه."""
    lines = len(df)
    if lines == 0:
        return dict(lines=0, orders=0, sales=0.0, profit=0.0, quantity=0,
                    late_rate=float("nan"), on_time_rate=float("nan"),
                    profit_at_risk=0.0, discount=0.0)
    late = df["late_flag"] == 1
    return dict(
        lines=lines,
        orders=int(df["source_order_id"].nunique()),
        sales=float(df["sales"].sum()),
        profit=float(df["profit_per_line"].sum()),
        quantity=int(df["quantity"].sum()),
        late_rate=float(late.mean()),
        on_time_rate=float(1 - late.mean()),
        profit_at_risk=float(df.loc[late, "profit_per_line"].sum()),
        discount=float(df["discount_amount"].sum()),
    )


def group_rate(df: pd.DataFrame, by: str) -> pd.DataFrame:
    """حساب معدل التأخير وحجم الطلبات والقيم المالية لكل مجموعة في `by`، بدءًا من الأسوأ."""
    out = (
        df.groupby(by, observed=True)
        .agg(lines=("late_flag", "size"),
             late_rate=("late_flag", "mean"),
             sales=("sales", "sum"),
             profit=("profit_per_line", "sum"))
        .reset_index()
        .sort_values("late_rate", ascending=False)
    )
    return out


def trend_frame(df: pd.DataFrame, grain: str) -> pd.DataFrame:
    out = (
        df.groupby(grain, observed=True)
        .agg(lines=("late_flag", "size"),
             late_rate=("late_flag", "mean"),
             sales=("sales", "sum"),
             profit=("profit_per_line", "sum"))
        .reset_index()
        .sort_values(grain)
    )
    return out


# --------------------------------------------------------------------------- #
# الرسوم البيانية
# --------------------------------------------------------------------------- #
def chart_trend(df: pd.DataFrame) -> go.Figure:
    """السؤال الأول: كيف يتغير الربح ومعدل التأخير بمرور الوقت؟"""
    trend = trend_frame(df, "year_quarter")
    fig = make_subplots(specs=[[{"secondary_y": True}]])

    fig.add_trace(
        go.Bar(
            x=trend["year_quarter"], y=trend["profit"],
            name="Profit (USD)",
            marker_color=COLOR_NEUTRAL, opacity=0.85,
            customdata=trend[["sales", "lines"]].to_numpy(),
            hovertemplate=("Quarter %{x}<br>Profit $%{y:,.0f}"
                           "<br>Sales $%{customdata[0]:,.0f}"
                           "<br>Order lines %{customdata[1]:,}<extra></extra>"),
        ),
        secondary_y=False,
    )
    fig.add_trace(
        go.Scatter(
            x=trend["year_quarter"], y=trend["late_rate"] * 100,
            name="Late delivery rate (%)",
            mode="lines+markers",
            line=dict(color=COLOR_BAD, width=3),
            marker=dict(size=9, color=COLOR_BAD, line=dict(color="white", width=1.5)),
            hovertemplate="Quarter %{x}<br>Late rate %{y:.1f}%<extra></extra>",
        ),
        secondary_y=True,
    )
    fig.update_yaxes(title_text="Profit per quarter (USD)", secondary_y=False,
                     tickformat="$,.0f", gridcolor="#E8EDF2")
    fig.update_yaxes(title_text="Late delivery rate (%)", secondary_y=True,
                     ticksuffix="%", range=[0, 100], showgrid=False)
    fig.update_xaxes(title_text="Quarter", tickangle=-45)
    fig.update_layout(
        **{**PLOT_LAYOUT, "margin": dict(l=60, r=40, t=112, b=50)},
        title=dict(text="Profit and late delivery rate by quarter", x=0, xanchor="left", y=0.97),
        legend=dict(orientation="h", yanchor="bottom", y=1.11, x=0),
        bargap=0.35,
    )
    return fig


def chart_shipping_mode(df: pd.DataFrame, all_modes: list[str],
                        baseline_df: pd.DataFrame) -> go.Figure:
    """السؤال الثاني: هل يرتبط معدل التأخير بطريقة الشحن التي تم بيعها للعميل؟"""
    current = group_rate(df, "shipping_mode").set_index("shipping_mode")
    baseline = group_rate(baseline_df, "shipping_mode").set_index("shipping_mode")

    modes = [m for m in all_modes if m in current.index or m in baseline.index]
    # يرسم Plotly أول شريط أفقي في الأسفل؛ لذلك نعكس الترتيب لعرض أسوأ نتيجة في الأعلى.
    modes = sorted(modes, key=lambda m: baseline["late_rate"].get(m, 0))
    cur_vals = [current["late_rate"].get(m, float("nan")) * 100 for m in modes]
    base_vals = [baseline["late_rate"].get(m, float("nan")) * 100 for m in modes]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=modes, x=cur_vals, orientation="h", name="Current filters",
            marker_color=COLOR_BAD,
            text=[f"{v:.1f}%" if v == v else "no lines" for v in cur_vals],
            textposition="outside", cliponaxis=False,
            hovertemplate="%{y}<br>Late rate %{x:.1f}%<extra>Current filters</extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            y=modes, x=base_vals, orientation="h", name="All data (baseline)",
            marker_color=COLOR_BASELINE, opacity=0.55,
            hovertemplate="%{y}<br>Late rate %{x:.1f}%<extra>All data</extra>",
        )
    )
    fig.update_layout(
        **PLOT_LAYOUT,
        title="Late delivery rate by shipping mode",
        barmode="group",
        xaxis=dict(title="Late delivery rate (%)", ticksuffix="%", range=[0, 110]),
        yaxis=dict(title="Shipping mode (promised window)"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
    )
    return fig


def chart_market(df: pd.DataFrame, date_span: pd.DataFrame) -> go.Figure:
    """السؤال الثالث: هل يرتبط التأخير بالموقع الجغرافي أم بمدة التوصيل الموعودة؟"""
    by_market = group_rate(df, "market").sort_values("late_rate")
    overall = float(date_span["late_flag"].mean()) * 100

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=by_market["market"], x=by_market["late_rate"] * 100,
            orientation="h", name="Selected markets",
            marker=dict(color=COLOR_NEUTRAL, opacity=0.9),
            text=[f"{v * 100:.1f}%" for v in by_market["late_rate"]],
            textposition="outside", cliponaxis=False,
            customdata=by_market[["lines", "profit"]].to_numpy(),
            hovertemplate=("%{y}<br>Late rate %{x:.1f}%"
                           "<br>Order lines %{customdata[0]:,}"
                           "<br>Profit $%{customdata[1]:,.0f}<extra></extra>"),
        )
    )
    fig.add_vline(
        x=overall, line_dash="dash", line_color=COLOR_BAD, line_width=2,
        annotation_text=f"All markets, same dates: {overall:.1f}%",
        annotation_position="top",
        annotation_font=dict(color=COLOR_BAD),
    )
    fig.update_layout(
        **PLOT_LAYOUT,
        title="Late delivery rate by market",
        xaxis=dict(title="Late delivery rate (%)", ticksuffix="%",
                   range=[0, min(100, by_market["late_rate"].max() * 100 + 15)]),
        yaxis=dict(title="Market"),
        showlegend=False,
        height=420,
    )
    return fig


def chart_drilldown(df: pd.DataFrame) -> go.Figure:
    """السؤال الرابع: الانتقال من القسم إلى الفئة ثم المنتج، مع عرض الربح ومعدل التأخير."""
    levels = [
        ("department_name", []),
        ("category_name", ["department_name"]),
        ("product_name", ["department_name", "category_name"]),
    ]
    ids, labels, parents, values, rates, profits, lines = [], [], [], [], [], [], []

    for level_col, parent_cols in levels:
        keys = parent_cols + [level_col]
        agg = (
            df.groupby(keys, observed=True)
            .agg(sales=("sales", "sum"),
                 profit=("profit_per_line", "sum"),
                 rate=("late_flag", "mean"),
                 n=("late_flag", "size"))
            .reset_index()
        )
        for _, row in agg.iterrows():
            node_id = " | ".join(str(row[c]) for c in keys)
            parent_id = " | ".join(str(row[c]) for c in parent_cols) if parent_cols else ""
            ids.append(node_id)
            labels.append(str(row[level_col]))
            parents.append(parent_id)
            values.append(float(row["sales"]))
            rates.append(float(row["rate"]) * 100)
            profits.append(float(row["profit"]))
            lines.append(int(row["n"]))

    customdata = list(zip(profits, lines))
    fig = go.Figure(
        go.Treemap(
            ids=ids, labels=labels, parents=parents, values=values,
            branchvalues="total",
            marker=dict(
                colors=rates,
                colorscale=[[0, COLOR_GOOD], [0.5, "#F5C000"], [1, COLOR_BAD]],
                cmin=0, cmax=100,
                colorbar=dict(title="Late rate<br>(%)", ticksuffix="%"),
                line=dict(color="white", width=1.5),
            ),
            customdata=customdata,
            texttemplate="%{label}<br>%{color:.0f}% late",
            hovertemplate=("<b>%{label}</b><br>Sales $%{value:,.0f}"
                           "<br>Profit $%{customdata[0]:,.0f}"
                           "<br>Order lines %{customdata[1]:,}"
                           "<br>Late rate %{color:.1f}%<extra></extra>"),
            tiling=dict(pad=2),
        )
    )
    fig.update_layout(
        **PLOT_LAYOUT,
        title="Drill-down: department to category to product (size = sales, colour = late rate)",
        height=560,
    )
    return fig


# --------------------------------------------------------------------------- #
# إنشاء الرؤى والتحليلات
# --------------------------------------------------------------------------- #
def build_insight(df: pd.DataFrame) -> str:
    """إنشاء جملتين أو ثلاث جمل اعتمادًا على البيانات المعروضة حاليًا على الشاشة."""
    if df.empty:
        return ""

    by_mode = group_rate(df, "shipping_mode")
    worst, best = by_mode.iloc[0], by_mode.iloc[-1]
    mode_gap = (by_mode["late_rate"].max() - by_mode["late_rate"].min()) * 100
    late_profit = float(df.loc[df["late_flag"] == 1, "profit_per_line"].sum())
    total_profit = float(df["profit_per_line"].sum())
    risk_share = late_profit / total_profit if total_profit else float("nan")

    if len(by_mode) == 1:
        mode_sentence = (
            f"**{worst['shipping_mode']}** is late on {pct(worst['late_rate'])} of its "
            f"{int(worst['lines']):,} order lines. Select more than one shipping mode to "
            f"compare it against the others."
        )
    else:
        ratio = worst["late_rate"] / best["late_rate"] if best["late_rate"] else float("nan")
        mode_sentence = (
            f"**{worst['shipping_mode']}** is late on {pct(worst['late_rate'])} of its "
            f"{int(worst['lines']):,} order lines, {ratio:.1f}x the {pct(best['late_rate'])} "
            f"rate of {best['shipping_mode']}, so the broken promise follows the shipping mode "
            f"that was sold rather than the destination."
        )
    parts = [mode_sentence]

    by_market = group_rate(df, "market")
    if len(by_market) > 1 and len(by_mode) > 1:
        spread = (by_market["late_rate"].max() - by_market["late_rate"].min()) * 100
        parts.append(
            f"Across markets the late rate spans only {spread:.1f} points "
            f"({pct(by_market['late_rate'].min())} in {by_market.iloc[-1]['market']} to "
            f"{pct(by_market['late_rate'].max())} in {by_market.iloc[0]['market']}), "
            f"against a {mode_gap:.0f}-point gap between shipping modes."
        )

    trend = trend_frame(df, "year_quarter")
    if len(trend) > 1:
        parts.append(
            f"The rate moved from {pct(trend['late_rate'].iloc[0])} in "
            f"{trend['year_quarter'].iloc[0]} to {pct(trend['late_rate'].iloc[-1])} in "
            f"{trend['year_quarter'].iloc[-1]}, so it is structural rather than one bad quarter."
        )

    parts.append(
        f"Late lines carry {money(late_profit)} of profit, {risk_share * 100:.0f}% of the "
        f"{money(total_profit)} in view."
    )
    return " ".join(parts)


def render_bold(text: str) -> str:
    """تحويل **x** إلى <strong>x</strong> حتى يظهر النص العريض بتنسيق صحيح داخل بطاقة HTML."""
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)


# --------------------------------------------------------------------------- #
# عوامل التصفية في الشريط الجانبي
# --------------------------------------------------------------------------- #
st.title("DataCo Global — Late Delivery Control Tower")
st.caption(
    "Supply-chain data warehouse · 180,519 order lines · Jan 2015 – Jan 2018 · "
    "5 markets · 4 shipping modes"
)

df_all = load_warehouse(str(DB_PATH))

date_min = df_all["order_date"].min().date()
date_max = df_all["order_date"].max().date()

with st.sidebar:
    st.header("Filters")
    st.caption("Every card and chart below follows these filters.")

    date_range = st.date_input(
        "Order date range",
        value=(date_min, date_max),
        min_value=date_min,
        max_value=date_max,
        help="Compared against the previous period of the same length.",
    )

    markets = sorted(df_all["market"].unique().tolist())
    sel_markets = st.multiselect("Market", markets, default=markets,
                                 help="Empty selection means all markets.")

    modes = (
        df_all.groupby("shipping_mode", observed=True)["scheduled_shipping_days"]
        .max().sort_values().index.tolist()
    )
    sel_modes = st.multiselect("Shipping mode", modes, default=modes,
                               help="Empty selection means all modes.")

    segments = sorted(df_all["segment"].unique().tolist())
    sel_segments = st.multiselect("Customer segment", segments, default=segments,
                                  help="Empty selection means all segments.")

    departments = sorted(df_all["department_name"].unique().tolist())
    sel_depts = st.multiselect("Department", departments, default=[],
                               help="Leave empty for every department. Drives the category list below.")
    dept_scope = sel_depts if sel_depts else departments
    categories = sorted(
        df_all.loc[df_all["department_name"].isin(dept_scope), "category_name"]
        .unique().tolist()
    )
    sel_cats = st.multiselect("Category", categories, default=[],
                              help="Leave empty for every category in the chosen departments.")

    st.divider()
    st.caption(
        "Target field: `late_delivery_risk` (1 = the line was delivered after the "
        "promised window)."
    )

# --------------------------------------------------------------------------- #
# تطبيق عوامل التصفية
# --------------------------------------------------------------------------- #
if isinstance(date_range, (tuple, list)):
    start = date_range[0]
    end = date_range[1] if len(date_range) > 1 else date_range[0]
else:                                    # في حالة اختيار تاريخ واحد فقط
    start = end = date_range

use_markets = sel_markets or markets
use_modes = sel_modes or modes
use_segments = sel_segments or segments
use_cats = sel_cats if sel_cats else categories

mask = (
    df_all["order_date"].between(pd.Timestamp(start), pd.Timestamp(end))
    & df_all["market"].isin(use_markets)
    & df_all["shipping_mode"].isin(use_modes)
    & df_all["segment"].isin(use_segments)
    & df_all["department_name"].isin(dept_scope)
    & df_all["category_name"].isin(use_cats)
)
df = df_all.loc[mask]

# --------------------------------------------------------------------------- #
# حالة عدم وجود بيانات
# --------------------------------------------------------------------------- #
if df.empty:
    st.warning("No order lines match this filter combination.", icon="⚠️")
    st.markdown(
        "Nothing in the warehouse covers **"
        f"{start:%d %b %Y} → {end:%d %b %Y}** for "
        f"{', '.join(use_markets)} · {', '.join(use_modes)} · "
        f"{', '.join(use_segments)} · "
        f"{', '.join(dept_scope) if sel_depts else 'all departments'}"
        f"{' · ' + ', '.join(use_cats) if sel_cats else ''}. "
    )
    st.markdown(
        "Widen the date range, re-select a market, shipping mode, segment or department, "
        "or clear the category list to bring the data back. Every card and chart is hidden "
        "rather than showing a misleading zero."
    )
    st.stop()

# --------------------------------------------------------------------------- #
# فترة المقارنة
# --------------------------------------------------------------------------- #
span_days = (pd.Timestamp(end) - pd.Timestamp(start)).days + 1
prev_end = pd.Timestamp(start) - pd.Timedelta(days=1)
prev_start = prev_end - pd.Timedelta(days=span_days - 1)

prev_mask = (
    df_all["order_date"].between(prev_start, prev_end)
    & df_all["market"].isin(use_markets)
    & df_all["shipping_mode"].isin(use_modes)
    & df_all["segment"].isin(use_segments)
    & df_all["department_name"].isin(dept_scope)
    & df_all["category_name"].isin(use_cats)
)
df_prev = df_all.loc[prev_mask]

cur = summarise(df)
has_prev = not df_prev.empty
prev = summarise(df_prev) if has_prev else None
date_span = df_all.loc[df_all["order_date"].between(pd.Timestamp(start), pd.Timestamp(end))]

# --------------------------------------------------------------------------- #
# بطاقات مؤشرات الأداء الرئيسية
# --------------------------------------------------------------------------- #
st.subheader("Headline numbers")
st.caption(
    f"Order lines ordered {start:%d %b %Y} to {end:%d %b %Y} "
    f"({span_days:,} days)"
    + (f" · delta vs {prev_start:%d %b %Y} to {prev_end:%d %b %Y}" if has_prev
       else " · no earlier period of the same length exists in the warehouse, so deltas are hidden")
)

row1 = st.columns(4)
row1[0].metric("Order lines", f"{cur['lines']:,}",
               delta_pct(cur["lines"], prev["lines"]) if has_prev else None,
               help="Grain of the fact table: one row per product on an order.")
row1[1].metric("Orders", f"{cur['orders']:,}",
               delta_pct(cur["orders"], prev["orders"]) if has_prev else None,
               help="Distinct order ids (2.7 lines per order on average).")
row1[2].metric("Sales", money(cur["sales"]),
               delta_pct(cur["sales"], prev["sales"]) if has_prev else None,
               help="Gross line sales, quantity x unit price, before discount.")
row1[3].metric("Profit", money(cur["profit"]),
               delta_pct(cur["profit"], prev["profit"]) if has_prev else None,
               help="Profit per order line, summed at line grain.")

row2 = st.columns(4)
row2[0].metric("Late delivery rate", pct(cur["late_rate"]),
               delta_pp(cur["late_rate"], prev["late_rate"]) if has_prev else None,
               delta_color="inverse",
               help="Share of order lines delivered after the promised window.")
row2[1].metric("On-time rate", pct(cur["on_time_rate"]),
               delta_pp(cur["on_time_rate"], prev["on_time_rate"]) if has_prev else None,
               help="1 minus the late rate.")
row2[2].metric("Profit at risk (late lines)", money(cur["profit_at_risk"]),
               delta_pct(cur["profit_at_risk"], prev["profit_at_risk"]) if has_prev else None,
               delta_color="inverse",
               help="Profit booked on the lines that broke the promise.")
row2[3].metric("Average discount",
               pct(cur["discount"] / cur["sales"]) if cur["sales"] else "n/a",
               delta_pp(cur["discount"] / cur["sales"], prev["discount"] / prev["sales"])
               if has_prev and prev["sales"] else None,
               delta_color="inverse",
               help="Discount amount as a share of gross sales.")

# --------------------------------------------------------------------------- #
# التحليل التلقائي
# --------------------------------------------------------------------------- #
st.markdown(
    f"""
    <div style="background:#F2F6FA;border-left:5px solid #1F4E79;padding:14px 18px;
                border-radius:6px;margin:8px 0 4px 0;">
      <div style="font-size:12px;letter-spacing:.08em;text-transform:uppercase;
                  color:#1F4E79;font-weight:600;margin-bottom:6px;">
        What the current selection says
      </div>
      <div style="font-size:15px;line-height:1.55;color:#1A1A1A;">
        {render_bold(build_insight(df))}
      </div>
    </div>
    """,
    unsafe_allow_html=True,
)

# --------------------------------------------------------------------------- #
# الرسوم البيانية
# --------------------------------------------------------------------------- #
st.subheader("Where the promise breaks")

left, right = st.columns(2)
with left:
    st.plotly_chart(chart_trend(df), width="stretch")
with right:
    st.plotly_chart(chart_shipping_mode(df, modes, df_all), width="stretch")

left2, right2 = st.columns(2)
with left2:
    st.plotly_chart(chart_market(df, date_span), width="stretch")
with right2:
    by_market_table = group_rate(df, "market").copy()
    by_market_table["late_rate"] = (by_market_table["late_rate"] * 100).round(1)
    by_market_table["profit_share"] = (
        by_market_table["profit"] / by_market_table["profit"].sum() * 100
    ).round(1)
    st.markdown("**Market comparison, numbers behind the chart**")
    st.dataframe(
        by_market_table.rename(columns={
            "market": "Market", "lines": "Order lines", "late_rate": "Late rate (%)",
            "sales": "Sales (USD)", "profit": "Profit (USD)",
            "profit_share": "Share of profit (%)",
        }).set_index("Market"),
        width="stretch", height=260,
        column_config={
            "Sales (USD)": st.column_config.NumberColumn(format="$%.0f"),
            "Profit (USD)": st.column_config.NumberColumn(format="$%.0f"),
            "Order lines": st.column_config.NumberColumn(format="%d"),
        },
    )

st.plotly_chart(chart_drilldown(df), width="stretch")
st.caption(
    "Click a department to drill into its categories, then a category to reach products. "
    "Size is sales in USD, colour is the late delivery rate, hover gives profit and line count."
)

# --------------------------------------------------------------------------- #
# تصدير البيانات والملاحظات
# --------------------------------------------------------------------------- #
st.subheader("Download the filtered data")
export_cols = {
    "source_order_id": "order_id", "order_date": "order_date",
    "year_quarter": "quarter", "segment": "segment",
    "department_name": "department", "category_name": "category",
    "product_name": "product", "market": "market", "region": "region",
    "country": "country", "shipping_mode": "shipping_mode",
    "scheduled_shipping_days": "promised_days", "sales": "sales",
    "quantity": "quantity", "discount_amount": "discount",
    "profit_per_line": "profit", "late_flag": "late_delivery_risk",
}
export = df[list(export_cols)].rename(columns=export_cols).copy()
export["order_date"] = export["order_date"].dt.strftime("%Y-%m-%d")

dl_col, note_col = st.columns([1, 2])
with dl_col:
    st.download_button(
        f"Download CSV ({len(export):,} lines)",
        data=export.to_csv(index=False).encode("utf-8"),
        file_name=f"dataco_filtered_{start:%Y%m%d}_{end:%Y%m%d}.csv",
        mime="text/csv",
    )
with note_col:
    st.caption(
        "Exactly the rows and columns behind the cards and charts above, with the "
        "leakage fields excluded."
    )

with st.expander("Data notes: definitions, grain and the two fields we never chart"):
    st.markdown(
        f"""
**Grain.** `fact_order_lines` holds one row per product on an order
({cur['lines']:,} rows in view, {cur['orders']:,} orders, {cur['lines'] / max(cur['orders'], 1):.2f} lines per order).
Sales and profit are summed at that grain.

**Target.** `late_delivery_risk` is 1 when the line was delivered after the promised
window. It is 1 on {cur['late_rate'] * 100:.1f}% of the lines in view.

**Never used as a filter, KPI or feature.** `actual_shipping_days`
(real shipping days) and the source `Delivery Status` both reproduce the target:
(actual > promised) agrees with the target on 97.55% of rows, and the class
`Late delivery` holds every positive row and nothing else. Charting either would
restate the answer. They stay in the warehouse for audit only.

**Measures.** Sales = quantity x unit price, before discount. Profit = profit per
order line, summed at line grain (`benefit_per_order` is the same number and is
never added to it). Profit at risk = profit on the lines that were late.

**Schema.** Star schema with a snowflake branch:
`fact_order_lines` -> `dim_date` (two roles: order and ship date), `dim_customer`,
`dim_product` -> `dim_category` -> `dim_department`, `dim_geography`
(market/region/country/state/city path), `dim_shipping_mode`, `dim_order_status`,
`dim_payment_type`.

**Source.** DataCo SMART Supply Chain for Big Data Analysis, Mendeley Data,
DOI 10.17632/8x2fvg2k6.5, CC BY 4.0. sha256 of the raw CSV:
`fa6d022ed437155e1a2f0378710602848703c8a7f203f7ff5d77805bf8480aa6`.
"""
    )

st.divider()
st.caption(
    "Built from `warehouse_bidm.sqlite` (ETL: `etl_build_warehouse.py`). "
    "Charts: Plotly. Interface: Streamlit."
)
