-- What each known error in the survey marks, in each of its years: a town, a county, or a whole
-- state (`is_statewide`). Answers that the file lost are in `lost_answer_errors`.
WITH errors AS (
  SELECT erratum_id, state_abbr, scope, places, marks,
         CAST(unnest(string_to_array(years, ';')) AS BIGINT) AS "Year",
         places IS NULL AND erratum_id IN (
           'MD_2006_PRE2020_REPORTING_GAPS',
           'NY_2006_PRE2020_REPORTING_GAPS',
           'WI_2006_PRE2020_REPORTING_GAPS',
           'MA_2024_PWORKER_STATUTORY_FLOOR',
           'MA_2020_MEDSL_BLANKS_IN_OTHER',
           'ME_2020_MEDSL_BLANKS_IN_OTHER',
           'CT_2006_ALL_VOTERS_ON_ELECTION_DAY',
           'ME_2006_MAIL_BALLOTS_TWICE',
           'NH_2006_ALL_VOTERS_ON_ELECTION_DAY'
         ) AS is_legacy_statewide
  FROM upstream_errata
  WHERE marks IS NOT NULL AND NOT array_has(string_to_array(marks, ';'), 'answers_lost')
), local_corrections AS (
  SELECT erratum_id, "Year", "State_Abbr" AS state_abbr, canonical_geo_id,
         bool_or(level = 'row' AND regexp_like(canonical_geo_id, '^\d{5}$')) AS is_county_row
  FROM corrections
  WHERE level IN ('row', 'county_total') AND canonical_geo_id IS NOT NULL
  GROUP BY erratum_id, "Year", "State_Abbr", canonical_geo_id
), historical AS (
  SELECT canonical_geo_id,
         max(nullif(trim(county_fips_2022), '')) AS county_fips_2022,
         max(code(geo_resolution)) AS geo_resolution
  FROM historical_places
  GROUP BY canonical_geo_id
), bridge_counties AS (
  SELECT canonical_geo_id, min(county_fips_2022) AS county_fips_2022
  FROM eavs_geo_bridge
  WHERE canonical_geo_id IS NOT NULL AND county_fips_2022 IS NOT NULL
  GROUP BY canonical_geo_id
  HAVING count(DISTINCT county_fips_2022) = 1
), main_cities AS (
  SELECT place_id, min(county_fips_2022) AS county_fips_2022
  FROM split_cities
  WHERE is_main AND place_id IS NOT NULL AND county_fips_2022 IS NOT NULL
  GROUP BY place_id
  HAVING count(DISTINCT county_fips_2022) = 1
), placed AS (
  -- True statewide errors, plus 9 legacy multi_jurisdiction errata covering 100% of offices or
  -- statewide MEDSL/pollworker floors (tracked in seaw5dd-7ebh for scope='statewide' cleanup).
  SELECT e."Year", e.state_abbr, e.marks,
         CAST(NULL AS VARCHAR) AS fips_10_digit,
         CAST(NULL AS VARCHAR) AS canonical_geo_id,
         true AS is_statewide,
         false AS is_county_row
  FROM errors e
  WHERE code(e.scope) = 'statewide' OR e.is_legacy_statewide
  UNION ALL
  SELECT "Year", state_abbr, marks,
         place AS fips_10_digit,
         place AS canonical_geo_id,
         false AS is_statewide,
         false AS is_county_row
  FROM (
    SELECT "Year", state_abbr, marks,
           nullif(trim(unnest(string_to_array(places, ';'))), '') AS place
    FROM errors
    WHERE places IS NOT NULL
  ) u
  WHERE place IS NOT NULL
  UNION ALL
  -- Resolve empty-places local errata AND non-10-digit/uncovered local corrections on mixed-place
  -- errata (e.g., IL_BOARD_PEORIA, IL_BOARD_AURORA) without duplicating explicit places entries.
  SELECT e."Year", e.state_abbr, e.marks,
         CASE WHEN e.places IS NULL AND h.geo_resolution IN ('statewide', 'territory_statewide')
                THEN CAST(NULL AS VARCHAR)
              WHEN regexp_like(c.canonical_geo_id, '^\d{10}$')
                THEN c.canonical_geo_id
         END AS fips_10_digit,
         CASE WHEN e.places IS NULL AND h.geo_resolution IN ('statewide', 'territory_statewide')
                THEN CAST(NULL AS VARCHAR)
              ELSE c.canonical_geo_id
         END AS canonical_geo_id,
         coalesce(
           e.places IS NULL AND h.geo_resolution IN ('statewide', 'territory_statewide'),
           false
         ) AS is_statewide,
         CASE WHEN e.places IS NULL AND h.geo_resolution IN ('statewide', 'territory_statewide')
                THEN false
              ELSE c.is_county_row
         END AS is_county_row
  FROM errors e
  JOIN local_corrections c
    ON c.erratum_id = e.erratum_id
   AND c."Year" = e."Year"
   AND c.state_abbr = e.state_abbr
  LEFT JOIN historical h ON h.canonical_geo_id = c.canonical_geo_id
  WHERE coalesce(code(e.scope), '') <> 'statewide'
    AND NOT e.is_legacy_statewide
    AND (
      e.places IS NULL
      OR (
        NOT array_has(string_to_array(e.places, ';'), c.canonical_geo_id)
        AND NOT (
          regexp_like(c.canonical_geo_id, '^\d{5}$')
          AND array_has(string_to_array(e.places, ';'), c.canonical_geo_id || '00000')
        )
      )
    )
)
SELECT p."Year",
       p.state_abbr AS "State_Abbr",
       p.fips_10_digit,
       p.canonical_geo_id,
       p.is_statewide,
       CASE WHEN p.is_statewide THEN false
            WHEN h.geo_resolution IN ('statewide', 'territory_statewide', 'municipal_board') THEN false
            WHEN h5.geo_resolution IN ('statewide', 'territory_statewide', 'municipal_board') THEN false
            WHEN h.county_fips_2022 IS NOT NULL AND h.canonical_geo_id <> h.county_fips_2022 THEN false
            WHEN h5.county_fips_2022 IS NOT NULL AND h5.canonical_geo_id <> h5.county_fips_2022 THEN false
            WHEN p.fips_10_digit IS NOT NULL THEN right(p.fips_10_digit, 5) = '00000'
            ELSE p.is_county_row
       END AS is_whole_county,
       string_to_array(p.marks, ';') AS marks,
       CASE WHEN p.is_statewide THEN CAST(NULL AS VARCHAR)
            WHEN t.planning_region_fips IS NOT NULL THEN t.planning_region_fips
            WHEN h.canonical_geo_id IS NOT NULL
              THEN coalesce(h.county_fips_2022, b.county_fips_2022, s.county_fips_2022)
            WHEN h5.canonical_geo_id IS NOT NULL
              THEN coalesce(h5.county_fips_2022, b.county_fips_2022, s.county_fips_2022)
            WHEN b.county_fips_2022 IS NOT NULL THEN b.county_fips_2022
            WHEN s.county_fips_2022 IS NOT NULL THEN s.county_fips_2022
            WHEN regexp_like(p.canonical_geo_id, '^\d{5}$') AND left(p.canonical_geo_id, 2) <> '00'
              THEN p.canonical_geo_id
            WHEN regexp_like(p.fips_10_digit, '^\d{10}$') AND left(p.fips_10_digit, 2) <> '00'
              THEN left(p.fips_10_digit, 5)
       END AS county_fips_2022
FROM placed p
LEFT JOIN ct_towns t ON t.legacy_cousub_fips = p.canonical_geo_id
LEFT JOIN historical h ON h.canonical_geo_id = p.canonical_geo_id
LEFT JOIN historical h5
  ON h5.canonical_geo_id = left(p.fips_10_digit, 5)
 AND right(p.fips_10_digit, 5) = '00000'
LEFT JOIN bridge_counties b ON b.canonical_geo_id = p.canonical_geo_id
LEFT JOIN main_cities s ON s.place_id = p.canonical_geo_id
