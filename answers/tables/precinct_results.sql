-- The combined crosswalk can split a canonical California precinct into in-person
-- (sub NULL) and mail (sub A). Keep both vote counts before joining any population.
-- Keep conflicting QA, geography and race labels separate for downstream checks.
WITH selected AS (
  SELECT p.*, coalesce(p.qa_status, CASE WHEN r.release <> 'combined' THEN r.status END) AS status
  FROM precinct_releases r
  JOIN (
    SELECT 'combined' AS release, * FROM precinct_crosswalk_2024
    UNION ALL SELECT 'second', * FROM precinct_2024_expansion
    UNION ALL SELECT 'first', * FROM precinct_canonical_crosswalk
  ) p ON r.release = p.release AND r."State_Abbr" = p."State_Abbr"
  WHERE r.has_files
)
SELECT release, "Year", "State_Abbr", county_fips_2022, precinct, is_geographic_precinct, qa_status,
       sum(votes_geographic_only) AS votes_geographic_only,
       sum(votes_non_geo_quarantined) AS votes_non_geo_quarantined,
       bool_or(das_small_area_risk_flag) AS das_small_area_risk_flag, race_taxonomy_vintage, status
FROM selected
GROUP BY release, "Year", "State_Abbr", county_fips_2022, precinct, is_geographic_precinct,
         qa_status, race_taxonomy_vintage, status
