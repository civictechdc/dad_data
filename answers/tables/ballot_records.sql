-- Ballots and unmarked or over-marked contests by place, from published ballot-by-ballot records.
-- Some systems can't tell the two kinds of lost vote apart, so there only their sum is kept.
WITH county_lookup AS (
  SELECT "State_Abbr", name, min(county) AS county
  FROM (
    SELECT DISTINCT "State_Abbr", code AS county, trim(regexp_replace(regexp_replace(regexp_replace(upper(trim(county_name)), '\s*\(PART\)\s*$', ''),
             '\s+(COUNTY|PARISH|BOROUGH|CENSUS AREA|MUNICIPALITY|CITY AND BOROUGH|PLANNING REGION)$', ''), '[^A-Z0-9]+', ' ', 'g')) AS name
    FROM county_codes
    WHERE version = 2022 AND left(code, 3) <> '091'
  ) c
  GROUP BY "State_Abbr", name
  HAVING count(DISTINCT county) = 1
), existing_records AS (
  -- Minneapolis lies inside one district, the 5th. New York City's ranked contest was a primary, so
  -- where a general election is on file it adds only ranked ballots.
  SELECT CASE b."State_Abbr" WHEN 'AK' THEN 'ak_cvr' WHEN 'MN' THEN 'minneapolis_rcv_cvr' ELSE 'nyc_rcv_cvr' END AS source,
         CASE b."State_Abbr" WHEN 'AK' THEN 'state' WHEN 'MN' THEN 'district' ELSE 'county' END AS kind, b."Year", b."State_Abbr",
         CASE b."State_Abbr" WHEN 'MN' THEN '2705' ELSE b.county END AS county, b.ballots, b.under, b.over, CAST(NULL AS DOUBLE) AS residual, b.exhausted,
         g.county IS NOT NULL AS is_only_ranked, 'all_contests' AS scope
  FROM ballots_by_contest b
  LEFT JOIN (SELECT DISTINCT "Year", county FROM nyc_ballots) g ON g."Year" = b."Year" AND g.county = b.county
  UNION ALL
  SELECT CASE county WHEN '32003' THEN 'clark_nv_cvr' ELSE 'nv_2026g_cvr' END, 'county', "Year", "State_Abbr", county, ballots, under, over, residual, NULL, false, 'all_contests'
  FROM nv_ballots
  UNION ALL SELECT 'nyc_ed_cvr', 'county', "Year", "State_Abbr", county, ballots, NULL, NULL, residual, NULL, false, 'all_contests' FROM nyc_ballots
  UNION ALL
  SELECT 'kuriwaki_2020', CASE WHEN k.county IS NULL AND code(k.county_name) = 'statewide' THEN 'state' ELSE 'county' END, k."Year", k."State_Abbr",
         coalesce(k.county, n.county), ballots, under, over, residual, NULL, false, 'top_federal_only'
  FROM kuriwaki_ballots k
  LEFT JOIN county_lookup n
    ON k.county IS NULL AND n."State_Abbr" = k."State_Abbr"
   AND n.name = trim(regexp_replace(regexp_replace(upper(trim(k.county_name)), '\s+(COUNTY|PARISH|BOROUGH|CENSUS AREA|MUNICIPALITY|CITY AND BOROUGH|PLANNING REGION)$', ''), '[^A-Z0-9]+', ' ', 'g'))
  UNION ALL SELECT 'ga_cvr', 'county', "Year", "State_Abbr", county, ballots, NULL, NULL, residual, NULL, false, 'all_contests' FROM ga_ballots
  UNION ALL SELECT 'wi_dane_2026g_cvr', 'county', "Year", "State_Abbr", county, ballots, under, over, residual, NULL, false, 'all_contests' FROM dane_wi_ballots
), existing_resolved AS (
  SELECT source, kind, "Year", coalesce(r."State_Abbr", s."State_Abbr") AS "State_Abbr",
         CASE kind WHEN 'state' THEN coalesce(r."State_Abbr", s."State_Abbr") ELSE county END AS place,
         ballots, under, over, residual, exhausted, is_only_ranked, scope
  FROM existing_records r
  LEFT JOIN dim_state s ON kind = 'county' AND s.state_fips = left(county, 2)
), existing_county_keys AS (
  SELECT DISTINCT "Year", place
  FROM existing_resolved
  WHERE kind = 'county' AND place IS NOT NULL
), existing_state_keys AS (
  SELECT DISTINCT "Year", "State_Abbr"
  FROM existing_resolved
  WHERE kind = 'state' AND "State_Abbr" IS NOT NULL
), silver_admitted AS (
  -- Legacy statewide records take precedence over both levels. Only at-large districts
  -- can use a statewide total when district_ballot_records applies the crosswalk.
  SELECT 'silver_official_' || s.canonical_source_group AS source, s.geo_grain AS kind, s."Year", s."State_Abbr",
         CASE s.geo_grain WHEN 'state' THEN s."State_Abbr" ELSE s.county_fips_2022 END AS place,
         s.all_contests_ballot_evaluations AS ballots,
         CASE WHEN s.residual_reporting_mode = 'separable_explicit' THEN s.all_contests_undervotes END AS under,
         CASE WHEN s.residual_reporting_mode = 'separable_explicit' THEN s.all_contests_overvotes END AS over,
         s.all_contests_residual_votes AS residual,
         s.residual_reporting_mode = 'separable_explicit' AND s.all_contests_overvotes IS NULL AS masked,
         CAST(NULL AS DOUBLE) AS exhausted,
         false AS is_only_ranked,
         CASE WHEN s.cvr_contest_scope = 'top_federal_only' THEN 'top_federal_only' ELSE 'all_contests' END AS scope
  FROM silver_cvr_county_forensics_rollup s
  LEFT JOIN existing_county_keys ec ON s.geo_grain = 'county' AND ec."Year" = s."Year" AND ec.place = s.county_fips_2022
  LEFT JOIN existing_state_keys es ON es."Year" = s."Year" AND es."State_Abbr" = s."State_Abbr"
  WHERE s.trust_lane = 'official'
    AND s.source_trust = 'official_or_primary'
    AND s.reconciled_vs_official IS TRUE
    AND s.reconciliation_grade IN ('reconciled_strict_1pct', 'reconciled_within_5pct')
    AND s.residual_reporting_mode IN ('separable_explicit', 'combined_residual_only')
    AND s.cvr_contest_scope IN ('all', 'all_contests', 'top_federal_only')
    AND s.partial_cvr_coverage IS FALSE
    AND ((s.geo_grain = 'county' AND s.county_fips_2022 IS NOT NULL) OR s.geo_grain = 'state')
    AND s.election_type = 'general'
    AND s."Year" % 2 = 0
    AND s.all_contests_ballot_evaluations > 0
    AND (s.all_contests_residual_votes IS NOT NULL
         OR (s.residual_reporting_mode = 'separable_explicit' AND s.all_contests_overvotes IS NULL))
    AND ec.place IS NULL
    AND es."State_Abbr" IS NULL
), totals AS (
  SELECT source, kind, "Year", "State_Abbr", place, ballots, under, over, is_only_ranked, exhausted, scope,
         coalesce(residual, CASE WHEN coalesce(under, over) IS NOT NULL THEN coalesce(under, 0.0) + coalesce(over, 0.0) END) AS residual, false AS masked
  FROM existing_resolved
  UNION ALL
  SELECT source, kind, "Year", "State_Abbr", place, ballots, under, over, is_only_ranked, exhausted, scope, residual, masked
  FROM silver_admitted
), checked AS (
  -- Protect legacy files before addition. A district total and its other
  -- counties would identify a single masked county by subtraction.
  SELECT *, NOT is_only_ranked AND (masked OR (over > 0 AND over < 11) IS TRUE) AS hide,
         (residual > 0 AND over = 0 AND (under = 0 OR (under = residual AND source IN ('clark_nv_cvr', 'nyc_ed_cvr')))) IS TRUE AS is_mixed
  FROM totals
  WHERE "State_Abbr" IS NOT NULL AND place IS NOT NULL
), kept AS (
  SELECT source, kind, "Year", "State_Abbr", place, scope, unless(is_only_ranked, ballots) AS ballots, unless(is_only_ranked OR is_mixed OR hide, under) AS under,
         unless(is_only_ranked OR is_mixed OR hide, over) AS over, hide,
         unless(is_only_ranked OR (hide AND residual <= 12), residual) AS residual,
         CASE WHEN exhausted IS NOT NULL THEN ballots END AS ranked_ballots, exhausted
  FROM checked
)
SELECT kind, "Year", "State_Abbr", place, sum(ballots) AS ballots,
       unless(bool_or(hide OR residual > 0 AND (under IS NULL OR over IS NULL)) IS TRUE, sum(under)) AS under,
       unless(bool_or(hide OR residual > 0 AND (under IS NULL OR over IS NULL)) IS TRUE, sum(over)) AS over,
       unless(bool_or(hide AND residual IS NULL), sum(residual)) AS residual, sum(ranked_ballots) AS ranked_ballots, sum(exhausted) AS exhausted,
       array_agg(DISTINCT source) AS sources, array_agg(DISTINCT scope) AS scopes, bool_or(hide) AS has_hidden_overvotes
FROM kept
GROUP BY kind, "Year", "State_Abbr", place
