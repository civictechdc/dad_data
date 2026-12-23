SELECT
  "Year",
  county_fips_2022,
  left(county_fips_2022, 2) AS state_fips,
  "State_Abbr",
  bool_or(is_full_count_year) AS is_full_count_year,
  count(*) FILTER (WHERE unit_type = 'county') > 0 AS has_county_gov,
  count(*) FILTER (WHERE unit_type <> 'county') AS city_and_town_count,
  sum(general_revenue_usd) AS total_general_revenue_usd,
  sum(general_expenditure_usd) AS total_general_expenditure_usd,
  sum(code_89_usd) AS code_89_total_usd,
  sum(general_expenditure_usd) FILTER (WHERE unit_type = 'county') AS county_gov_general_expenditure_usd,
  sum(code_89_usd) FILTER (WHERE unit_type = 'county') AS county_gov_code_89_total_usd
FROM local_government_finances
WHERE county_fips_2022 IS NOT NULL
GROUP BY "Year", county_fips_2022, "State_Abbr"
