"""ThermGAS Prospect Radar (ThermGas Inc. facilities dashboard) - EPA ECHO data for growth-market and pharmaceutical prospects.

Layout: one sticky industry filter (any combination of the 12 industries), KPI cards, a priority map,
facilities-by-state and by-industry charts, and a prospect ranking whose Tier 1-4 cards act as
multi-select filters. Only active facilities are shown.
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


st.set_page_config(page_title="ThermGAS Prospect Radar", page_icon="📡", layout="wide")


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
    .kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:.4rem 0 1rem}
    .kpi{background:#F7F4EF;border-radius:12px;padding:14px 16px;border-top:4px solid var(--c)}
    .kpi .lab{font-size:.8rem;color:#72768A}
    .st-key-sign_sel button[aria-pressed="true"]{background:#2F5597 !important;border-color:#2F5597 !important}
    .st-key-sign_sel button[aria-pressed="true"] *{color:#FFFFFF !important}
    .kpi .val{font-size:1.85rem;font-weight:600;color:#2D3142;line-height:1.2;margin-top:4px}
    .tcard{border:1.5px solid #E6E2DB;border-radius:10px;padding:12px 14px;transition:background .15s,border-color .15s;
      height:100%;color:#31333F}
    .tcard .n{display:flex;align-items:center;gap:8px;font-size:1.05rem;font-weight:600}
    .tcard .dt{width:12px;height:12px;border-radius:50%;display:inline-block}
    .tcard .d{display:block;font-size:.85rem;color:#808495;margin:4px 0 6px}
    .tcard .c{font-size:1.45rem}.tcard .c small{font-size:1rem}
    .tcard.on .d{color:inherit;opacity:.85}.tcard.on .dt{background:#fff !important}
    div[class*="st-key-tiercard_"]{position:relative;margin-bottom:6px}
    div[class*="st-key-tiercard_"]:hover .tcard{border-color:#808495}
    div[class*="st-key-tiercard_"] [data-testid="stElementContainer"]:has([data-testid="stButton"]){
      position:absolute !important;inset:0;z-index:2;width:100% !important;height:100% !important;margin:0}
    div[class*="st-key-tiercard_"] [data-testid="stButton"]{width:100%;height:100%;margin:0}
    div[class*="st-key-tiercard_"] [data-testid="stButton"] button{width:100%;height:100%;opacity:0;cursor:pointer}
    .tier-hint{font-size:.85rem;color:#808495}.tier-hint b{color:#31333F}
    @media (max-width:1100px){
      div[data-testid="stHorizontalBlock"]:has(.st-key-tiercard_0){flex-wrap:wrap;row-gap:14px}
      div[data-testid="stHorizontalBlock"]:has(.st-key-tiercard_0) > div{min-width:calc(50% - 1rem) !important;
        flex:1 1 calc(50% - 1rem) !important}}
    .chip{display:inline-block;border-radius:999px;padding:3px 10px;font-size:.8rem;margin:0 6px 6px 0;
      background:#F1EFE8;color:#2D3142}
    </style>""",
    unsafe_allow_html=True,
)

st.title("📡 ThermGAS Prospect Radar")
st.markdown("#### *Where are the biggest energy users hiding?*")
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
if df.empty:
    st.info("No facilities match the current filters.")
    st.stop()

# ---- one row per (facility, selected industry), with its national rank and tier in that industry
SORT = ["Primary", "SizeSigns", "Programs", "GHGCO2Releases", "TRIOnSiteReleases"]
long = pd.concat([geo_filter(ranked_by_cat[c]) for c in cats], ignore_index=True)
long["IsClient"] = long["RegistryID"].isin(client_ids)
long = long.sort_values(SORT + ["FacName"], ascending=[False] * len(SORT) + [True], na_position="last")
counts = long.loc[~long["IsClient"], "TierIdx"].value_counts()

# ---- KPI cards
pen = prospects["FacTotalPenalties"].sum()
cards = [
    ("Matching facilities", f"{len(prospects):,}", "#2D3142"),
    ("Total penalties (5 yr)", f"${pen / 1e6:,.1f}M" if pen >= 1e6 else f"${pen:,.0f}", "#72768A"),
]
for g in groups:
    cards.append((g, f"{int(prospects['Groups'].map(lambda gs: g in gs).sum()):,}", GROUP_COLORS[g]))
st.markdown("<div class='kpi-grid'>" + "".join(
    f"<div class='kpi' style='--c:{color}'><div class='lab'>{dot(color, 9)}{lab}</div>"
    f"<div class='val'>{val}</div></div>"
    for lab, val, color in cards) + "</div>", unsafe_allow_html=True)

draw_map(df, groups, cats, key="map_all")
charts(prospects, groups, cats, "main")

# ---- Prospect ranking: tier cards act as multi-select filters for one ranking table
TIER_BG = ["#1E3170", "#3F5FAE", "#A9B9DD", "#DCE3F0"]
TIER_FG = ["#FFFFFF", "#FFFFFF", "#1A2240", "#1A2240"]
TIER_NAME = ["Top priority", "High", "Moderate", "Low"]
TIER_RULE = ["Primary activity, 3–4 size signs", "Primary activity, 1–2 size signs",
             "Primary activity, no size signs", "Industry is a secondary activity"]
st.session_state.setdefault("tier_sel", [])


def toggle_tier(i: int) -> None:
    cur = set(st.session_state["tier_sel"])
    cur.symmetric_difference_update({i})
    st.session_state["tier_sel"] = sorted(cur)


def clear_tiers() -> None:
    st.session_state["tier_sel"] = []


st.subheader("Prospect ranking")
st.caption("Each active facility is ranked nationally within its industry (1 = strongest prospect). "
           "Click a tier to filter the list below.")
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

sel_tiers = st.session_state["tier_sel"]
for i, col in enumerate(st.columns(4)):
    on = i in sel_tiers
    style = f"background:{TIER_BG[i]};border-color:{TIER_BG[i] if i < 3 else '#B9C2D6'};color:{TIER_FG[i]}" if on else ""
    dot_style = f"background:{TIER_BG[i]}" + (";border:1px solid #B9C2D6" if i == 3 else "")
    with col.container(key=f"tiercard_{i}"):
        st.markdown(
            f"<div class='tcard{' on' if on else ''}' style='{style}'>"
            f"<span class='n'><span class='dt' style='{dot_style}'></span>Tier {i + 1} · {TIER_NAME[i]}</span>"
            f"<span class='d'>{TIER_RULE[i]}</span>"
            f"<span class='c'>{int(counts.get(i, 0)):,} <small>facilities</small></span></div>",
            unsafe_allow_html=True)
        st.button(f"Toggle Tier {i + 1}", key=f"tierbtn_{i}", on_click=toggle_tier, args=(i,))

SIGNS = {"GHG reporter": "SignGHG", "TRI reporter": "SignTRI", "EPA major": "SignMajor",
         "Large haz-waste generator": "SignLQG"}
sel_signs = st.pills("Only show facilities with a ✓ in", list(SIGNS), selection_mode="multi", key="sign_sel",
                     help="Pick one or more size signs. Facilities must have a ✓ in every sign you pick.") or []
shown = long[long["TierIdx"].isin(sel_tiers)] if sel_tiers else long
for sg in sel_signs:
    shown = shown[shown[SIGNS[sg]].astype(bool)]
filtered = bool(sel_tiers or sel_signs)
n_shown = int((~shown["IsClient"]).sum())
hint_col, btn_col = st.columns([3, 1.2], vertical_alignment="center")
sign_txt = (" with ✓ " + " + ".join(sel_signs)) if sel_signs else ""
if sel_tiers:
    hint_col.markdown(f"<span class='tier-hint'>Showing <b>{' + '.join(f'Tier {i + 1}' for i in sel_tiers)}</b>"
                      f"{sign_txt} · {n_shown:,} facilities, ranked from 1</span>", unsafe_allow_html=True)
elif sel_signs:
    hint_col.markdown(f"<span class='tier-hint'>Showing <b>all tiers</b>{sign_txt} · {n_shown:,} facilities, "
                      "ranked from 1</span>", unsafe_allow_html=True)
else:
    hint_col.markdown(f"<span class='tier-hint'>Showing <b>all tiers</b> · {n_shown:,} facilities · "
                      "click a tier to filter</span>", unsafe_allow_html=True)
btn_col.button("Show all tiers", on_click=clear_tiers, width="stretch")

yn = lambda b: "✓" if b else ""  # noqa: E731
multi = len(cats) > 1
table = pd.DataFrame({
    "Rank": range(1, len(shown) + 1) if filtered else shown["Rank"].astype(int).values,
    "Tier": shown["TierIdx"].map(lambda i: f"Tier {i + 1} · {TIER_NAME[i]}").values,
    "Facility": shown["FacName"].values,
    "Industry": shown["Category"].str.replace(" Manufacturing", "").values,
    "National rank": shown["Rank"].astype(int).values,
    "City": shown["FacCity"].values,
    "State": shown["FacState"].values,
    "Primary activity": shown["Primary"].map(yn).values,
    "Size signs (0–4)": shown["SizeSigns"].astype(int).values,
    "GHG reporter": shown["SignGHG"].map(yn).values,
    "TRI reporter": shown["SignTRI"].map(yn).values,
    "EPA major": shown["SignMajor"].map(yn).values,
    "Large haz-waste generator": shown["SignLQG"].map(yn).values,
    "EPA programs (0–3)": shown["Programs"].astype(int).values,
    "GHG (t CO₂e)": shown["GHGCO2Releases"].round(0).values,
    "TRI on-site releases (lbs)": shown["TRIOnSiteReleases"].round(0).values,
    "NAICS Codes": shown["FacNAICSCodes"].values,
    "FRS Registry ID": shown["RegistryID"].values,
})
if not filtered:
    table = table.drop(columns="National rank")
if not multi:
    table = table.drop(columns=["Industry"] + (["National rank"] if "National rank" in table else []))
if client_ids:
    table.insert(3, "Existing client", shown["IsClient"].map(yn).values)
tier_css = {f"Tier {i + 1} · {TIER_NAME[i]}": f"background-color:{TIER_BG[i]};color:{TIER_FG[i]}" for i in range(4)}
cl_rows = set(table.index[shown["IsClient"].values])
styled = table.style.apply(lambda col: [tier_css[v] for v in col], subset=["Tier"]).apply(
    lambda row: ["color:#9A9CA4;background-color:#EEEFF2" if row.name in cl_rows else "" for _ in row], axis=1,
).format({"GHG (t CO₂e)": "{:,.0f}", "TRI on-site releases (lbs)": "{:,.0f}"})
st.dataframe(styled, width="stretch", hide_index=True, height=440,
             key=f"rank_tbl_{'-'.join(map(str, sel_tiers)) or 'all'}_{'-'.join(SIGNS[x] for x in sel_signs)}")  # new key = back to top on filter change
scope = (" + ".join(f"Tier {i + 1}" for i in sel_tiers) + " of ") if sel_tiers else ""
scope = (f"✓ {' + '.join(sel_signs)} · " if sel_signs else "") + scope
what = cats[0] if not multi else f"{len(cats)} industries"
st.download_button(f"Download {scope}{what} ranking as CSV", table.to_csv(index=False).encode("utf-8"),
                   "prospect_ranking.csv", "text/csv", key="rank_dl")

data_table(prospects, "main")
