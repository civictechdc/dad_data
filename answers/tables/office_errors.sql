-- Known errors that affect one town, city, or local board in one year.
WITH repaired_turnout AS (
  SELECT "Year", "State_Abbr", nullif(trim("FIPSCode"), '') AS geo_id
  FROM corrections
  WHERE action = 'set' AND level = 'row' AND columns = 'turnout_tot'
    AND nullif(trim("FIPSCode"), '') IS NOT NULL
  UNION
  SELECT "Year", "State_Abbr", nullif(trim(canonical_geo_id), '') AS geo_id
  FROM corrections
  WHERE action = 'set' AND level = 'row' AND columns = 'turnout_tot'
    AND nullif(trim(canonical_geo_id), '') IS NOT NULL
)
SELECT k."Year", k."State_Abbr", k.canonical_geo_id, max(k.fips_10_digit) AS fips_10_digit,
       true AS any_error,
       bool_or(array_has(k.marks, 'registration') AND NOT coalesce(k.is_whole_county, false)) AS registration_error,
       bool_or(array_has(k.marks, 'mail') AND NOT coalesce(k.is_whole_county, false)) AS mail_swap,
       bool_or(array_has(k.marks, 'pollworkers') AND NOT coalesce(k.is_whole_county, false)) AS pollworker_swap,
       bool_or(array_has(k.marks, 'turnout') AND NOT coalesce(k.is_whole_county, false) AND r.geo_id IS NULL) AS turnout_error
FROM known_errors k
LEFT JOIN repaired_turnout r
  ON r."Year" = k."Year" AND r."State_Abbr" = k."State_Abbr" AND r.geo_id = k.canonical_geo_id
WHERE NOT k.is_statewide
  AND k.canonical_geo_id IS NOT NULL
  AND NOT regexp_like(k.canonical_geo_id, '^\d{5}$')
GROUP BY k."Year", k."State_Abbr", k.canonical_geo_id
