-- What Michigan, New York, Virginia and Washington say each county spent on elections, from their
-- own audits and reports. Michigan has two rows: the county clerk alone, and the clerk with every
-- city and township. Washington's cities pay their share back to the county, so only the county's
-- row counts there.
WITH michigan AS (
  SELECT "Year", county_fips_2022, sum(amount) AS everyone, sum(amount) FILTER (WHERE place_type = 'county') AS clerk,
         bool_or(place_type = 'county') AS has_county, bool_or(place_type <> 'county') AS has_towns
  FROM mi_spending
  GROUP BY "Year", county_fips_2022
), budgets AS (
  SELECT "Year", 'MI' AS "State_Abbr", county_fips_2022, 'mi_treasury_f65' AS source_system,
         'county_clerk_partial_authority' AS coa_scope_grade, 'county_gov_only' AS tier, 'county_general' AS revenue_source,
         clerk AS total, CAST(NULL AS DOUBLE) AS operating, CAST(NULL AS DOUBLE) AS capital, true AS adds_up,
         'mi_county_clerk_partial_authority_excludes_munis' AS flag
  FROM michigan WHERE has_county
  UNION ALL
  SELECT "Year", 'MI', county_fips_2022, 'mi_treasury_f65', 'election_only', 'county_plus_muni_twp_total', 'unsplit',
         everyone, NULL, NULL, true, CASE WHEN NOT (has_county AND has_towns) THEN 'mi_partial_unit_panel' END
  FROM michigan
  UNION ALL
  SELECT "Year", 'NY', county_fips_2022, 'ny_osc_st3', 'election_only', NULL, 'county_general',
         staff_pay + staff_benefits + contracts + equipment, staff_pay + staff_benefits + contracts, equipment, true, NULL
  FROM ny_spending
  UNION ALL
  -- Virginia's report has no numbers for a place that missed its audit.
  SELECT "Year", 'VA', county_fips_2022, 'va_apa_exhibit_c1', 'election_only', 'county_or_independent_city_full_authority', 'county_general',
         election_spending, NULL, NULL, election_spending IS NOT NULL,
         CASE WHEN general_government_spending IS NULL THEN 'non_filer_audit_missing'
              WHEN election_spending IS NULL THEN 'boe_unreported_or_bundled' END
  FROM va_spending
  UNION ALL
  -- Washington's counties book equipment somewhere else. Kitsap County pays for elections from a fund of
  -- its own that this account leaves out, and Klickitat County does since 2023.
  SELECT "Year", 'WA', county_fips_2022, 'wa_sao_fit', 'election_only', 'county_gov_full_authority', 'county_general',
         election_spending, election_spending AS operating, NULL, true,
         CASE WHEN election_spending = 0 THEN 'zero_reported_election_spend'
              WHEN county_fips_2022 = '53035' OR county_fips_2022 = '53039' AND "Year" >= 2023 THEN 'wa_election_fund_left_out' END
  FROM wa_spending
)
SELECT "Year", "Year" AS fiscal_year, "State_Abbr", county_fips_2022, county_fips_2022 AS county_fips_2020, * EXCEPT ("Year", "State_Abbr", county_fips_2022)
FROM budgets
