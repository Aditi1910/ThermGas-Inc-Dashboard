"""Data access for the ECHO facilities dashboard.

Primary source: the EPA ECHO REST API (echo_rest_services).
  1. get_facilities  -> runs the NAICS-filtered query server-side, returns a QueryID
  2. get_download    -> streams every matching row for that QueryID as CSV

Fallback source: EPA's weekly ECHO Exporter flat file (a ~450 MB zip). It is only
used if the API is unreachable, and it is streamed + filtered in chunks so the
full file never has to sit in memory or on disk in the repo.

API docs: https://echo.epa.gov/tools/web-services/facility-search-all-data
"""

from __future__ import annotations

import io
import zipfile

import pandas as pd
import requests

API_BASE = "https://echodata.epa.gov/echo/echo_rest_services"
EXPORTER_URL = "https://echo.epa.gov/files/echodownloads/echo_exporter.zip"

# The NAICS codes in scope (14 codes, 12 categories), with friendly labels.
# Matching is by PREFIX, so "33591" also catches 335910 / 335911 / 335912.
NAICS_LABELS: dict[str, str] = {
    "334413": "Semiconductor Manufacturing",
    "33591": "Battery Manufacturing",
    "518210": "Data Centers",
    "325411": "Medicinal & Botanical Manufacturing",
    "325412": "Pharmaceutical Preparation Manufacturing",
    "325413": "In-Vitro Diagnostic Substance Manufacturing",
    "325414": "Biological Product Manufacturing",
    "424210": "Drugs & Druggists' Sundries Wholesalers",
    "621511": "Medical Laboratories",
    "621512": "Diagnostic Imaging Centers",
    # Several codes can share one category label
    "541714": "Bio Research",  # R&D in biotechnology (except nanobiotechnology)
    "541711": "Bio Research",  # R&D in biotechnology (pre-2017 NAICS code)
    "45611": "Pharma & Drug Retailers",  # 456110 pharmacies & drug retailers (2022 NAICS)
    "446110": "Pharma & Drug Retailers",  # same industry, pre-2022 NAICS code
}

# Category label -> the NAICS codes it covers (e.g. "Bio Research" -> ["541714", "541711"])
CATEGORY_CODES: dict[str, list[str]] = {}
for _code, _label in NAICS_LABELS.items():
    CATEGORY_CODES.setdefault(_label, []).append(_code)

# ECHO "all data" column IDs (from echo_rest_services.metadata) -> output column names
API_COLUMNS: dict[int, str] = {
    1: "FacName",
    2: "FacStreet",
    3: "FacCity",
    4: "FacState",
    5: "FacZip",
    6: "RegistryID",
    7: "FacCounty",
    8: "FacEPARegion",
    17: "FacNAICSCodes",
    18: "FacNAICSDescs",
    19: "FacLat",
    20: "FacLong",
    36: "FacSNCFlg",
    38: "FacComplianceStatus",
    43: "FacInspectionCount",
    45: "FacDateLastInspection",
    56: "FacFormalActionCount",
    62: "FacTotalPenalties",
    97: "FacActiveFlag",
    # Fields used by the prospect ranking (see rank_prospects)
    34: "RCRAPermitTypes",
    69: "GHGCO2Releases",
    75: "FacMajorFlag",
    100: "AIRFlag",
    101: "NPDESFlag",
    103: "RCRAFlag",
    104: "TRIFlag",
    105: "GHGFlag",
    106: "CAANAICS",
    117: "CWANAICS",
    138: "TRIOnSiteReleases",
}

# Same fields in the ECHO Exporter flat file -> API-style names
EXPORTER_COLUMNS: dict[str, str] = {
    "FAC_NAME": "FacName",
    "FAC_STREET": "FacStreet",
    "FAC_CITY": "FacCity",
    "FAC_STATE": "FacState",
    "FAC_ZIP": "FacZip",
    "REGISTRY_ID": "RegistryID",
    "FAC_COUNTY": "FacCounty",
    "FAC_EPA_REGION": "FacEPARegion",
    "FAC_NAICS_CODES": "FacNAICSCodes",
    "FAC_LAT": "FacLat",
    "FAC_LONG": "FacLong",
    "FAC_SNC_FLG": "FacSNCFlg",
    "FAC_COMPLIANCE_STATUS": "FacComplianceStatus",
    "FAC_INSPECTION_COUNT": "FacInspectionCount",
    "FAC_DATE_LAST_INSPECTION": "FacDateLastInspection",
    "FAC_FORMAL_ACTION_COUNT": "FacFormalActionCount",
    "FAC_TOTAL_PENALTIES": "FacTotalPenalties",
    "FAC_ACTIVE_FLAG": "FacActiveFlag",
    "RCRA_PERMIT_TYPES": "RCRAPermitTypes",
    "GHG_CO2_RELEASES": "GHGCO2Releases",
    "FAC_MAJOR_FLAG": "FacMajorFlag",
    "AIR_FLAG": "AIRFlag",
    "NPDES_FLAG": "NPDESFlag",
    "RCRA_FLAG": "RCRAFlag",
    "TRI_FLAG": "TRIFlag",
    "GHG_FLAG": "GHGFlag",
    "CAA_NAICS": "CAANAICS",
    "CWA_NAICS": "CWANAICS",
    "TRI_ON_SITE_RELEASES": "TRIOnSiteReleases",
}

TIMEOUT = 300  # seconds; the download of ~12k rows normally takes < 15 s


def match_categories(naics_field: object) -> list[str]:
    """Return the friendly labels whose NAICS prefix matches any code in the field.

    ECHO stores multiple codes per facility separated by spaces (sometimes commas),
    e.g. "33422 334413". A facility can therefore match more than one category.
    """
    if not isinstance(naics_field, str) or not naics_field.strip():
        return []
    codes = naics_field.replace(",", " ").split()
    return [
        label
        for label, prefixes in CATEGORY_CODES.items()
        if any(code.startswith(p) for code in codes for p in prefixes)
    ]


def fetch_from_api() -> pd.DataFrame:
    """Run the NAICS query on the ECHO REST API and download all matching rows."""
    qcolumns = ",".join(str(c) for c in API_COLUMNS)
    params = {
        "output": "JSON",
        "p_ncs": ",".join(NAICS_LABELS),  # server-side NAICS filter (prefix match)
        "qcolumns": qcolumns,
        "responseset": 1,  # we only need the QueryID here, not the rows
    }
    r = requests.get(f"{API_BASE}.get_facilities", params=params, timeout=TIMEOUT)
    r.raise_for_status()
    results = r.json()["Results"]
    if "QueryID" not in results:
        raise RuntimeError(f"ECHO API error: {results.get('Error') or results}")
    qid = results["QueryID"]

    r = requests.get(
        f"{API_BASE}.get_download",
        params={"output": "CSV", "qid": qid, "qcolumns": qcolumns},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return pd.read_csv(io.StringIO(r.text), dtype=str)


def fetch_from_exporter() -> pd.DataFrame:
    """Fallback: stream EPA's weekly ECHO Exporter zip and keep only matching rows."""
    with requests.get(EXPORTER_URL, stream=True, timeout=TIMEOUT) as r:
        r.raise_for_status()
        buf = io.BytesIO()
        for chunk in r.iter_content(chunk_size=1 << 20):
            buf.write(chunk)
    with zipfile.ZipFile(buf) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        keep = []
        with zf.open(name) as fh:
            for chunk in pd.read_csv(
                fh,
                dtype=str,
                usecols=lambda c: c in EXPORTER_COLUMNS,
                chunksize=200_000,
                encoding="latin-1",
            ):
                mask = chunk["FAC_NAICS_CODES"].map(lambda v: bool(match_categories(v)))
                keep.append(chunk[mask])
    return pd.concat(keep, ignore_index=True).rename(columns=EXPORTER_COLUMNS)


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Type conversion, category tagging, and a final client-side prefix filter."""
    df = df.copy()
    df["Categories"] = df["FacNAICSCodes"].map(match_categories)
    df = df[df["Categories"].map(len) > 0]  # guarantees exact prefix semantics
    df["Industry"] = df["Categories"].map(lambda c: "; ".join(c))

    df["FacLat"] = pd.to_numeric(df["FacLat"], errors="coerce")
    df["FacLong"] = pd.to_numeric(df["FacLong"], errors="coerce")
    for col in ("FacInspectionCount", "FacFormalActionCount"):
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype(int)
    if "FacTotalPenalties" in df:
        df["FacTotalPenalties"] = pd.to_numeric(
            df["FacTotalPenalties"].astype(str).str.replace(r"[$,]", "", regex=True),
            errors="coerce",
        ).fillna(0.0)
    if "FacEPARegion" in df:
        region = pd.to_numeric(df["FacEPARegion"], errors="coerce")
        df["FacEPARegion"] = region.map(lambda x: f"Region {int(x)}" if pd.notna(x) else "Unknown")
    for col in ("GHGCO2Releases", "TRIOnSiteReleases"):
        if col in df:
            df[col] = pd.to_numeric(
                df[col].astype(str).str.replace(",", ""), errors="coerce"
            ).fillna(0.0)
    df["FacState"] = df["FacState"].fillna("Unknown").str.strip().str.upper()
    return df.drop_duplicates("RegistryID").reset_index(drop=True)


def _flag(df: pd.DataFrame, col: str) -> pd.Series:
    """True where an ECHO Y/N flag column is 'Y' (missing column -> all False)."""
    if col not in df:
        return pd.Series(False, index=df.index)
    return df[col].fillna("").str.strip().str.upper().eq("Y")


def rank_prospects(df: pd.DataFrame, category: str) -> pd.DataFrame:
    """Score and rank every facility in one industry category (rank 1 = strongest prospect).

    Size signs (0-4): one point each for
      1. reports greenhouse gases (GHGRP, >= 25,000 t CO2e/yr)   -> GHGFlag
      2. reports toxic releases (Toxics Release Inventory)        -> TRIFlag
      3. is an EPA "major" facility                               -> FacMajorFlag
      4. is a large quantity hazardous waste generator (LQG)      -> RCRAPermitTypes has "LQG"
    EPA programs (0-3): air (AIRFlag), water (NPDESFlag), hazardous waste (RCRAFlag).

    Sort order: primary-activity facilities first, then more size signs, then more
    programs, then larger emissions (GHG CO2e, then TRI on-site pounds) to break ties.
    Nobody is removed.
    """
    prefixes = CATEGORY_CODES[category]
    out = df[df["Categories"].map(lambda cats: category in cats)].copy()

    def starts(field: object) -> bool:
        return isinstance(field, str) and any(
            code.startswith(p) for code in field.replace(",", " ").split() for p in prefixes
        )

    # "Primary activity": the industry is the facility's only NAICS code on record,
    # or EPA's air or water program lists it as the facility's industry.
    only_code = out["FacNAICSCodes"].fillna("").map(
        lambda f: bool(f.split()) and all(starts(c) for c in f.replace(",", " ").split())
    )
    program_code = out.get("CAANAICS", pd.Series(index=out.index)).map(starts) | out.get(
        "CWANAICS", pd.Series(index=out.index)
    ).map(starts)
    out["Primary"] = only_code | program_code

    out["SignGHG"] = _flag(out, "GHGFlag")
    out["SignTRI"] = _flag(out, "TRIFlag")
    out["SignMajor"] = _flag(out, "FacMajorFlag")
    out["SignLQG"] = out.get("RCRAPermitTypes", pd.Series("", index=out.index)).fillna("").str.contains(
        r"\bLQG\b", regex=True
    )
    out["SizeSigns"] = out[["SignGHG", "SignTRI", "SignMajor", "SignLQG"]].sum(axis=1).astype(int)
    out["Programs"] = (
        _flag(out, "AIRFlag").astype(int) + _flag(out, "NPDESFlag").astype(int) + _flag(out, "RCRAFlag").astype(int)
    )
    for col in ("GHGCO2Releases", "TRIOnSiteReleases"):
        if col not in out:
            out[col] = 0.0

    out = out.sort_values(
        ["Primary", "SizeSigns", "Programs", "GHGCO2Releases", "TRIOnSiteReleases", "FacName"],
        ascending=[False, False, False, False, False, True],
        kind="mergesort",
    ).reset_index(drop=True)
    out["Rank"] = range(1, len(out) + 1)
    return out


def load_facilities() -> tuple[pd.DataFrame, str]:
    """Return (clean dataframe, name of the source used). Prefers the API."""
    try:
        return clean(fetch_from_api()), "ECHO REST API (get_facilities + get_download)"
    except Exception as api_err:  # noqa: BLE001 - any API failure triggers fallback
        try:
            return clean(fetch_from_exporter()), f"ECHO Exporter flat file (API failed: {api_err})"
        except Exception as file_err:  # noqa: BLE001
            raise RuntimeError(
                f"Could not load ECHO data. API error: {api_err}; "
                f"Exporter fallback error: {file_err}"
            ) from file_err
