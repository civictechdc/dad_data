-- One row per state and year: survey totals, how many jurisdictions reported, and published rates.
-- A total is empty when offices with more than a tenth of the state's voters gave no answer.
-- `state_rates` says which rates enough offices back. Their values come from the totals here.
-- A state's own count of its ballots, where `corrections` has one, goes before the sum of its offices.
WITH totals AS (
  SELECT "Year", "State_Abbr",
         count(*) AS jurisdictions,
         count(DISTINCT county_fips_2022) AS counties,
         unless(few_answered(sum(voters) FILTER (WHERE turnout_tot IS NOT NULL), sum(voters)), sum(turnout_tot)) AS turnout_tot,
         unless(few_answered(sum(voters) FILTER (WHERE regist_tot IS NOT NULL), sum(voters)), sum(regist_tot)) AS regist_tot,
         unless(few_answered(sum(voters) FILTER (WHERE regist_actv IS NOT NULL), sum(voters)), sum(regist_actv)) AS regist_actv,
         -- Ballots and voters of the offices that gave both.
         sum(turnout_tot) FILTER (WHERE regist_tot IS NOT NULL) AS rate_ballots,
         sum(regist_tot) FILTER (WHERE turnout_tot IS NOT NULL) AS rate_voters,
         -- Empty when no jurisdiction answered the question.
         CASE WHEN count(drenovvpat_use) > 0 THEN count(*) FILTER (WHERE drenovvpat_use > 0) END AS paperless_dre,
         CASE WHEN count(epb_use) > 0 THEN count(*) FILTER (WHERE epb_use > 0) END AS electronic_poll_books,
         bool_or(filed_no_ballots) AND count(turnout_tot) = 0 AND bool_or(regexp_like('turnout_tot', wrong_state) OR regexp_like('turnout_tot', wrong_row_size)) IS NOT TRUE AS is_turnout_all_zero,
         bool_or(filed_no_voters) AND count(regist_tot) = 0 AND bool_or(regexp_like('regist_tot', wrong_state) OR regexp_like('regist_tot', wrong_row_size)) IS NOT TRUE AS is_regist_all_zero,
         -- One of the state's numbers of ballots from military and overseas voters can't be right.
         bool_or(regexp_like('trans_tot', wrong_state) OR regexp_like('retrn_tot', wrong_state)
                 OR regexp_like('count_tot', wrong_state) OR regexp_like('rej_tot', wrong_state)) IS TRUE AS is_overseas_wrong
  FROM state_rows
  GROUP BY "Year", "State_Abbr"
), answered AS (
  -- The share of offices that gave the number, also where their sum can't be right.
  SELECT "Year", "State_Abbr",
         CAST(count(regist_tot) AS DOUBLE) / count(*) AS regist_coverage,
         CAST(count(turnout_tot) AS DOUBLE) / count(*) AS turnout_coverage
  FROM jurisdictions
  GROUP BY "Year", "State_Abbr"
), rates AS (
  SELECT count(*) AS published FROM state_rates
), official AS (
  -- The state's own count of all ballots, to use in place of the sum of its offices.
  SELECT "Year", "State_Abbr", max(correct_value) AS turnout_tot
  FROM corrections WHERE action = 'set' AND level = 'state_total' AND columns = 'turnout_tot'
  GROUP BY "Year", "State_Abbr"
), counted AS (
  SELECT t.* REPLACE (coalesce(o.turnout_tot, t.turnout_tot) AS turnout_tot,
                      t.is_turnout_all_zero AND o.turnout_tot IS NULL AS is_turnout_all_zero,
                      -- Only when all offices gave their voters do the state's ballots belong to them.
                      CASE WHEN a.regist_coverage = 1 AND a.turnout_coverage = 1 THEN coalesce(o.turnout_tot, t.rate_ballots) ELSE t.rate_ballots END AS rate_ballots,
                      CASE WHEN a.regist_coverage = 1 AND a.turnout_coverage = 1 AND o.turnout_tot IS NOT NULL THEN t.regist_tot ELSE t.rate_voters END AS rate_voters),
         a.regist_coverage, a.turnout_coverage
  FROM totals t
  JOIN answered a ON a."Year" = t."Year" AND a."State_Abbr" = t."State_Abbr"
  LEFT JOIN official o ON o."Year" = t."Year" AND o."State_Abbr" = t."State_Abbr"
)
SELECT t.* EXCEPT (rate_ballots, rate_voters), r."Year" IS NOT NULL AS has_state_rates, r.cvap_est,
       unless(r.registration_rate IS NULL, share(t.regist_tot, r.cvap_est)) AS registration_rate,
       unless(n.published > 0 AND r.turnout_rate IS NULL OR t.turnout_tot IS NULL OR t.regist_tot IS NULL, share(t.rate_ballots, t.rate_voters)) AS turnout_rate,
       r.turnout_rate_coverage_share,
       unless(r.turnout_rate_cvap IS NULL, share(t.turnout_tot, r.cvap_est)) AS turnout_rate_cvap,
       r.turnout_rate_cvap_coverage_share,
       unless(r.active_registration_rate IS NULL, share(t.regist_actv, r.cvap_est)) AS active_registration_rate
FROM counted t
CROSS JOIN rates n
LEFT JOIN state_rates r ON r."Year" = t."Year" AND r."State_Abbr" = t."State_Abbr"
