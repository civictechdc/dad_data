"""Build the DuckDB expressions that normalize a local voter snapshot."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

# Utah MN2 and general confidential/protected voter reason tokens that MUST be excluded.
PROTECTED_REASON_TOKENS: tuple[str, ...] = (
    "voters_removed_at_risk",
    "voters_removed_private",
    "voters_removed_withheld",
    "at_risk",
    "at-risk",
    "safe_at_home",
    "safe at home",
    "address_confidentiality",
    "address confidentiality",
    "confidential_voter",
    "protected_voter",
    "domestic_violence",
)

# ---------------------------------------------------------------------------
# DuckDB Snapshot Ingestion & Transition Normalization (Offline Only)
# ---------------------------------------------------------------------------


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _sql_literal(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _duckdb_read_expr(path: Path) -> str:
    ext = path.suffix.lower()
    lit = _sql_literal(str(path))
    if ext in {".parquet", ".pq"}:
        return f"read_parquet({lit})"
    if ext in {".tsv", ".tab"}:
        return f"read_csv_auto({lit}, delim='\\t', all_varchar=true, header=true)"
    return f"read_csv_auto({lit}, all_varchar=true, header=true)"


def _normalize_status_sql(col_expr: str, custom_map: Mapping[str, str]) -> str:
    norm = f"UPPER(TRIM(COALESCE(CAST({col_expr} AS VARCHAR), '')))"
    clauses: list[str] = []
    for k, v in custom_map.items():
        clauses.append(f"WHEN {norm} = {_sql_literal(k)} THEN {_sql_literal(v)}")
    clauses.extend(
        [
            f"WHEN {norm} IN ('A', 'ACT', 'ACTIVE', 'REGISTERED', 'V', 'VERIFIED') THEN 'ACTIVE'",
            (
                f"WHEN {norm} IN ('I', 'INACT', 'INACTIVE', 'S', 'SUSPENDED', "
                "'CONFIRMATION') THEN 'INACTIVE'"
            ),
            (
                f"WHEN {norm} IN ('R', 'REM', 'REMOVED', 'C', 'CANCELLED', 'CANCELED', "
                "'P', 'PURGED', 'D', 'DELETED') THEN 'REMOVED'"
            ),
            "ELSE 'OTHER'",
        ]
    )
    return "CASE " + " ".join(clauses) + " END"


def _normalize_party_sql(col_expr: str | None, custom_map: Mapping[str, str]) -> str:
    if col_expr is None:
        return "'UNK'"
    norm = f"UPPER(TRIM(COALESCE(CAST({col_expr} AS VARCHAR), '')))"
    clauses: list[str] = []
    for k, v in custom_map.items():
        clauses.append(f"WHEN {norm} = {_sql_literal(k)} THEN {_sql_literal(v)}")
    clauses.extend(
        [
            f"WHEN {norm} IN ('D', 'DEM', 'DEMOCRAT', 'DEMOCRATIC', 'DEMOCRATIC PARTY') THEN 'DEM'",
            f"WHEN {norm} IN ('R', 'REP', 'REPUBLICAN', 'REPUBLICAN PARTY', 'GOP') THEN 'REP'",
            (
                f"WHEN {norm} IN ('U', 'UNA', 'UNAFFILIATED', 'NPA', 'NO PARTY', "
                "'NO PARTY AFFILIATION', 'IND', 'INDEPENDENT', 'DTS', 'DECLINE TO STATE', "
                "'UNENROLLED', 'NONE', 'NON-PARTISAN', 'NONPARTISAN') THEN 'UNA'"
            ),
            f"WHEN {norm} = '' THEN 'UNK'",
            "ELSE 'OTH'",
        ]
    )
    return "CASE " + " ".join(clauses) + " END"


def _normalize_race_sql(
    race_expr: str | None,
    eth_expr: str | None,
    custom_map: Mapping[str, str],
) -> str:
    if race_expr is None:
        return "CAST(NULL AS VARCHAR)"
    r_norm = f"UPPER(TRIM(COALESCE(CAST({race_expr} AS VARCHAR), '')))"
    e_norm = (
        f"UPPER(TRIM(COALESCE(CAST({eth_expr} AS VARCHAR), '')))" if eth_expr is not None else "''"
    )
    clauses: list[str] = [
        (
            f"WHEN {e_norm} IN ('HL', 'H', 'HISP', 'HISPANIC', "
            "'HISPANIC OR LATINO', 'LATINO') THEN 'HISPANIC'"
        ),
    ]
    for k, v in custom_map.items():
        clauses.append(f"WHEN {r_norm} = {_sql_literal(k)} THEN {_sql_literal(v)}")
    clauses.extend(
        [
            f"WHEN {r_norm} IN ('H', 'HL', 'HISP', 'HISPANIC', 'LATINO') THEN 'HISPANIC'",
            f"WHEN {r_norm} IN ('W', 'WH', 'WHITE', 'CAUCASIAN') THEN 'WHITE'",
            (
                f"WHEN {r_norm} IN ('B', 'BL', 'BLACK', 'AFRICAN AMERICAN', "
                "'BLACK OR AFRICAN AMERICAN') THEN 'BLACK'"
            ),
            (
                f"WHEN {r_norm} IN ('A', 'AS', 'ASIAN', 'API', 'ASIAN/PACIFIC ISLANDER', "
                "'P', 'PI', 'PACIFIC ISLANDER', 'NHPI') THEN 'ASIAN_PI'"
            ),
            (
                f"WHEN {r_norm} IN ('I', 'AI', 'AIAN', 'NATIVE AMERICAN', "
                "'AMERICAN INDIAN', 'AMERICAN INDIAN OR ALASKA NATIVE') THEN 'AIAN'"
            ),
            (
                f"WHEN {r_norm} IN ('M', 'MULTI', 'MULTIRACIAL', 'TWO OR MORE', '2+') "
                "THEN 'MULTIRACIAL'"
            ),
            (
                f"WHEN {r_norm} IN ('', 'U', 'UN', 'UND', 'UNDESIGNATED', 'UNKNOWN', "
                "'UNK', 'NA', 'N/A') THEN 'UNKNOWN'"
            ),
            "ELSE 'OTHER'",
        ]
    )
    return "CASE " + " ".join(clauses) + " END"


def _dob_year_sql(dob_expr: str) -> str:
    """Extract 4-digit birth year from DOB strings, handling compact 8-digit dates explicitly.

    Avoids naive substring regex matching across adjacent digits (e.g. '05191982' -> 1982,
    not 1919).
    """
    d = f"TRIM(CAST({dob_expr} AS VARCHAR))"
    return (
        "CASE "
        # Compact 8-digit YYYYMMDD (e.g. 19820519)
        f"WHEN regexp_matches({d}, '^(?:19|20)\\d{{2}}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\\d|3[01])$') "
        f"THEN TRY_CAST(SUBSTR({d}, 1, 4) AS INTEGER) "
        # Compact 8-digit MMDDYYYY (e.g. 05191982)
        f"WHEN regexp_matches({d}, '^(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\\d|3[01])(?:19|20)\\d{{2}}$') "
        f"THEN TRY_CAST(SUBSTR({d}, 5, 4) AS INTEGER) "
        # Compact 8-digit DDMMYYYY (e.g. 19051982)
        f"WHEN regexp_matches({d}, '^(?:0[1-9]|[12]\\d|3[01])(?:0[1-9]|1[0-2])(?:19|20)\\d{{2}}$') "
        f"THEN TRY_CAST(SUBSTR({d}, 5, 4) AS INTEGER) "
        # ISO or DuckDB-native DATE literal
        f"WHEN TRY_CAST({d} AS DATE) IS NOT NULL "
        f"THEN EXTRACT(YEAR FROM TRY_CAST({d} AS DATE))::INTEGER "
        # Delimited MM/DD/YYYY or MM-DD-YYYY (4-digit year at end)
        f"WHEN regexp_matches({d}, '^\\d{{1,2}}[/-]\\d{{1,2}}[/-](?:19|20)\\d{{2}}$') "
        f"THEN TRY_CAST(REGEXP_EXTRACT({d}, "
        "'^\\d{1,2}[/-]\\d{1,2}[/-]((?:19|20)\\d{2})$', 1) "
        "AS INTEGER) "
        # Delimited YYYY/MM/DD or YYYY-MM-DD (4-digit year at start)
        f"WHEN regexp_matches({d}, '^(?:19|20)\\d{{2}}[/-]\\d{{1,2}}[/-]\\d{{1,2}}') "
        f"THEN TRY_CAST(REGEXP_EXTRACT({d}, '^((?:19|20)\\d{{2}})[/-]\\d{{1,2}}[/-]\\d{{1,2}}', 1) "
        "AS INTEGER) "
        # Bare 4-digit year
        f"WHEN regexp_matches({d}, '^(?:19|20)\\d{{2}}$') "
        f"THEN TRY_CAST({d} AS INTEGER) "
        # Fallback: 4-digit year bounded by non-digits (never mid-run of digits)
        f"ELSE TRY_CAST(REGEXP_EXTRACT({d}, '(?:^|[^0-9])((?:19|20)\\d{{2}})(?:[^0-9]|$)', 1) "
        "AS INTEGER) "
        "END"
    )


def _normalize_age_band_sql(
    *,
    age_expr: str | None,
    birth_year_expr: str | None,
    dob_expr: str | None,
    ref_year: int,
) -> str:
    age_candidates: list[str] = []
    if age_expr is not None:
        age_candidates.append(f"TRY_CAST(TRIM(CAST({age_expr} AS VARCHAR)) AS INTEGER)")
    if birth_year_expr is not None:
        age_candidates.append(
            f"({ref_year} - TRY_CAST(SUBSTR(TRIM(CAST({birth_year_expr} AS VARCHAR)), 1, 4) "
            "AS INTEGER))"
        )
    if dob_expr is not None:
        age_candidates.append(f"({ref_year} - ({_dob_year_sql(dob_expr)}))")
    if not age_candidates:
        return "'UNKNOWN'"
    age_int = f"COALESCE({', '.join(age_candidates)})"
    return (
        "CASE "
        f"WHEN {age_int} IS NULL OR {age_int} < 18 OR {age_int} > 120 THEN 'UNKNOWN' "
        f"WHEN {age_int} < 20 THEN '18-19' "
        f"WHEN {age_int} >= 85 THEN '85+' "
        f"ELSE CAST((CAST({age_int} AS INTEGER) // 5) * 5 AS VARCHAR) || '-' || "
        f"CAST(((CAST({age_int} AS INTEGER) // 5) * 5) + 4 AS VARCHAR) "
        "END"
    )


def _normalize_county_fips_sql(
    col_expr: str,
    prefix: str | None,
    county_code_map: Mapping[str, str] | None = None,
    allow_fips_suffix_padding: bool = True,
) -> str:
    raw_tok = f"UPPER(TRIM(REGEXP_REPLACE(COALESCE(CAST({col_expr} AS VARCHAR), ''), '\\.0$', '')))"
    if county_code_map:
        # Normalize SOS numeric codes (strip leading zeros) and county names (strip ' COUNTY')
        # into a single lookup expression checked via O(1) SQL CASE switch.
        norm_key = (
            "CASE "
            f"WHEN regexp_matches({raw_tok}, '^[0-9]{{1,4}}$') "
            f"THEN COALESCE(NULLIF(LTRIM({raw_tok}, '0'), ''), '0') "
            f"ELSE TRIM(REGEXP_REPLACE({raw_tok}, '\\s+COUNTY$', '')) "
            "END"
        )
        when_clauses = " ".join(
            f"WHEN {_sql_literal(k)} THEN {_sql_literal(v)}"
            for k, v in sorted(county_code_map.items())
        )
        mapped = f"(CASE {norm_key} {when_clauses} ELSE NULL END)"
        if prefix is not None:
            p = _sql_literal(prefix)
            return (
                "COALESCE("
                f"{mapped}, "
                "CASE "
                f"WHEN regexp_matches({raw_tok}, '^[0-9]{{5}}$') "
                f"AND SUBSTR({raw_tok}, 1, 2) = {p} THEN {raw_tok} "
                f"WHEN regexp_matches({raw_tok}, '^[0-9]{{10}}$') "
                f"AND SUBSTR({raw_tok}, 1, 2) = {p} THEN SUBSTR({raw_tok}, 1, 5) "
                "ELSE NULL END)"
            )
        return (
            "COALESCE("
            f"{mapped}, "
            "CASE "
            f"WHEN regexp_matches({raw_tok}, '^[0-9]{{5}}$') THEN {raw_tok} "
            f"WHEN regexp_matches({raw_tok}, '^[0-9]{{10}}$') THEN SUBSTR({raw_tok}, 1, 5) "
            "ELSE NULL END)"
        )

    if not allow_fips_suffix_padding:
        # Strict fail-closed mode: accept ONLY canonical 5-digit (or 10-digit EAVS) FIPS.
        # Never fabricate FIPS from raw 1..N SOS sequential county codes.
        if prefix is not None:
            p = _sql_literal(prefix)
            return (
                "CASE "
                f"WHEN regexp_matches({raw_tok}, '^[0-9]{{5}}$') "
                f"AND SUBSTR({raw_tok}, 1, 2) = {p} THEN {raw_tok} "
                f"WHEN regexp_matches({raw_tok}, '^[0-9]{{10}}$') "
                f"AND SUBSTR({raw_tok}, 1, 2) = {p} THEN SUBSTR({raw_tok}, 1, 5) "
                "ELSE NULL END"
            )
        return (
            "CASE "
            f"WHEN regexp_matches({raw_tok}, '^[0-9]{{5}}$') THEN {raw_tok} "
            f"WHEN regexp_matches({raw_tok}, '^[0-9]{{10}}$') THEN SUBSTR({raw_tok}, 1, 5) "
            "ELSE NULL END"
        )

    digits = (
        f"REGEXP_REPLACE(REGEXP_REPLACE(TRIM(COALESCE(CAST({col_expr} AS VARCHAR), '')), "
        r"'\.0$', ''), '[^0-9]', '', 'g')"
    )
    if prefix is not None:
        p = _sql_literal(prefix)
        return (
            "CASE "
            f"WHEN LENGTH({digits}) = 5 THEN {digits} "
            f"WHEN LENGTH({digits}) BETWEEN 1 AND 3 THEN {p} || LPAD({digits}, 3, '0') "
            f"WHEN LENGTH({digits}) = 10 THEN SUBSTR({digits}, 1, 5) "
            "ELSE NULL END"
        )
    return (
        "CASE "
        f"WHEN LENGTH({digits}) BETWEEN 4 AND 5 THEN LPAD({digits}, 5, '0') "
        f"WHEN LENGTH({digits}) = 10 THEN SUBSTR({digits}, 1, 5) "
        "ELSE NULL END"
    )


def _protected_filter_sql(
    conf_expr: str | None,
    reason_expr: str | None,
    status_expr: str | None = None,
) -> str:
    checks: list[str] = []
    if conf_expr is not None:
        c_norm = f"UPPER(TRIM(COALESCE(CAST({conf_expr} AS VARCHAR), '')))"
        checks.append(f"{c_norm} IN ('Y', 'YES', '1', 'TRUE', 'T', 'CONFIDENTIAL')")
    for txt_expr in (reason_expr, status_expr):
        if txt_expr is not None:
            r_norm = f"LOWER(TRIM(COALESCE(CAST({txt_expr} AS VARCHAR), '')))"
            for tok in PROTECTED_REASON_TOKENS:
                checks.append(f"CONTAINS({r_norm}, {_sql_literal(tok)})")
    if not checks:
        return "FALSE"
    return "(" + " OR ".join(checks) + ")"


def _resolve_optional_col(available: set[str], name: str | None) -> str | None:
    if name is None:
        return None
    if name in available:
        return _quote_ident(name)
    low_map = {c.lower(): c for c in available}
    if name.lower() in low_map:
        return _quote_ident(low_map[name.lower()])
    return None


def _resolve_required_col(available: set[str], name: str, *, label: str) -> str:
    found = _resolve_optional_col(available, name)
    if found is None:
        raise ValueError(
            f"Required mapped column {name!r} missing from {label} snapshot; "
            f"available columns: {sorted(available)}"
        )
    return found


def _extract_birth_year_sql(
    *,
    birth_year_expr: str | None,
    dob_expr: str | None,
    age_expr: str | None,
    ref_year: int,
) -> str:
    cands: list[str] = []
    if birth_year_expr is not None:
        cands.append(f"TRY_CAST(SUBSTR(TRIM(CAST({birth_year_expr} AS VARCHAR)), 1, 4) AS INTEGER)")
    if dob_expr is not None:
        cands.append(f"({_dob_year_sql(dob_expr)})")
    if age_expr is not None:
        cands.append(f"({ref_year} - TRY_CAST(TRIM(CAST({age_expr} AS VARCHAR)) AS INTEGER))")
    if not cands:
        return "CAST(NULL AS INTEGER)"
    return f"COALESCE({', '.join(cands)})"
