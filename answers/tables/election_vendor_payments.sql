-- What counties paid election companies, and the most their contracts allow, per federal election
-- cycle. Odd years roll into the next federal election (`Year + Year % 2`), matching local_grants
-- and clerks_and_contests. Payments and contract limits stay separate, and Chicago's own board is
-- kept apart from the rest of Cook County.
WITH sorted AS (
  SELECT *,
         "Year" + "Year" % 2 AS cycle_year,
         payer = 'Chicago' AS is_chicago,
         amount_kind = 'contract limit' AS is_limit
  FROM election_company_payments
  WHERE county_fips_2022 IS NOT NULL
)
SELECT cycle_year AS "Year", county_fips_2022,
       sum(amount) FILTER (WHERE NOT is_limit AND NOT is_chicago) AS vendor_contract_usd,
       sum(amount) FILTER (WHERE is_limit) AS vendor_ceiling_award_usd,
       count(DISTINCT company) AS vendor_canonical_count,
       sum(amount) FILTER (WHERE is_chicago AND NOT is_limit) AS chicago_boec_vendor_cash_usd,
       -- Dominion became Liberty Vote in October 2025; gate strictly on calendar payment year.
       bool_or("Year" >= 2025 AND regexp_like(vendor_name, 'liberty\s*vote', 'i')) IS TRUE AS liberty_vote_rebrand_flag
FROM sorted
GROUP BY cycle_year, county_fips_2022
