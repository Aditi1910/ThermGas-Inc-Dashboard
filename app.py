"""ThermGas Inc. facilities dashboard - EPA ECHO data for growth-market and pharmaceutical prospects.

Layout: three tabs (Overview / Growth markets / Pharmaceutical), one map per tab.
Selecting industries in a tab switches its map to prospect-priority shading automatically.
Only active facilities are shown.
"""

from datetime import datetime, timezone

import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

from echo_data import CATEGORY_CODES, load_facilities, rank_prospects

ONE_WEEK = 7 * 24 * 60 * 60  # seconds
pd.set_option("styler.render.max_elements", 2_000_000)  # pharmacy ranking has ~15k rows

# Palette from the ThermGAS client presentation (base theme lives in .streamlit/config.toml)
PURPLE, GREY = "#7A5C99", "#72768A"
GROUP_COLORS = {
    "Semiconductors": "#7A5C99",  # purple
    "Batteries": "#E07B39",  # orange
    "Data centers": "#4E9A5E",  # green
    "Pharmaceutical": "#2F5597",  # blue
}
CATEGORY_GROUP = {
    "Semiconductor Manufacturing": "Semiconductors",
    "Battery Manufacturing": "Batteries",
    "Data Centers": "Data centers",
}  # every other category belongs to "Pharmaceutical"
GROWTH_CATS = list(CATEGORY_GROUP)
PHARMA_CATS = [c for c in CATEGORY_CODES if c not in CATEGORY_GROUP]

TIERS = [
    ("Tier 1 · Top priority", "Primary activity, 3–4 size signs"),
    ("Tier 2 · High", "Primary activity, 1–2 size signs"),
    ("Tier 3 · Moderate", "Primary activity, no size signs"),
    ("Tier 4 · Low", "Industry is a secondary activity"),
]
TIER4_GREY = "#A9ADBB"
CLIENT_GREY = "#D3D5DC"  # existing ThermGAS clients ("New prospects only" filter)

# EPA's 10 regions: (regional office, states/territories, short description)
REGION_INFO: dict[str, tuple[str, str, str]] = {
    "Region 1": ("Boston, MA", "CT, ME, MA, NH, RI, VT",
                 "New England; a major biotech and pharma hub around Boston/Cambridge."),
    "Region 2": ("New York, NY", "NJ, NY, Puerto Rico, U.S. Virgin Islands",
                 "Dense pharma manufacturing corridor in New Jersey and Puerto Rico."),
    "Region 3": ("Philadelphia, PA", "DE, DC, MD, PA, VA, WV",
                 "Mid-Atlantic; home to Northern Virginia's 'Data Center Alley' and Maryland biotech."),
    "Region 4": ("Atlanta, GA", "AL, FL, GA, KY, MS, NC, SC, TN",
                 "Southeast; North Carolina's Research Triangle pharma and fast-growing battery plants."),
    "Region 5": ("Chicago, IL", "IL, IN, MI, MN, OH, WI",
                 "Great Lakes industrial belt; strong pharma, medical-device and EV battery activity."),
    "Region 6": ("Dallas, TX", "AR, LA, NM, OK, TX",
                 "South Central; large Texas semiconductor fabs (Austin, Dallas) and data centers."),
    "Region 7": ("Lenexa, KS (Kansas City)", "IA, KS, MO, NE",
                 "Midwest plains; animal-health and biologics manufacturing corridor."),
    "Region 8": ("Denver, CO", "CO, MT, ND, SD, UT, WY",
                 "Mountains & Plains; Colorado/Utah tech and semiconductor sites."),
    "Region 9": ("San Francisco, CA", "AZ, CA, HI, NV, Pacific territories",
                 "Pacific Southwest; Silicon Valley, Arizona chip fabs, and California biotech."),
    "Region 10": ("Seattle, WA", "AK, ID, OR, WA",
                  "Pacific Northwest; Oregon/Idaho semiconductor fabs and large data centers."),
}


# ---------------------------------------------------------------- helpers
def group_of(categories: list[str]) -> list[str]:
    return sorted({CATEGORY_GROUP.get(c, "Pharmaceutical") for c in categories},
                  key=list(GROUP_COLORS).index)


def tier_of(row: pd.Series) -> int:
    if not row["Primary"]:
        return 3
    if row["SizeSigns"] >= 3:
        return 0
    return 1 if row["SizeSigns"] >= 1 else 2


def tier_color(group: str, tier: int) -> str:
    """Shade of the group's own color: darker = higher priority, grey = Tier 4."""
    if tier == 3:
        return TIER4_GREY
    base = [int(GROUP_COLORS[group][i:i + 2], 16) for i in (1, 3, 5)]
    if tier == 0:
        mixed = [round(c * 0.62) for c in base]
    elif tier == 1:
        mixed = base
    else:
        mixed = [round(c + (255 - c) * 0.5) for c in base]
    return "#" + "".join(f"{c:02X}" for c in mixed)


def rgb(h: str, alpha: int = 200) -> list[int]:
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)] + [alpha]


def dot(color: str, size: int = 10) -> str:
    return (f"<span style='display:inline-block;width:{size}px;height:{size}px;border-radius:50%;"
            f"background:{color};margin-right:5px'></span>")


def cat_label(cat: str) -> str:
    return f"{cat} ({', '.join(CATEGORY_CODES[cat])})"


st.set_page_config(page_title="ThermGas Inc. Facilities Dashboard", page_icon="🏭", layout="wide")


@st.cache_data(ttl=ONE_WEEK, show_spinner="Pulling the latest facility data from EPA ECHO…")
def get_data():
    df, source = load_facilities()
    df = df[df["FacActiveFlag"] == "Y"].reset_index(drop=True)  # active facilities only
    df["Groups"] = df["Categories"].map(group_of)
    ranked = {}
    for cat in CATEGORY_CODES:
        r = rank_prospects(df, cat)
        r["TierIdx"] = r.apply(tier_of, axis=1)
        r["Category"] = cat
        r["CatGroup"] = CATEGORY_GROUP.get(cat, "Pharmaceutical")
        ranked[cat] = r
    # One row per (facility, category), used to pick each map dot's best tier
    ranks_long = pd.concat(
        [r[["RegistryID", "Category", "CatGroup", "Rank", "TierIdx"]] for r in ranked.values()],
        ignore_index=True,
    )
    fetched = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return df, ranked, ranks_long, source, fetched


try:
    data, ranked_by_cat, ranks_long, source, fetched_at = get_data()
except Exception as err:  # noqa: BLE001
    st.error(f"Could not load data from EPA ECHO right now. Please try again later.\n\n{err}")
    st.stop()

# ---------------------------------------------------------------- sidebar (geography, applies to all tabs)
st.sidebar.header("Filters")
regions = sorted(data["FacEPARegion"].unique(), key=lambda r: (len(r), r))
sel_regions = st.sidebar.multiselect("EPA region", regions, placeholder="All regions")
for region in sel_regions:
    if region in REGION_INFO:
        office, states_txt, blurb = REGION_INFO[region]
        with st.sidebar.container(border=True):
            st.markdown(
                f"<span style='color:{PURPLE}'><b>{region} · {office}</b></span>  \n{states_txt}  \n"
                f"<span style='color:{GREY}'><i>{blurb}</i></span>",
                unsafe_allow_html=True,
            )
state_pool = data[data["FacEPARegion"].isin(sel_regions)] if sel_regions else data
sel_states = st.sidebar.multiselect("State", sorted(state_pool["FacState"].unique()), placeholder="All states")
st.sidebar.divider()

# ---- New prospects only: mark existing ThermGAS clients so totals cover new prospects only
fac_labels = (data.dropna(subset=["RegistryID"]).drop_duplicates("RegistryID")
              .set_index("RegistryID")
              .apply(lambda r: f"{r['FacName']} · {r['FacCity']}, {r['FacState']}", axis=1)
              .to_dict())


def load_client_list() -> None:
    """Read an uploaded CSV of clients (FRS Registry ID column, or facility names) into the picker."""
    up = st.session_state.get("clients_upload")
    if up is None:
        return
    try:
        lst = pd.read_csv(up, dtype=str)
    except Exception:  # noqa: BLE001
        st.session_state["clients_msg"] = "Couldn't read that file. Upload a CSV saved from this list."
        return
    id_col = next((c for c in lst.columns if c.strip().lower() in
                   ("frs registry id", "registryid", "registry_id", "registry id")), None)
    if id_col:
        ids = [i.strip() for i in lst[id_col].dropna() if i.strip() in fac_labels]
    else:
        names = {n.strip().upper() for n in lst.iloc[:, 0].dropna()}
        ids = [rid for rid, lab in fac_labels.items() if lab.split(" · ")[0].upper() in names]
    st.session_state["clients"] = sorted(set(st.session_state.get("clients", [])) | set(ids))
    st.session_state["clients_msg"] = f"Loaded {len(ids):,} clients from {up.name}."


if "clients" in st.session_state:  # keep the list while the toggle is off (widget not rendered)
    st.session_state["clients"] = st.session_state["clients"]
new_only = st.sidebar.toggle("New prospects only", key="new_only")
if not new_only:
    st.sidebar.caption("Turn this on to set aside facilities that are already ThermGAS clients. You can "
                       "then search and mark your existing clients; they'll show in grey on the map and "
                       "ranking and won't count toward totals, so you only see new prospects.")
    client_ids: set[str] = set()
else:
    st.sidebar.markdown("**Existing clients**")
    picked = st.sidebar.multiselect(
        "Existing clients", list(fac_labels), key="clients", format_func=fac_labels.get,
        placeholder="Search facility name", label_visibility="collapsed",
    )
    client_ids = set(picked)
    st.sidebar.caption(f"{len(client_ids):,} client{'s' if len(client_ids) != 1 else ''} marked · "
                       "shown in grey")
    save_col, load_col = st.sidebar.columns(2)
    save_col.download_button(
        "Save list",
        pd.DataFrame({"FRS Registry ID": picked,
                      "Facility": [fac_labels[i] for i in picked]}).to_csv(index=False).encode("utf-8"),
        "thermgas_existing_clients.csv", "text/csv", width="stretch",
    )
    with load_col.popover("Load list", width="stretch"):
        st.file_uploader("Client list CSV", type="csv", key="clients_upload", on_change=load_client_list)
    if msg := st.session_state.pop("clients_msg", None):
        st.sidebar.caption(msg)
st.sidebar.divider()
st.sidebar.caption("Showing active facilities only.")
st.sidebar.caption(f"Source: {source}")
st.sidebar.caption(f"Last fetched: {fetched_at} · refreshes automatically every 7 days")


def geo_filter(frame: pd.DataFrame) -> pd.DataFrame:
    if sel_regions:
        frame = frame[frame["FacEPARegion"].isin(sel_regions)]
    if sel_states:
        frame = frame[frame["FacState"].isin(sel_states)]
    return frame


base = geo_filter(data)


# ---------------------------------------------------------------- building blocks
def kpis(df: pd.DataFrame, groups: list[str]) -> None:
    cols = st.columns(2 + len(groups))
    cols[0].metric("Matching facilities", f"{len(df):,}")
    pen = df["FacTotalPenalties"].sum()
    cols[1].metric("Total penalties", f"${pen / 1e6:,.1f}M" if pen >= 1e6 else f"${pen:,.0f}",
                   help=f"${pen:,.0f} in federal penalties over the last 5 years")
    for col, g in zip(cols[2:], groups):
        n = int(df["Groups"].map(lambda gs: g in gs).sum())
        col.markdown(f"<div style='font-size:0.875rem'>{dot(GROUP_COLORS[g])}{g}</div>"
                     f"<div style='font-size:2.25rem;line-height:1.2'>{n:,}</div>",
                     unsafe_allow_html=True)


def draw_map(df: pd.DataFrame, groups: list[str], priority_cats: list[str] | None, key: str) -> None:
    """Industry colors by default; priority shading for `priority_cats` when industries are selected."""
    geo = df.dropna(subset=["FacLat", "FacLong"])
    geo = geo[geo["FacLat"].between(-90, 90) & geo["FacLong"].between(-180, 180)].copy()
    if priority_cats:
        best = (ranks_long[ranks_long["Category"].isin(priority_cats)]
                .sort_values(["TierIdx", "Rank"]).drop_duplicates("RegistryID"))
        geo = geo.merge(best, on="RegistryID", how="inner")
        geo["Group"] = geo["CatGroup"]
        geo["color"] = [rgb(tier_color(g, int(t)), 225) for g, t in zip(geo["Group"], geo["TierIdx"])]
        geo["radius"] = geo["TierIdx"].map({0: 10000, 1: 7000, 2: 4000, 3: 3000})
        geo["Label"] = [f"#{int(r):,} in {c} · {TIERS[int(t)][0]}"
                        for r, c, t in zip(geo["Rank"], geo["Category"], geo["TierIdx"])]
    else:
        geo["Group"] = geo["Groups"].map(lambda gs: next(g for g in gs if g in groups))
        geo["color"] = geo["Group"].map(lambda g: rgb(GROUP_COLORS[g]))
        geo["radius"] = 4500
        geo["Label"] = geo["Group"]
    if priority_cats:
        geo["order"] = 3 - geo["TierIdx"]  # Tier 1 drawn on top
    else:
        geo["order"] = geo["Group"].map({"Pharmaceutical": 0, "Data centers": 1, "Batteries": 2,
                                         "Semiconductors": 3})
    is_client = geo["RegistryID"].isin(client_ids)
    if is_client.any():  # existing clients: light grey, small, drawn underneath
        geo.loc[is_client, "color"] = pd.Series([rgb(CLIENT_GREY, 170)] * int(is_client.sum()),
                                                index=geo.index[is_client])
        geo.loc[is_client, "radius"] = 3000
        geo.loc[is_client, "Label"] = "Existing ThermGAS client"
        geo.loc[is_client, "order"] = -1
    geo = geo.sort_values("order")
    st.pydeck_chart(
        pdk.Deck(
            map_style=None,  # Streamlit's theme-aware basemap
            initial_view_state=pdk.ViewState(latitude=39.5, longitude=-96.5,
                                             zoom=3.2 if not sel_states else 5),
            layers=[pdk.Layer(
                "ScatterplotLayer",
                data=geo[["FacName", "FacCity", "FacState", "Industry", "Label", "FacLat", "FacLong",
                          "color", "radius"]],
                get_position="[FacLong, FacLat]", get_fill_color="color", get_radius="radius",
                radius_min_pixels=2, radius_max_pixels=12, pickable=True,
            )],
            tooltip={"text": "{FacName}\n{FacCity}, {FacState}\n{Label}\n{Industry}"},
        ),
        height=480, key=key,
    )
    if priority_cats:
        shown = sorted({CATEGORY_GROUP.get(c, "Pharmaceutical") for c in priority_cats},
                       key=list(GROUP_COLORS).index)
        legend = " &nbsp;&nbsp; ".join(
            f"{g}: " + "".join(dot(tier_color(g, t)) for t in range(3)) for g in shown
        ) + f" &nbsp;&nbsp; {dot(TIER4_GREY)}Tier 4"
        legend += (f"<br><span style='color:{GREY}'>Prospect priority: darker and bigger = higher "
                   "priority (Tier 1 → Tier 3). Clear the industry filter to see industry colors.</span>")
    else:
        legend = " &nbsp; ".join(dot(GROUP_COLORS[g]) + g for g in groups)
        legend += (f"<br><span style='color:{GREY}'>Select an industry above to see its prospect "
                   "priority on the map.</span>")
    n_clients = int(is_client.sum())
    if n_clients:
        legend = legend.replace("<br>", f" &nbsp;&nbsp; {dot(CLIENT_GREY)}Existing client<br>", 1)
    mapped = f"{len(geo) - n_clients:,} facilities mapped" + (
        f" + {n_clients:,} existing client{'s' if n_clients != 1 else ''} in grey" if n_clients else "")
    st.markdown(legend + f" &nbsp; <span style='color:{GREY}'>· {mapped}</span>",
                unsafe_allow_html=True)


def charts(df: pd.DataFrame, groups: list[str], cats: list[str], key: str) -> None:
    scale = alt.Scale(domain=groups, range=[GROUP_COLORS[g] for g in groups])
    left, right = st.columns(2)
    with left:
        st.markdown("**Facilities by state** (top 15)")
        by_state = (df.assign(Group=df["Groups"].map(lambda gs: next(g for g in gs if g in groups)))
                    .groupby(["FacState", "Group"]).size().reset_index(name="Facilities")
                    .rename(columns={"FacState": "State"}))
        top = by_state.groupby("State")["Facilities"].sum().nlargest(15).index
        st.altair_chart(
            alt.Chart(by_state[by_state["State"].isin(top)]).mark_bar().encode(
                y=alt.Y("State:N", sort="-x", title=None),
                x=alt.X("sum(Facilities):Q", title="Facilities"),
                color=alt.Color("Group:N", scale=scale, legend=alt.Legend(orient="bottom", title=None)),
                tooltip=["State", "Group", "Facilities"],
            ).properties(height=380),
            width="stretch", key=f"{key}_state",
        )
    with right:
        st.markdown("**Facilities by industry**")
        ind = df[["Categories"]].explode("Categories").rename(columns={"Categories": "Industry"})
        ind = ind[ind["Industry"].isin(cats)]
        ind["Group"] = ind["Industry"].map(lambda c: CATEGORY_GROUP.get(c, "Pharmaceutical"))
        ind = ind.groupby(["Industry", "Group"]).size().reset_index(name="Facilities")
        st.altair_chart(
            alt.Chart(ind).mark_bar(cornerRadiusEnd=3).encode(
                x="Facilities:Q",
                y=alt.Y("Industry:N", sort="-x", title=None, axis=alt.Axis(labelLimit=240)),
                color=alt.Color("Group:N", scale=scale, legend=None),
                tooltip=["Industry", "Group", "Facilities"],
            ).properties(height=380),
            width="stretch", key=f"{key}_ind",
        )
        st.caption("A facility with several matching NAICS codes is counted in each of its industries.")


def ranking_section(cats: list[str], key: str) -> None:
    st.subheader("Prospect ranking")
    st.caption("Each active facility is ranked nationally within its industry (1 = strongest prospect). "
               "The region and state filters narrow the list but don't change ranks.")
    with st.expander("How the ranking works"):
        st.markdown(
            "**Size signs (0–4 points)**, one point for each EPA threshold crossed:\n"
            "1. Reports greenhouse gases (25,000+ metric tons CO₂e a year)\n"
            "2. Reports toxic chemical releases (Toxics Release Inventory)\n"
            "3. Is an EPA “major” facility\n"
            "4. Is a large quantity hazardous waste generator (1,000+ kg a month)\n\n"
            "**EPA programs (0–3):** air, water, hazardous waste.\n\n"
            "**Sort order:** (1) facilities whose primary activity is that industry come first, "
            "(2) more size signs, (3) more EPA programs, (4) larger emissions (GHG CO₂e, then TRI "
            "on-site pounds) break ties. Nobody is removed.\n\n"
            "*Primary activity* = the industry's code is the facility's only NAICS code, or EPA's air "
            "or water program lists it as the facility's industry."
        )
    cat = st.selectbox("Industry", cats, key=f"{key}_rankcat", format_func=cat_label)
    group = CATEGORY_GROUP.get(cat, "Pharmaceutical")
    sr = geo_filter(ranked_by_cat[cat])
    sr_client = sr["RegistryID"].isin(client_ids)
    counts = sr.loc[~sr_client, "TierIdx"].value_counts()  # existing clients don't count
    tcols = st.columns(4)
    for i, (name, rule) in enumerate(TIERS):
        tcols[i].markdown(f"{dot(tier_color(group, i), 12)}<b>{name}</b><br><span style='color:{GREY};"
                          f"font-size:0.85em'>{rule}</span><br><span style='font-size:1.4em'>"
                          f"{int(counts.get(i, 0)):,}</span> facilities", unsafe_allow_html=True)
    yn = lambda b: "✓" if b else ""  # noqa: E731
    table = pd.DataFrame({
        "Rank": sr["Rank"],
        "Tier": sr["TierIdx"].map(lambda i: TIERS[i][0]),
        "Facility": sr["FacName"],
        "City": sr["FacCity"],
        "State": sr["FacState"],
        "Primary activity": sr["Primary"].map(yn),
        "Size signs (0–4)": sr["SizeSigns"],
        "GHG reporter": sr["SignGHG"].map(yn),
        "TRI reporter": sr["SignTRI"].map(yn),
        "EPA major": sr["SignMajor"].map(yn),
        "Large haz-waste generator": sr["SignLQG"].map(yn),
        "EPA programs (0–3)": sr["Programs"],
        "GHG (t CO₂e)": sr["GHGCO2Releases"].round(0),
        "TRI on-site releases (lbs)": sr["TRIOnSiteReleases"].round(0),
        "NAICS Codes": sr["FacNAICSCodes"],
        "FRS Registry ID": sr["RegistryID"],
    })
    if client_ids:
        table.insert(2, "Existing client", sr_client.map(yn).values)
        n_cl = int(sr_client.sum())
        if n_cl:
            st.caption(f"{n_cl:,} existing client{'s' if n_cl != 1 else ''} shown in grey and left out "
                       "of the tier counts above. Ranks stay national.")
    colors = {name: tier_color(group, i) for i, (name, _) in enumerate(TIERS)}
    client_rows = set(sr.index[sr_client])
    styled = table.style.apply(
        lambda col: [f"background-color:{colors[v]};color:"
                     f"{'#FFFFFF' if v.startswith(('Tier 1', 'Tier 2')) else '#2D3142'}" for v in col],
        subset=["Tier"],
    ).apply(
        lambda row: ["color:#9A9CA4;background-color:#EEEFF2" if row.name in client_rows else ""
                     for _ in row], axis=1,
    ).format({"GHG (t CO₂e)": "{:,.0f}", "TRI on-site releases (lbs)": "{:,.0f}"})
    st.dataframe(styled, width="stretch", hide_index=True, height=420, key=f"{key}_ranktbl")
    st.download_button(f"Download {cat} ranking as CSV", table.to_csv(index=False).encode("utf-8"),
                       f"ranking_{cat.lower().replace(' ', '_').replace('&', 'and')}.csv", "text/csv",
                       key=f"{key}_rankdl")


def data_table(df: pd.DataFrame, key: str) -> None:
    table = df.assign(**{"Industry group": df["Groups"].map(", ".join)})[
        ["FacName", "Industry group", "Industry", "FacStreet", "FacCity", "FacState", "FacZip",
         "FacCounty", "FacEPARegion", "FacNAICSCodes", "FacComplianceStatus", "FacSNCFlg",
         "FacInspectionCount", "FacFormalActionCount", "FacTotalPenalties", "RegistryID",
         "FacLat", "FacLong"]
    ].rename(columns={
        "FacName": "Facility", "FacStreet": "Street", "FacCity": "City", "FacState": "State",
        "FacZip": "ZIP", "FacCounty": "County", "FacEPARegion": "EPA Region",
        "FacNAICSCodes": "NAICS Codes", "FacComplianceStatus": "Compliance Status",
        "FacSNCFlg": "Significant Non-Compliance", "FacInspectionCount": "Inspections (5 yr)",
        "FacFormalActionCount": "Formal Actions (5 yr)", "FacTotalPenalties": "Total Penalties ($)",
        "RegistryID": "FRS Registry ID", "FacLat": "Latitude", "FacLong": "Longitude",
    })
    with st.expander(f"Facility data ({len(table):,} rows)"):
        st.dataframe(table, width="stretch", hide_index=True, height=400, key=f"{key}_tbl")
        st.download_button("Download as CSV", table.to_csv(index=False).encode("utf-8"),
                           f"{key}_facilities.csv", "text/csv", key=f"{key}_dl")


def market_tab(groups: list[str], cats: list[str], key: str) -> None:
    """One tab: industry filter, KPIs, one map, charts, ranking, data table."""
    df = base[base["Groups"].map(lambda g: any(x in groups for x in g))]
    sel = st.multiselect("Industry", cats, format_func=cat_label, key=f"{key}_inds",
                         placeholder="All industries in this tab · select one to see prospect priority")
    active_cats = sel or cats
    if sel:
        df = df[df["Categories"].map(lambda cs: any(c in sel for c in cs))]
    if sel:  # only the groups the selected industries belong to
        shown_groups = [g for g in groups if g in {CATEGORY_GROUP.get(c, "Pharmaceutical") for c in sel}]
    else:
        shown_groups = groups
    prospects = df[~df["RegistryID"].isin(client_ids)]  # existing clients don't count toward totals
    kpis(prospects, shown_groups)
    if df.empty:
        st.info("No facilities match the current filters.")
        return
    draw_map(df, shown_groups, sel or None, key=f"{key}_map")
    if prospects.empty:
        st.info("Every facility here is marked as an existing client.")
        return
    charts(prospects, shown_groups, active_cats, key)
    ranking_section(active_cats, key)
    data_table(prospects, key)


# ---------------------------------------------------------------- page
st.title("ThermGas Inc. Facilities Dashboard")
st.caption(
    "Active EPA-regulated facilities in growth markets (semiconductors, batteries, data centers) "
    "and pharmaceutical industries, from EPA ECHO."
)

tab_all, tab_growth, tab_pharma = st.tabs(["Overview", "Growth markets", "Pharmaceutical"])
with tab_all:
    market_tab(list(GROUP_COLORS), list(CATEGORY_CODES), "all")
with tab_growth:
    market_tab(["Semiconductors", "Batteries", "Data centers"], GROWTH_CATS, "growth")
with tab_pharma:
    market_tab(["Pharmaceutical"], PHARMA_CATS, "pharma")

st.caption(
    "Data: U.S. EPA Enforcement and Compliance History Online (ECHO), https://echo.epa.gov. "
    "NAICS matching uses code prefixes (e.g. 33591 includes 335911 and 335912)."
)
