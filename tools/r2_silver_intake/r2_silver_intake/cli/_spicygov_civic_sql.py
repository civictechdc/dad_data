"""Declarative DuckDB SQL and PyArrow schemas for SpicyGov CISA .gov & OpenStates mirrors.

Dependency tier 1 (pure stdlib + PyArrow; zero network, R2, or DuckDB runtime side effects).
Entrypoints: ``CISA_COVERAGE_SCHEMA``, ``OPENSTATES_SUMMARY_SCHEMA``, ``CISA_CROSSWALK_VIEWS_SQL``.
"""

from __future__ import annotations

import pyarrow as pa

CISA_COVERAGE_FILENAME = "federated_cisa_dotgov_coverage.parquet"
OPENSTATES_SUMMARY_FILENAME = "federated_openstates_summary.parquet"

CISA_SCOPE_LABEL = "verified CISA .gov domain registration"
FORBIDDEN_EVALUATIVE_PHRASES: tuple[str, ...] = (
    "cybersecurity score",
    "security score",
    "security grade",
    "security rating",
    "unverified office",
    "unsecured office",
    "fake site",
    "insecure office",
)

CISA_COVERAGE_SCHEMA = pa.schema(
    [
        ("geo_grain", pa.string()),
        ("geo_code", pa.string()),
        ("State_Abbr", pa.string()),
        ("county_fips_2022", pa.string()),
        ("jurisdiction_name", pa.string()),
        ("dotgov_domain_count", pa.int64()),
        ("has_dotgov_registration", pa.bool_()),
        ("election_keyword_domain_count", pa.int64()),
        ("security_contact_configured_count", pa.int64()),
        ("sample_domains", pa.string()),
        ("primary_match_tier", pa.string()),
        ("registration_scope_label", pa.string()),
        ("observed_at", pa.string()),
    ]
)

OPENSTATES_SUMMARY_SCHEMA = pa.schema(
    [
        ("State_Abbr", pa.string()),
        ("active_state_officials_count", pa.int64()),
        ("active_legislators_count", pa.int64()),
        ("active_executives_count", pa.int64()),
        ("state_committees_count", pa.int64()),
        ("election_committees_count", pa.int64()),
        ("election_committee_names", pa.string()),
        ("election_committee_ocd_ids", pa.string()),
        ("source_release_id", pa.string()),
    ]
)

_COUNTY_DEPT_TAIL_RE = (
    r"\s+(GOVERNMENT|COMMISSION|BOARD|CLERK|OFFICE|ELECTION|ELECTIONS|SHERIFF|COURT|"
    r"TREASURER|ASSESSOR|AUDITOR|RECORDER|TAX|PUBLIC|DEPARTMENT|DISTRICT|STATE|OF|THE|"
    r"[A-Z]{2}).*$"
)
_INDEP_CITY_TAIL_RE = (
    r"\s+(GOVERNMENT|OFFICE|ELECTION|ELECTIONS|REGISTRAR|CLERK|BOARD|PUBLIC|POLICE|FIRE|"
    r"SCHOOL|SHERIFF|COURT|COLLECTOR|TREASURER|COMMISSIONER|COMMONWEALTH|VIRGINIA|"
    r"MARYLAND|MISSOURI|NEVADA|VA|MD|MO|NV).*$"
)
_MUNI_TAIL_RE = (
    r"\s+(TOWN|TOWNSHIP|CITY|VILLAGE|BOROUGH|MUNICIPALITY|GOVERNMENT|HALL|CLERK|OFFICE|"
    r"POLICE|FIRE|LIBRARY|PUBLIC|SCHOOL|ELECTION|ELECTIONS|BOARD|SELECTMEN|COUNCIL|"
    r"UTILITIES|MA|CT|ME|NH|RI|VT|WI).*$"
)

CISA_CROSSWALK_VIEWS_SQL = (
    r"""
CREATE OR REPLACE TEMP VIEW county_norm AS
SELECT
    county_fips_2022,
    State_Abbr,
    county_name,
    upper(regexp_replace(
        regexp_replace(trim(county_name), '[.,''’]', '', 'g'),
        '\s+', ' ', 'g'
    )) AS county_clean,
    upper(regexp_replace(
        regexp_replace(
            regexp_replace(
                trim(county_name),
                '\s+(COUNTY|PARISH|BOROUGH|CENSUS AREA|MUNICIPALITY|CITY AND BOROUGH|MUNICIPIO)$',
                '',
                'i'
            ),
            '[.,''’]', '', 'g'
        ),
        '\s+', ' ', 'g'
    )) AS county_base,
    (regexp_matches(upper(county_name), '\s+CITY$')
     AND State_Abbr IN ('VA', 'MD', 'MO', 'NV')) AS is_indep_city
FROM dim_counties;

CREATE OR REPLACE TEMP VIEW cisa_parsed AS
SELECT
    domain_name,
    domain_type_raw,
    organization_name,
    state AS State_Abbr,
    coalesce(has_security_contact_email, false) AS has_security_contact_email,
    left(coalesce(observed_at, ''), 10) AS observed_date,
    regexp_matches(
        lower(coalesce(domain_name, '') || ' ' || coalesce(organization_name, '')),
        '(election|elect|voter|voting|registrar|ballot|\bboe\b|\bsoe\b)'
    ) AS is_election_keyword,
    upper(regexp_replace(
        regexp_replace(trim(coalesce(organization_name, '')), '[.,''’]', '', 'g'),
        '\s+', ' ', 'g'
    )) AS org_clean
FROM cisa_src
WHERE domain_type_raw IN ('County', 'City');

CREATE OR REPLACE TEMP VIEW cisa_county_tokens AS
SELECT
    *,
    CASE
        WHEN regexp_matches(org_clean, 'CITY AND COUNTY OF ([A-Z0-9 \-]+)') THEN
            trim(regexp_extract(org_clean, 'CITY AND COUNTY OF ([A-Z0-9 \-]+)', 1))
        WHEN regexp_matches(org_clean, '\b(COUNTY|PARISH|BOROUGH) OF ([A-Z0-9 \-]+)') THEN
            trim(regexp_replace(
                regexp_extract(org_clean, '\b(?:COUNTY|PARISH|BOROUGH) OF ([A-Z0-9 \-]+)', 1),
                '"""
    + _COUNTY_DEPT_TAIL_RE
    + r"""',
                ''
            ))
        WHEN regexp_matches(org_clean, '^([A-Z0-9 \-]+?)\s+(COUNTY|PARISH|BOROUGH)\b') THEN
            trim(regexp_extract(org_clean, '^([A-Z0-9 \-]+?)\s+(COUNTY|PARISH|BOROUGH)\b', 1))
        ELSE NULL
    END AS county_token,
    CASE
        -- Match VA/MD/MO/NV independent cities strictly from organization_name.
        -- Allow County-typed consolidated cities (e.g. Carson City, NV) while protecting
        -- counties containing "City" in their name (e.g. James City County, VA).
        WHEN domain_type_raw IN ('City', 'County')
         AND State_Abbr IN ('VA', 'MD', 'MO', 'NV')
         AND NOT regexp_matches(org_clean, '\b(COUNTY|TOWN OF)\b') THEN
            CASE
                WHEN regexp_matches(org_clean, '^CITY OF ([A-Z0-9 \-]+)') THEN
                    regexp_replace(
                        trim(regexp_replace(
                            regexp_extract(org_clean, '^CITY OF ([A-Z0-9 \-]+)', 1),
                            '"""
    + _INDEP_CITY_TAIL_RE
    + r"""',
                            ''
                        )),
                        '\s+CITY$',
                        ''
                    ) || ' CITY'
                WHEN regexp_matches(org_clean, '^([A-Z0-9 \-]+?)\s+CITY\b') THEN
                    trim(regexp_extract(org_clean, '^([A-Z0-9 \-]+?)\s+CITY\b', 1)) || ' CITY'
                ELSE NULL
            END
        ELSE NULL
    END AS indep_city_token
FROM cisa_parsed;

CREATE OR REPLACE TEMP VIEW county_domain_matches AS
SELECT DISTINCT
    p.domain_name,
    c.county_fips_2022,
    CASE WHEN c.is_indep_city THEN 'independent_city' ELSE 'county_exact' END AS match_tier,
    p.has_security_contact_email,
    p.is_election_keyword,
    p.observed_date
FROM cisa_county_tokens p
JOIN county_norm c
  ON c.State_Abbr = p.State_Abbr
 AND (
     (NOT c.is_indep_city AND p.county_token IS NOT NULL AND (
         p.county_token = c.county_base
         OR p.county_token || ' COUNTY' = c.county_clean
         OR p.org_clean = c.county_clean
         OR regexp_replace(p.county_token, '^SAINT ', 'ST ')
            = regexp_replace(c.county_base, '^SAINT ', 'ST ')
         OR regexp_replace(p.county_token, '^ST ', 'SAINT ')
            = regexp_replace(c.county_base, '^ST ', 'SAINT ')
     ))
     OR (c.is_indep_city AND p.indep_city_token IS NOT NULL AND (
         p.indep_city_token = c.county_clean
         OR regexp_replace(p.indep_city_token, '^ST ', 'SAINT ')
            = regexp_replace(c.county_clean, '^ST ', 'SAINT ')
         OR regexp_replace(p.indep_city_token, '^SAINT ', 'ST ')
            = regexp_replace(c.county_clean, '^SAINT ', 'ST ')
     ))
 );

CREATE OR REPLACE TEMP VIEW county_matches_unique AS
SELECT m.*
FROM county_domain_matches m
JOIN (
    SELECT domain_name
    FROM county_domain_matches
    GROUP BY domain_name
    HAVING count(DISTINCT county_fips_2022) = 1
) u ON u.domain_name = m.domain_name;

CREATE OR REPLACE TEMP VIEW vcu_ne_wi AS
SELECT
    canonical_geo_id,
    State_Abbr,
    Jurisdiction_Name,
    county_fips_2022,
    upper(regexp_replace(
        regexp_replace(
            regexp_replace(trim(coalesce(normalized_muni_name, '')), '\s+00$', ''),
            '[.,''’]', '', 'g'
        ),
        '\s+', ' ', 'g'
    )) AS muni_key,
    CASE
        WHEN State_Abbr = 'WI'
         AND regexp_matches(upper(Jurisdiction_Name), '^CITY OF\b|\bCITY$') THEN 'city'
        WHEN State_Abbr = 'WI'
         AND regexp_matches(upper(Jurisdiction_Name), '^VILLAGE OF\b|\bVILLAGE$') THEN 'village'
        WHEN State_Abbr = 'WI'
         AND regexp_matches(upper(Jurisdiction_Name), '^TOWN OF\b|\bTOWN$') THEN 'town'
        ELSE 'muni'
    END AS muni_kind
FROM dim_vcu
WHERE State_Abbr IN ('CT', 'MA', 'ME', 'NH', 'RI', 'VT', 'WI')
  AND is_sub_county_vcu IS TRUE;

CREATE OR REPLACE TEMP VIEW vcu_ne_wi_unique_typed AS
SELECT v.*
FROM vcu_ne_wi v
JOIN (
    SELECT State_Abbr, muni_kind, muni_key
    FROM vcu_ne_wi
    GROUP BY 1, 2, 3
    HAVING count(*) = 1
) u ON u.State_Abbr = v.State_Abbr AND u.muni_kind = v.muni_kind AND u.muni_key = v.muni_key;

CREATE OR REPLACE TEMP VIEW vcu_ne_wi_unique_name AS
SELECT v.*
FROM vcu_ne_wi v
JOIN (
    SELECT State_Abbr, muni_key
    FROM vcu_ne_wi
    GROUP BY 1, 2
    HAVING count(*) = 1
) u ON u.State_Abbr = v.State_Abbr AND u.muni_key = v.muni_key;

CREATE OR REPLACE TEMP VIEW cisa_muni_ne_wi AS
SELECT
    domain_name,
    State_Abbr,
    has_security_contact_email,
    is_election_keyword,
    observed_date,
    CASE
        WHEN State_Abbr = 'WI' AND regexp_matches(org_clean, '\bCITY OF\b|\bCITY\b') THEN 'city'
        WHEN State_Abbr = 'WI'
         AND regexp_matches(org_clean, '\bVILLAGE OF\b|\bVILLAGE\b') THEN 'village'
        WHEN State_Abbr = 'WI'
         AND regexp_matches(org_clean, '\b(TOWN|TOWNSHIP) OF\b|\b(TOWN|TOWNSHIP)\b') THEN 'town'
        ELSE 'muni'
    END AS org_kind,
    upper(regexp_replace(
        regexp_replace(
            regexp_replace(
                regexp_replace(
                    org_clean,
                    '^(TOWN|TOWNSHIP|CITY|VILLAGE|BOROUGH|PLANTATION) OF\s+',
                    ''
                ),
                '"""
    + _MUNI_TAIL_RE
    + r"""',
                ''
            ),
            '[.,''’]', '', 'g'
        ),
        '\s+', ' ', 'g'
    )) AS org_muni_key
FROM cisa_parsed
WHERE domain_type_raw = 'City'
  AND State_Abbr IN ('CT', 'MA', 'ME', 'NH', 'RI', 'VT', 'WI');

CREATE OR REPLACE TEMP VIEW vcu_domain_matches AS
SELECT DISTINCT
    m.domain_name,
    coalesce(vt.canonical_geo_id, va.canonical_geo_id) AS canonical_geo_id,
    coalesce(vt.State_Abbr, va.State_Abbr) AS State_Abbr,
    coalesce(vt.county_fips_2022, va.county_fips_2022) AS county_fips_2022,
    coalesce(vt.Jurisdiction_Name, va.Jurisdiction_Name) AS jurisdiction_name,
    m.has_security_contact_email,
    m.is_election_keyword,
    m.observed_date
FROM cisa_muni_ne_wi m
LEFT JOIN vcu_ne_wi_unique_typed vt
  ON m.State_Abbr = 'WI' AND m.org_kind <> 'muni'
 AND vt.State_Abbr = m.State_Abbr
 AND vt.muni_kind = m.org_kind
 AND vt.muni_key = m.org_muni_key
LEFT JOIN vcu_ne_wi_unique_name va
  ON (m.State_Abbr <> 'WI' OR m.org_kind = 'muni')
 AND va.State_Abbr = m.State_Abbr
 AND va.muni_key = m.org_muni_key
WHERE coalesce(vt.canonical_geo_id, va.canonical_geo_id) IS NOT NULL;
"""
)


def cisa_coverage_select_sql(scope_lit: str, obs_lit: str) -> str:
    """Return final deterministic SELECT combining county and NE/WI VCU CISA coverage."""
    return f"""
    WITH county_agg AS (
        SELECT
            'county' AS geo_grain,
            c.county_fips_2022 AS geo_code,
            c.State_Abbr,
            c.county_fips_2022,
            c.county_name AS jurisdiction_name,
            CAST(count(DISTINCT m.domain_name) AS BIGINT) AS dotgov_domain_count,
            count(DISTINCT m.domain_name) > 0 AS has_dotgov_registration,
            CAST(count(DISTINCT CASE WHEN m.is_election_keyword
                THEN m.domain_name END) AS BIGINT) AS election_keyword_domain_count,
            CAST(count(DISTINCT CASE WHEN m.has_security_contact_email
                THEN m.domain_name END) AS BIGINT) AS security_contact_configured_count,
            CASE WHEN count(DISTINCT m.domain_name) > 0 THEN
                array_to_string(list_slice(list_sort(list(DISTINCT m.domain_name)), 1, 5), '; ')
            END AS sample_domains,
            coalesce(min(m.match_tier), 'none') AS primary_match_tier,
            {scope_lit} AS registration_scope_label,
            coalesce(max(nullif(m.observed_date, '')), {obs_lit}) AS observed_at
        FROM dim_counties c
        LEFT JOIN county_matches_unique m ON m.county_fips_2022 = c.county_fips_2022
        GROUP BY c.county_fips_2022, c.State_Abbr, c.county_name
    ),
    vcu_agg AS (
        SELECT
            'vcu_muni' AS geo_grain,
            v.canonical_geo_id AS geo_code,
            v.State_Abbr,
            v.county_fips_2022,
            v.jurisdiction_name,
            CAST(count(DISTINCT v.domain_name) AS BIGINT) AS dotgov_domain_count,
            true AS has_dotgov_registration,
            CAST(count(DISTINCT CASE WHEN v.is_election_keyword
                THEN v.domain_name END) AS BIGINT) AS election_keyword_domain_count,
            CAST(count(DISTINCT CASE WHEN v.has_security_contact_email
                THEN v.domain_name END) AS BIGINT) AS security_contact_configured_count,
            array_to_string(list_slice(list_sort(list(DISTINCT v.domain_name)), 1, 5), '; ')
                AS sample_domains,
            'vcu_town_unique' AS primary_match_tier,
            {scope_lit} AS registration_scope_label,
            coalesce(max(nullif(v.observed_date, '')), {obs_lit}) AS observed_at
        FROM vcu_domain_matches v
        GROUP BY v.canonical_geo_id, v.State_Abbr, v.county_fips_2022, v.jurisdiction_name
    )
    SELECT * FROM county_agg
    UNION ALL
    SELECT * FROM vcu_agg
    ORDER BY geo_grain, State_Abbr, geo_code
    """


def openstates_summary_select_sql(people_lit: str, orgs_lit: str, rel_lit: str) -> str:
    """Return deterministic state-level OpenStates active officials & committees SELECT."""
    return f"""
    WITH active_people AS (
        SELECT
            upper(trim(state_code)) AS State_Abbr,
            count(*) AS active_state_officials_count,
            count(*) FILTER (WHERE role_bucket = 'legislature') AS active_legislators_count,
            count(*) FILTER (WHERE role_bucket = 'executive') AS active_executives_count
        FROM read_parquet({people_lit})
        WHERE upper(trim(coalesce(state_code, ''))) <> 'US'
          AND lower(trim(coalesce(record_status, ''))) = 'active'
          AND length(trim(coalesce(state_code, ''))) = 2
        GROUP BY 1
    ),
    state_orgs AS (
        SELECT
            upper(trim(state_code)) AS State_Abbr,
            ocd_organization_id,
            trim(coalesce(name, '')) AS org_name,
            regexp_matches(
                lower(coalesce(name, '')),
                '(election|voting|voter|ethics|rules|suffrage|ballot|campaign|redistrict)'
            ) AS is_election_committee
        FROM read_parquet({orgs_lit})
        WHERE upper(trim(coalesce(state_code, ''))) <> 'US'
          AND lower(trim(coalesce(classification, ''))) = 'committee'
          AND length(trim(coalesce(state_code, ''))) = 2
    ),
    org_agg AS (
        SELECT
            State_Abbr,
            count(DISTINCT ocd_organization_id) AS state_committees_count,
            count(DISTINCT CASE WHEN is_election_committee THEN ocd_organization_id END)
                AS election_committees_count,
            CASE WHEN count(DISTINCT CASE WHEN is_election_committee
                THEN ocd_organization_id END) > 0
            THEN array_to_string(
                list_slice(
                    list_sort(list(DISTINCT CASE WHEN is_election_committee THEN org_name END)),
                    1,
                    10
                ),
                '; '
            ) END AS election_committee_names,
            CASE WHEN count(DISTINCT CASE WHEN is_election_committee
                THEN ocd_organization_id END) > 0
            THEN array_to_string(
                list_slice(
                    list_sort(
                        list(DISTINCT CASE WHEN is_election_committee THEN ocd_organization_id END)
                    ),
                    1,
                    10
                ),
                '; '
            ) END AS election_committee_ocd_ids
        FROM state_orgs
        GROUP BY State_Abbr
    ),
    all_states AS (
        SELECT State_Abbr FROM active_people
        UNION
        SELECT State_Abbr FROM org_agg
    )
    SELECT
        s.State_Abbr,
        CAST(coalesce(p.active_state_officials_count, 0) AS BIGINT) AS active_state_officials_count,
        CAST(coalesce(p.active_legislators_count, 0) AS BIGINT) AS active_legislators_count,
        CAST(coalesce(p.active_executives_count, 0) AS BIGINT) AS active_executives_count,
        CAST(coalesce(o.state_committees_count, 0) AS BIGINT) AS state_committees_count,
        CAST(coalesce(o.election_committees_count, 0) AS BIGINT) AS election_committees_count,
        o.election_committee_names,
        o.election_committee_ocd_ids,
        {rel_lit} AS source_release_id
    FROM all_states s
    LEFT JOIN active_people p ON p.State_Abbr = s.State_Abbr
    LEFT JOIN org_agg o ON o.State_Abbr = s.State_Abbr
    ORDER BY s.State_Abbr
    """
