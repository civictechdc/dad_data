-- One row per state and year: survey totals, how many jurisdictions reported, and published rates.
-- A total is empty when offices with more than a tenth of the state's voters gave no answer.
-- `state_rates` says which rates enough offices back. Their values come from the totals here.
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
         CAST(count(regist_tot) AS DOUBLE) / count(*) AS regist_coverage,
         CAST(count(turnout_tot) AS DOUBLE) / count(*) AS turnout_coverage,
         -- Empty when no jurisdiction answered the question.
         CASE WHEN count(drenovvpat_use) > 0 THEN count(*) FILTER (WHERE drenovvpat_use > 0) END AS paperless_dre,
         CASE WHEN count(epb_use) > 0 THEN count(*) FILTER (WHERE epb_use > 0) END AS electronic_poll_books,
         bool_or(filed_no_ballots) AND count(turnout_tot) = 0 AND bool_or(regexp_like('turnout_tot', wrong_state) OR regexp_like('turnout_tot', wrong_row_size)) IS NOT TRUE AS is_turnout_all_zero,
         bool_or(filed_no_voters) AND count(regist_tot) = 0 AND bool_or(regexp_like('regist_tot', wrong_state) OR regexp_like('regist_tot', wrong_row_size)) IS NOT TRUE AS is_regist_all_zero
  FROM state_rows
  GROUP BY "Year", "State_Abbr"
), official_states AS (
  -- Apply official statewide overrides (e.g., IN 2018 2,308,258; UT 2016 1,152,369) from corrections.
  SELECT "Year", "State_Abbr",
         max(correct_value) FILTER (WHERE columns = 'turnout_tot') AS turnout_tot
  FROM corrections
  WHERE action = 'set' AND level = 'state_total'
  GROUP BY "Year", "State_Abbr"
), rates AS (
  SELECT count(*) AS published FROM state_rates
)
SELECT t.* EXCEPT (turnout_tot, is_turnout_all_zero, rate_ballots, rate_voters),
       coalesce(o.turnout_tot, t.turnout_tot) AS turnout_tot,
       t.is_turnout_all_zero AND o.turnout_tot IS NULL AS is_turnout_all_zero,
       r."Year" IS NOT NULL AS has_state_rates, r.cvap_est,
       unless(r.registration_rate IS NULL, share(t.regist_tot, r.cvap_est)) AS registration_rate,
       unless(n.published > 0 AND r.turnout_rate IS NULL OR coalesce(o.turnout_tot, t.turnout_tot) IS NULL OR t.regist_tot IS NULL,
              CASE WHEN o.turnout_tot IS NOT NULL THEN share(o.turnout_tot, t.regist_tot) ELSE share(t.rate_ballots, t.rate_voters) END) AS turnout_rate,
       r.turnout_rate_coverage_share,
       unless(r.turnout_rate_cvap IS NULL, share(coalesce(o.turnout_tot, t.turnout_tot), r.cvap_est)) AS turnout_rate_cvap,
       r.turnout_rate_cvap_coverage_share,
       unless(r.active_registration_rate IS NULL, share(t.regist_actv, r.cvap_est)) AS active_registration_rate
FROM totals t
CROSS JOIN rates n
LEFT JOIN official_states o ON o."Year" = t."Year" AND o."State_Abbr" = t."State_Abbr"
LEFT JOIN state_rates r ON r."Year" = t."Year" AND r."State_Abbr" = t."State_Abbr"
