-- Survey answers that the federal file lost, because it put other places' numbers on the row. An empty
-- cell then doesn't mean that the office left the question out.
WITH errors AS (
  SELECT state_abbr, places, affected_columns, CAST(unnest(string_to_array(years, ';')) AS BIGINT) AS "Year"
  FROM upstream_errata
  WHERE array_has(string_to_array(marks, ';'), 'answers_lost')
), placed AS (
  SELECT "Year", state_abbr, affected_columns, unnest(string_to_array(places, ';')) AS fips_10_digit FROM errors
), listed AS (
  SELECT "Year", state_abbr, fips_10_digit, unnest(string_to_array(affected_columns, ';')) AS variable FROM placed
)
SELECT DISTINCT l."Year", l.state_abbr AS "State_Abbr", t.eavs_row_id, l.variable
FROM listed l
JOIN timeseries t ON t."Year" = l."Year" AND t."State_Abbr" = l.state_abbr AND t."FIPSCode" = l.fips_10_digit
