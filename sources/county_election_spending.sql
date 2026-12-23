WITH one_government AS (
  SELECT "Year", county_fips_2022, state_fips, "State_Abbr", nullif(total_election_expenditure, 0) AS election_spending
  FROM ca_county_election_spending
  UNION ALL
  SELECT "Year", county_fips_2022, state_fips, "State_Abbr", election_spending FROM ny_county_election_spending
  UNION ALL
  SELECT "Year", county_fips_2022, state_fips, "State_Abbr", election_spending FROM va_county_election_spending
  UNION ALL
  SELECT "Year", county_fips_2022, state_fips, "State_Abbr", election_spending FROM wa_county_election_spending
)
SELECT *, 1 AS places_reporting, true AS is_complete
FROM one_government
WHERE election_spending IS NOT NULL
UNION ALL
SELECT
  "Year",
  county_fips_2022,
  state_fips,
  "State_Abbr",
  sum(amount) AS election_spending,
  count(DISTINCT place_id) AS places_reporting,
  bool_or(place_type = 'county') AND bool_or(place_type <> 'county') AS is_complete
FROM mi_election_spending
GROUP BY "Year", county_fips_2022, state_fips, "State_Abbr"
