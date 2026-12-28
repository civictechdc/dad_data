-- Known errors that affect one town or city in one year.
WITH repaired_turnout AS (
  SELECT DISTINCT "Year", "State_Abbr", "FIPSCode" AS fips_10_digit
  FROM corrections
  WHERE action = 'set' AND level = 'row' AND columns = 'turnout_tot' AND "FIPSCode" IS NOT NULL
)
SELECT k."Year", k."State_Abbr", k.fips_10_digit, true AS any_error,
       bool_or(array_has(k.marks, 'registration') AND NOT coalesce(k.is_whole_county, false)) AS registration_error,
       bool_or(array_has(k.marks, 'mail') AND NOT coalesce(k.is_whole_county, false)) AS mail_swap,
       bool_or(array_has(k.marks, 'turnout') AND NOT coalesce(k.is_whole_county, false) AND r.fips_10_digit IS NULL) AS turnout_error
FROM known_errors k
LEFT JOIN repaired_turnout r
  ON r."Year" = k."Year" AND r."State_Abbr" = k."State_Abbr" AND r.fips_10_digit = k.fips_10_digit
WHERE NOT k.is_statewide AND k.fips_10_digit IS NOT NULL
GROUP BY k."Year", k."State_Abbr", k.fips_10_digit
