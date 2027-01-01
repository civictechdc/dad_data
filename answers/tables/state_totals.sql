-- One row per state and year: survey totals, how many jurisdictions reported, and published rates.
-- Analytical totals exclude non-swap marked offices (`wrong_state_answer`, exempting only intra-state
-- `cause = 'rows'` swaps) and are withheld (NULL) when clean offices hold under 90% of the state's voters
-- (`few_answered`) or when blanked inconsistent offices exceed 1% of the filed sum or 1% of voters
-- (`material_blank`).
-- `state_rates` says which rates enough offices back. Their values come from the totals here.
-- A state's own count of its ballots, where `corrections` has one, goes before the sum of its offices.
WITH totals AS (
  SELECT "Year", "State_Abbr",
         count(*) AS jurisdictions,
         count(DISTINCT county_fips_2022) AS counties,
         unless(
           few_answered(sum(voters) FILTER (WHERE regexp_like('turnout_tot', wrong_state_answer) IS NOT TRUE AND turnout_tot IS NOT NULL), sum(voters))
           OR material_blank(
                sum(turnout_tot) FILTER (WHERE regexp_like('turnout_tot', wrong_state_answer) AND turnout_tot IS NOT NULL),
                sum(turnout_tot),
                sum(voters) FILTER (WHERE regexp_like('turnout_tot', wrong_state_answer) AND turnout_tot IS NOT NULL),
                sum(voters)),
           sum(turnout_tot) FILTER (WHERE regexp_like('turnout_tot', wrong_state_answer) IS NOT TRUE)
         ) AS turnout_tot,
         unless(
           few_answered(sum(voters) FILTER (WHERE regexp_like('regist_tot', wrong_state_answer) IS NOT TRUE AND regist_tot IS NOT NULL), sum(voters))
           OR material_blank(
                sum(regist_tot) FILTER (WHERE regexp_like('regist_tot', wrong_state_answer) AND regist_tot IS NOT NULL),
                sum(regist_tot),
                sum(voters) FILTER (WHERE regexp_like('regist_tot', wrong_state_answer) AND regist_tot IS NOT NULL),
                sum(voters)),
           sum(regist_tot) FILTER (WHERE regexp_like('regist_tot', wrong_state_answer) IS NOT TRUE)
         ) AS regist_tot,
         unless(
           few_answered(sum(voters) FILTER (WHERE regexp_like('regist_actv', wrong_state_answer) IS NOT TRUE AND regist_actv IS NOT NULL), sum(voters))
           OR material_blank(
                sum(regist_actv) FILTER (WHERE regexp_like('regist_actv', wrong_state_answer) AND regist_actv IS NOT NULL),
                sum(regist_actv),
                sum(voters) FILTER (WHERE regexp_like('regist_actv', wrong_state_answer) AND regist_actv IS NOT NULL),
                sum(voters)),
           sum(regist_actv) FILTER (WHERE regexp_like('regist_actv', wrong_state_answer) IS NOT TRUE)
         ) AS regist_actv,
         count(regist_tot) = count(*) AND count(turnout_tot) = count(*) AS all_paired,
         -- Empty when no jurisdiction answered the question.
         CASE WHEN count(drenovvpat_use) FILTER (WHERE regexp_like('drenovvpat_use', wrong_state_answer) IS NOT TRUE) > 0
              THEN count(*) FILTER (WHERE regexp_like('drenovvpat_use', wrong_state_answer) IS NOT TRUE AND drenovvpat_use > 0) END AS paperless_dre,
         CASE WHEN count(epb_use) FILTER (WHERE regexp_like('epb_use', wrong_state_answer) IS NOT TRUE) > 0
              THEN count(*) FILTER (WHERE regexp_like('epb_use', wrong_state_answer) IS NOT TRUE AND epb_use > 0) END AS electronic_poll_books,
         bool_or(filed_no_ballots) AND count(turnout_tot) = 0 AND bool_or(regexp_like('turnout_tot', wrong_state) OR regexp_like('turnout_tot', wrong_state_answer)) IS NOT TRUE AS is_turnout_all_zero,
         bool_or(filed_no_voters) AND count(regist_tot) = 0 AND bool_or(regexp_like('regist_tot', wrong_state) OR regexp_like('regist_tot', wrong_state_answer)) IS NOT TRUE AS is_regist_all_zero,
         -- One of the state's numbers of ballots from military and overseas voters can't be right.
         bool_or(regexp_like('trans_tot', wrong_state) OR regexp_like('retrn_tot', wrong_state)
                 OR regexp_like('count_tot', wrong_state) OR regexp_like('rej_tot', wrong_state)) IS TRUE AS is_overseas_wrong
  FROM state_rows
  GROUP BY "Year", "State_Abbr"
), paired AS (
  -- Ballots and voters of the offices that gave both, without numbers that are marked as wrong.
  -- Requires 80% of voters (matching site/ and state_survey_ratios); `registered` is empty if an office's voters are missing or marked.
  SELECT "Year", "State_Abbr",
         unless((coalesce(sum(voters) FILTER (WHERE turnout_tot IS NOT NULL AND regist_tot IS NOT NULL), 0.0) < 0.8 * sum(voters)) IS TRUE,
                share(sum(turnout_tot) FILTER (WHERE regist_tot IS NOT NULL),
                      sum(regist_tot) FILTER (WHERE turnout_tot IS NOT NULL))) AS rate,
         CASE WHEN count(regist_tot) = count(*) THEN sum(regist_tot) END AS registered
  FROM state_unmarked_rows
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
  -- The official count covers every office. Use it in the rate only if every office gave both numbers.
  SELECT t.* EXCEPT (all_paired) REPLACE (coalesce(o.turnout_tot, t.turnout_tot) AS turnout_tot,
                      t.is_turnout_all_zero AND o.turnout_tot IS NULL AS is_turnout_all_zero),
         coalesce(CASE WHEN t.all_paired THEN share(o.turnout_tot, p.registered) END, p.rate) AS rate,
         a.regist_coverage, a.turnout_coverage
  FROM totals t
  JOIN answered a ON a."Year" = t."Year" AND a."State_Abbr" = t."State_Abbr"
  JOIN paired p ON p."Year" = t."Year" AND p."State_Abbr" = t."State_Abbr"
  LEFT JOIN official o ON o."Year" = t."Year" AND o."State_Abbr" = t."State_Abbr"
)
SELECT t.* EXCEPT (rate), r."Year" IS NOT NULL AS has_state_rates, r.cvap_est,
       unless(r.registration_rate IS NULL, share(t.regist_tot, r.cvap_est)) AS registration_rate,
       unless(n.published > 0 AND r.turnout_rate IS NULL OR t.turnout_tot IS NULL OR t.regist_tot IS NULL, t.rate) AS turnout_rate,
       r.turnout_rate_coverage_share,
       unless(r.turnout_rate_cvap IS NULL, share(t.turnout_tot, r.cvap_est)) AS turnout_rate_cvap,
       r.turnout_rate_cvap_coverage_share,
       unless(r.active_registration_rate IS NULL, share(t.regist_actv, r.cvap_est)) AS active_registration_rate
FROM counted t
CROSS JOIN rates n
LEFT JOIN state_rates r ON r."Year" = t."Year" AND r."State_Abbr" = t."State_Abbr"
