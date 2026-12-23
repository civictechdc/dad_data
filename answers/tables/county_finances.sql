-- What local governments spent, from the Census finance survey: the county government where there
-- is one, otherwise all local governments together.
WITH units AS (
  SELECT *, has_county_gov IS TRUE AS is_county,
         -- A county government that the full count found but this year's sample skipped.
         has_county_gov IS NOT TRUE AND NOT is_full_count_year
           AND bool_or(has_county_gov IS TRUE AND is_full_count_year) OVER (PARTITION BY county_fips_2022) IS TRUE AS is_skipped
  FROM alfin_county_units
), spending AS (
  SELECT *, CASE WHEN is_county THEN county_gov_code_89_total_usd WHEN NOT is_skipped THEN code_89_total_usd END AS general,
         CASE WHEN is_county THEN county_gov_general_expenditure_usd WHEN NOT is_skipped THEN total_general_expenditure_usd END AS total
  FROM units
)
SELECT "Year", county_fips_2022,
       CASE WHEN general > 0 THEN general END AS alfin_code89_general_gov_usd,
       CASE WHEN total > 0 THEN total END AS alfin_total_direct_exp_usd,
       CASE WHEN is_full_count_year THEN 'census_5yr' ELSE 'annual_sample' END AS alfin_survey_kind, CASE WHEN NOT is_skipped THEN has_county_gov END AS alfin_has_county_gov,
       CASE WHEN is_county THEN 'county_gov_only' ELSE 'all_local_units_combined' END AS alfin_unit_scope
FROM spending
WHERE general > 0 OR total > 0
