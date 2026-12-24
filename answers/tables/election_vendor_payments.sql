-- What counties paid election companies, and the most their contracts allow. Chicago's own board
-- is kept apart from the rest of Cook County.
WITH sorted AS (
  SELECT *, payer = 'Chicago' AS is_chicago, amount_kind = 'contract limit' AS is_limit
  FROM election_company_payments
)
SELECT "Year", county_fips_2022,
       sum(amount) FILTER (WHERE NOT is_limit AND NOT is_chicago) AS vendor_contract_usd,
       sum(amount) FILTER (WHERE is_limit) AS vendor_ceiling_award_usd,
       count(DISTINCT company) AS vendor_canonical_count,
       sum(amount) FILTER (WHERE is_chicago) AS chicago_boec_vendor_cash_usd,
       -- Dominion became Liberty Vote in October 2025.
       bool_or("Year" >= 2025 AND regexp_like(vendor_name, 'liberty\s*vote', 'i')) IS TRUE AS liberty_vote_rebrand_flag
FROM sorted
GROUP BY "Year", county_fips_2022
