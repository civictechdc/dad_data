"""Offline Census/TIGER 2022 county crosswalk tables, aliases, and curated path overrides.

Pure-Python lookup module backed by packaged ``data/counties_2022.json``; zero R2 network calls.
"""

from __future__ import annotations

from collections.abc import Mapping
import functools
import json
from pathlib import Path
import re
import unicodedata

from r2_silver_intake.intake.oracle import STATE_NAME_TO_ABBR

_ABBR_TO_STATE_NAME: dict[str, str] = {
    abbr: name.title() for name, abbr in STATE_NAME_TO_ABBR.items()
}
_ABBR_TO_STATE_NAME.update(
    {
        "AS": "American Samoa",
        "DC": "District of Columbia",
        "GU": "Guam",
        "MP": "Northern Mariana Islands",
        "PR": "Puerto Rico",
        "VI": "U.S. Virgin Islands",
    }
)
VALID_STATE_ABBRS: frozenset[str] = frozenset(_ABBR_TO_STATE_NAME.keys())

_STATE_NAME_KEY_TO_ABBR: dict[str, str] = {
    re.sub(r"[^a-z]+", "", name.lower()): abbr for name, abbr in STATE_NAME_TO_ABBR.items()
}
_STATE_NAME_KEY_TO_ABBR.update(
    {
        "districtofcolumbia": "DC",
        "puertorico": "PR",
        "guam": "GU",
        "americansamoa": "AS",
        "northernmarianaislands": "MP",
        "usvirginislands": "VI",
        "virginislands": "VI",
    }
)

_DEFAULT_COUNTIES_JSON = Path(__file__).resolve().parent / "data" / "counties_2022.json"

_UNIT_SUFFIX_RE = re.compile(
    r"\s+(COUNTY|CTY|PARISH|BOROUGH|CENSUS AREA|MUNICIPALITY|MUNICIPIO|PLANNING REGION)\s*$"
)
_COUNTY_NAME_NOISE_RE = re.compile(r"[.'`\u2019]")
_SEP_RE = re.compile(r"[-_/\s]+")

_COUNTY_ALIASES: dict[tuple[str, str], str] = {
    ("CO", "JEFFCO"): "JEFFERSON",
    ("MI", "EU CLAIRE"): "EAU CLAIRE",
    ("WI", "EU CLAIRE"): "EAU CLAIRE",
    ("OH", "HARDEN"): "HARDIN",
    ("CA", "SFO"): "SAN FRANCISCO",
    ("CA", "SF"): "SAN FRANCISCO",
    ("UT", "SLCO"): "SALT LAKE",
    ("UT", "WASHCO"): "WASHINGTON",
    ("IN", "ST JOSEPH"): "ST JOSEPH",
    ("MO", "ST LOUIS"): "ST LOUIS",
    ("MO", "ST LOUIS CITY"): "ST LOUIS CITY",
    ("MD", "BALTIMORE CITY"): "BALTIMORE CITY",
    ("TX", "DEWITT"): "DEWITT",
    ("PA", "MCKEAN"): "MCKEAN",
    ("IL", "DUPAGE"): "DUPAGE",
    ("IL", "DEKALB"): "DEKALB",
    ("GA", "DEKALB"): "DEKALB",
    ("GA", "BLECKLY"): "BLECKLEY",
    ("GA", "CHATOOGA"): "CHATTOOGA",
    ("GA", "FORSYTHE"): "FORSYTH",
    ("GA", "GLASKCOCK"): "GLASCOCK",
    ("OH", "TUSCAWARAS"): "TUSCARAWAS",
    ("OH", "TUSCARWARAS"): "TUSCARAWAS",
    ("TX", "GUADELUPE"): "GUADALUPE",
    ("TX", "SHACKLEFORD"): "SHACKELFORD",
    ("WI", "LACROSS"): "LA CROSSE",
    ("WI", "OUTGAMIE"): "OUTAGAMIE",
    ("MI", "CHIPPEWAH"): "CHIPPEWA",
    ("MI", "DICKENSON"): "DICKINSON",
    ("MI", "EMMETT"): "EMMET",
    ("NM", "BERNALLILO"): "BERNALILLO",
    ("NM", "CHAVEZ"): "CHAVES",
    ("NJ", "OCEANS"): "OCEAN",
    ("GA", "CHATTA"): "CHATTAHOOCHEE",
    ("CA", "KING"): "KINGS",
    ("NV", "DOU"): "DOUGLAS",
}

# Explicit misfiled path overrides complementing oracle.py/overrides.json remaps.
CURATED_GEO_PATH_OVERRIDES: dict[str, tuple[str, str, int | None, str]] = {
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/il/"
    "adams__Thomas_County_GA_CVR.csv.gz": ("GA", "Thomas", 2020, "general"),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
    "pre2024__grand_traverse__Grand_Traverse_Nov_2020_Cast_Vote_Records_File.csv.gz": (
        "GA",
        "Fayette",
        2022,
        "primary",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.csv.gz": (
        "TX",
        "Andrews",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.xlsx": (
        "TX",
        "Andrews",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Erath__CVR_November_2020.zip": (
        "TX",
        "Galveston",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
    "pre2024__seneca__CVRArchive_1646_1583_0_510404.zip": ("TX", "Galveston", 2020, "general"),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
    "pre2024__cheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr_1.zip": (
        "WI",
        "Sheboygan",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
    "pre2024__cheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr_1_2.zip": (
        "WI",
        "Sheboygan",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/id/kootenai_nov2024_from_or_dir.csv.gz": (
        "ID",
        "Kootenai",
        2024,
        "general",
    ),
    "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_fayette_2024_cvr.csv": (
        "GA",
        "Forsyth",
        2024,
        "general",
    ),
}
for _wi_wood_name, _wi_wood_yr, _wi_wood_type in (
    ("Wood__CVR_11-2-2021.xlsx", 2021, "general"),
    ("Wood__CVR_11-3-2020.xlsx", 2020, "general"),
    ("Wood__CVR_11-5-2019.xlsx", 2019, "general"),
    ("Wood__CVR_3-17-2020.xlsx", 2020, "primary"),
    ("Wood__CVR_5-3-2022.xlsx", 2022, "primary"),
    ("Wood__CVR_5-4-2021.xlsx", 2021, "primary"),
    ("Wood__CVR_8-2-2022.xlsx", 2022, "special"),
):
    CURATED_GEO_PATH_OVERRIDES[
        f"raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/{_wi_wood_name}"
    ] = ("OH", "Erie", _wi_wood_yr, _wi_wood_type)

_SPECIAL_JURISDICTIONS: tuple[
    tuple[re.Pattern[str], str, str, str, str | None, str | None, str], ...
] = (
    (
        re.compile(r"(?:^|[^a-z])(?:nyc|new[_\s-]*york[_\s-]*city)(?:[^a-z]|$)", re.I),
        "multi_county_city",
        "NYC",
        "NY",
        None,
        None,
        "New York City, NY",
    ),
    (
        re.compile(
            r"(?:^|[^a-z])(?:san[_\s-]*francisco(?:ca)?|sfo|ca_sf)(?:[^a-z]|$)",
            re.I,
        ),
        "county",
        "06075",
        "CA",
        "06075",
        None,
        "San Francisco County, CA",
    ),
    (
        re.compile(r"(?:^|[^a-z])minneapolis(?:[^a-z]|$)", re.I),
        "city",
        "CITY:2743000",
        "MN",
        "27053",
        "2705",
        "City of Minneapolis, MN",
    ),
    (
        re.compile(r"(?:^|[^a-z])minnetonka(?:[^a-z]|$)", re.I),
        "city",
        "CITY:2743252",
        "MN",
        "27053",
        None,
        "City of Minnetonka, MN",
    ),
    (
        re.compile(r"(?:^|[^a-z])portland[_\s-]*me(?:[^a-z]|$)", re.I),
        "city",
        "CITY:2360545",
        "ME",
        "23005",
        None,
        "City of Portland, ME",
    ),
    (
        re.compile(r"(?:^|[^a-z])(?:portland|or_pdx)(?:[^a-z]|$)", re.I),
        "city",
        "CITY:4159000",
        "OR",
        None,
        None,
        "City of Portland, OR",
    ),
    (
        re.compile(r"(?:^|[^a-z])(?:vt_btv|burlington[_\s-]*vt)(?:[^a-z]|$)", re.I),
        "city",
        "CITY:5010675",
        "VT",
        "50007",
        None,
        "City of Burlington, VT",
    ),
    (
        re.compile(
            r"(?:^|[^a-z])(?:nm_saf|city[_\s_-]*of[_\s_-]*santa[_\s_-]*fe|"
            r"santa[_\s_-]*fe[_\s_-]*city)(?:[^a-z]|$)",
            re.I,
        ),
        "city",
        "CITY:3570500",
        "NM",
        "35049",
        None,
        "City of Santa Fe, NM",
    ),
    (
        re.compile(r"(?:^|[^a-z])chicago(?:[^a-z]|$)", re.I),
        "local",
        "CITY:1714000",
        "IL",
        None,
        None,
        "City of Chicago, IL",
    ),
    (
        re.compile(
            r"(?:^|[^a-z])(?:city[_\s-]*of[_\s-]*detroit|city-detroit-mi)(?:[^a-z]|$)",
            re.I,
        ),
        "city",
        "CITY:2622000",
        "MI",
        "26163",
        None,
        "City of Detroit, MI",
    ),
    (
        re.compile(
            r"(?:^|[^a-z])(?:kceb|kansas[_\s-]*city[_\s-]*election[_\s-]*board)(?:[^a-z]|$)",
            re.I,
        ),
        "local",
        "LOCAL:MO:KCEB",
        "MO",
        None,
        None,
        "Kansas City Election Board, MO",
    ),
)

_NON_COUNTY_STEMS: frozenset[str] = frozenset(
    {
        "cvr",
        "ballot",
        "ballots",
        "export",
        "file",
        "data",
        "results",
        "summary",
        "detail",
        "report",
        "statewide",
        "all",
        "general",
        "primary",
        "special",
        "nov",
        "november",
        "june",
        "may",
        "march",
        "august",
        "official",
        "public",
        "redacted",
        "pre2024",
        "2022",
        "2024",
        "2025",
        "2026",
        "rcv",
    }
)
_VDB_TOKEN_SKIP: frozenset[str] = _NON_COUNTY_STEMS | {
    "ga",
    "enr",
    "precinct",
    "cast",
    "vote",
    "record",
    "records",
}


def normalize_county_key(name: str) -> str:
    """Normalize a county name matching ``functions/county_key/function.json``."""
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.upper().replace("&", "AND")
    s = _COUNTY_NAME_NOISE_RE.sub("", s)
    s = _SEP_RE.sub(" ", s).strip()
    s = _UNIT_SUFFIX_RE.sub("", s).strip()
    return s


@functools.lru_cache(maxsize=1)
def load_default_county_crosswalk() -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    """Load packaged 3,235-row Census/TIGER 2022 county lookup (zero network calls)."""
    payload = json.loads(_DEFAULT_COUNTIES_JSON.read_text(encoding="utf-8"))
    by_state_key: dict[tuple[str, str], str] = {}
    label_by_fips: dict[str, str] = {}
    for st, ck, fips, label in payload["entries"]:
        st_u = str(st).upper()
        ck_u = str(ck).upper()
        fips_s = str(fips).zfill(5)
        by_state_key[(st_u, ck_u)] = fips_s
        label_by_fips[fips_s] = f"{label}, {st_u}"
    return by_state_key, label_by_fips


def _build_spaceless_index(
    lookup: Mapping[tuple[str, str], str],
) -> dict[tuple[str, str], str]:
    hits: dict[tuple[str, str], list[str]] = {}
    for (st, ck), fips in lookup.items():
        sk = (st.upper(), normalize_county_key(ck).replace(" ", ""))
        hits.setdefault(sk, []).append(fips)
    return {sk: vals[0] for sk, vals in hits.items() if len(set(vals)) == 1}


@functools.lru_cache(maxsize=1)
def _default_spaceless_index() -> dict[tuple[str, str], str]:
    by_state_key, _ = load_default_county_crosswalk()
    return _build_spaceless_index(by_state_key)


def _lookup_county_fips(
    state_abbr: str,
    raw_name: str,
    *,
    county_lookup: Mapping[tuple[str, str], str] | None = None,
    label_by_fips: Mapping[str, str] | None = None,
) -> tuple[str | None, str]:
    st = (state_abbr or "").strip().upper()
    if st not in VALID_STATE_ABBRS or not raw_name:
        return None, ""
    ck = normalize_county_key(raw_name)
    if not ck or ck.lower() in _NON_COUNTY_STEMS:
        return None, ""
    ck = _COUNTY_ALIASES.get((st, ck), ck)

    if county_lookup is not None:
        norm_lookup = {
            (k[0].upper(), normalize_county_key(k[1])): str(v).zfill(5)
            for k, v in county_lookup.items()
        }
        fips = norm_lookup.get((st, ck))
        if fips is None:
            sl_idx = _build_spaceless_index(norm_lookup)
            fips = sl_idx.get((st, ck.replace(" ", "")))
        if fips is None and ck.endswith(" COUNTY"):
            fips = norm_lookup.get((st, ck[:-7].strip()))
        if fips is None:
            return None, ""
        label = (
            label_by_fips.get(fips, "")
            if label_by_fips is not None
            else load_default_county_crosswalk()[1].get(fips, f"{raw_name.strip()}, {st}")
        )
        return fips, label

    default_lookup, default_labels = load_default_county_crosswalk()
    fips = default_lookup.get((st, ck))
    if fips is None:
        fips = _default_spaceless_index().get((st, ck.replace(" ", "")))
    if fips is None and ck.endswith(f" {st}"):
        stripped = ck[: -(len(st) + 1)].strip()
        if stripped:
            stripped = _COUNTY_ALIASES.get((st, stripped), stripped)
            fips = default_lookup.get((st, stripped))
            if fips is None:
                fips = _default_spaceless_index().get((st, stripped.replace(" ", "")))
    if fips is None:
        return None, ""
    return fips, default_labels.get(fips, f"{raw_name.strip()}, {st}")
