"""ThermGas Inc. facilities dashboard - EPA ECHO data for growth-market and pharmaceutical prospects.

Layout: one sticky industry filter (any combination of the 12 industries), KPIs, a priority map,
and Tier 1-4 tabs that combine every selected industry. Only active facilities are shown.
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


# ---------------------------------------------------------------- page: one industry filter + tier tabs
ALL_CATS = list(CATEGORY_CODES)


def pick(cats: list[str]) -> None:
    st.session_state["inds"] = list(cats)


# Sticky industry bar: stays pinned under the top toolbar while the page scrolls
st.markdown(
    """<style>
    div[data-testid="stLayoutWrapper"]:has(> .st-key-industry_bar){position:sticky;top:3.75rem;
      z-index:990;background:#FFFFFF;padding:0.6rem 0 0.4rem;border-bottom:1px solid #ECE6DD;}
    .st-key-industry_bar [data-baseweb="select"] > div > div:first-child{max-height:4.6rem;overflow-y:auto;}
    .st-key-industry_bar [data-testid="stMultiSelectTagsContainer"] > span > span{
      background-color:#2F5597 !important;color:#FFFFFF !important;}
    .st-key-industry_bar [data-baseweb="select"] > div:focus-within{border-color:#2F5597 !important;}
    .st-key-new_only label:has(input:checked) > div:nth-child(2){background-color:#2F5597 !important;}
    </style>""",
    unsafe_allow_html=True,
)

st.title("ThermGas Inc. Facilities Dashboard")
st.caption("Active EPA-regulated facilities in growth markets and pharmaceutical industries, from EPA ECHO.")

with st.container(key="industry_bar"):
    sel = st.multiselect(
        "Industry", ALL_CATS, key="inds",
        format_func=lambda c: f"{c.replace(' Manufacturing', '')} ({', '.join(CATEGORY_CODES[c])})",
        placeholder="All 12 industries · pick any combination",
    )
    with st.container(horizontal=True, gap="small"):
        st.button("All industries", on_click=pick, args=([],), type="tertiary")
        st.button("Growth markets", on_click=pick, args=(GROWTH_CATS,), type="tertiary")
        st.button("All pharmaceutical", on_click=pick, args=(PHARMA_CATS,), type="tertiary")

cats = sel or ALL_CATS
groups = group_of(cats)
df = base[base["Categories"].map(lambda cs: any(c in cats for c in cs))]
prospects = df[~df["RegistryID"].isin(client_ids)]

kpis(prospects, groups)
if df.empty:
    st.info("No facilities match the current filters.")
    st.stop()
draw_map(df, groups, cats, key="map_all")

# ---- one row per (facility, selected industry), with its national rank and tier in that industry
SORT = ["Primary", "SizeSigns", "Programs", "GHGCO2Releases", "TRIOnSiteReleases"]
long = pd.concat([geo_filter(ranked_by_cat[c]) for c in cats], ignore_index=True)
long["IsClient"] = long["RegistryID"].isin(client_ids)
long = long.sort_values(SORT + ["FacName"], ascending=[False] * len(SORT) + [True], na_position="last")
counts = long.loc[~long["IsClient"], "TierIdx"].value_counts()

st.subheader("Prospects by tier")
st.caption(f"{len(cats)} industr{'y' if len(cats) == 1 else 'ies'} selected. A facility in several selected "
           "industries appears once per industry. Ranks are national within each industry.")
yn = lambda b: "✓" if b else ""  # noqa: E731
tabs = st.tabs([f"{name} ({int(counts.get(i, 0)):,})" for i, (name, _) in enumerate(TIERS)])
for i, tab in enumerate(tabs):
    with tab:
        t = long[long["TierIdx"] == i]
        st.markdown(f"<span style='color:{GREY}'>{TIERS[i][1]}</span>", unsafe_allow_html=True)
        if t.empty:
            st.info(f"No {TIERS[i][0].split(' ·')[0]} facilities for the selected industries.")
            continue
        # per-industry counts as colored chips
        by_ind = t[~t["IsClient"]].groupby("Category").size().reindex(cats).dropna().astype(int)
        st.markdown(" &nbsp; ".join(
            f"{dot(tier_color(CATEGORY_GROUP.get(c, 'Pharmaceutical'), i), 11)}{c}: <b>{n:,}</b>"
            for c, n in by_ind.items()), unsafe_allow_html=True)
        # map of just this tier
        g = t.drop_duplicates("RegistryID").dropna(subset=["FacLat", "FacLong"]).copy()
        g = g[g["FacLat"].between(-90, 90) & g["FacLong"].between(-180, 180)]
        g["color"] = [rgb(CLIENT_GREY, 170) if cl else rgb(tier_color(cg, i), 225)
                      for cg, cl in zip(g["CatGroup"], g["IsClient"])]
        g["Label"] = [f"#{int(r):,} in {c}" for r, c in zip(g["Rank"], g["Category"])]
        st.pydeck_chart(pdk.Deck(
            map_style=None,
            initial_view_state=pdk.ViewState(latitude=39.5, longitude=-96.5, zoom=3.2 if not sel_states else 5),
            layers=[pdk.Layer("ScatterplotLayer", data=g[["FacName", "FacCity", "FacState", "Label",
                                                          "FacLat", "FacLong", "color"]],
                              get_position="[FacLong, FacLat]", get_fill_color="color",
                              get_radius=[9000, 7000, 4500, 4000][i], radius_min_pixels=3,
                              radius_max_pixels=12, pickable=True)],
            tooltip={"text": "{FacName}\n{FacCity}, {FacState}\n{Label}"},
        ), height=360, key=f"tiermap_{i}")
        table = pd.DataFrame({
            "Facility": t["FacName"],
            "Industry": t["Category"].str.replace(" Manufacturing", ""),
            "Rank in industry": t["Rank"],
            "City": t["FacCity"],
            "State": t["FacState"],
            "Primary activity": t["Primary"].map(yn),
            "Size signs (0–4)": t["SizeSigns"],
            "GHG reporter": t["SignGHG"].map(yn),
            "TRI reporter": t["SignTRI"].map(yn),
            "EPA major": t["SignMajor"].map(yn),
            "Large haz-waste generator": t["SignLQG"].map(yn),
            "EPA programs (0–3)": t["Programs"],
            "GHG (t CO₂e)": t["GHGCO2Releases"].round(0),
            "TRI on-site releases (lbs)": t["TRIOnSiteReleases"].round(0),
            "NAICS Codes": t["FacNAICSCodes"],
            "FRS Registry ID": t["RegistryID"],
        })
        if client_ids:
            table.insert(1, "Existing client", t["IsClient"].map(yn).values)
        ind_color = {c.replace(" Manufacturing", ""): tier_color(CATEGORY_GROUP.get(c, "Pharmaceutical"), 2)
                     for c in cats}
        cl_rows = set(t.index[t["IsClient"]])
        styled = table.style.apply(
            lambda col: [f"background-color:{ind_color[v]};color:#2D3142" for v in col], subset=["Industry"],
        ).apply(
            lambda row: ["color:#9A9CA4;background-color:#EEEFF2" if row.name in cl_rows else "" for _ in row],
            axis=1,
        ).format({"GHG (t CO₂e)": "{:,.0f}", "TRI on-site releases (lbs)": "{:,.0f}"})
        st.dataframe(styled, width="stretch", hide_index=True, height=420, key=f"tiertbl_{i}")
        st.download_button(f"Download {TIERS[i][0].split(' ·')[0]} as CSV",
                           table.to_csv(index=False).encode("utf-8"),
                           f"tier{i + 1}_prospects.csv", "text/csv", key=f"tierdl_{i}")

with st.expander("Charts: facilities by state and industry"):
    charts(prospects, groups, cats, "demo")
data_table(prospects, "demo")
