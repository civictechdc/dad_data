-- Start with archived results. Ballot summaries have neither dates nor contest identifiers.
WITH grouped AS (
  SELECT "Year", "State_Abbr", geo_code, election_date, election_type,
         CASE source_trust
           WHEN 'official_or_primary' THEN 'official'
           WHEN 'civic_or_academic_reference' THEN 'civic_reference'
           WHEN 'unverified_third_party_mirror' THEN 'third_party_mirror'
         END AS trust_lane,
         contest_category, source_trust, county_fips_2022, geo_grain,
         min(canonical_geo_label) AS canonical_geo_label,
         CAST(sum(total_votes) AS BIGINT) AS enr_total_votes,
         count(*) AS enr_vote_method_count,
         -- Across-method values repeat. A legacy file only identifies the
         -- contest scope when the whole group consists of one method.
         CASE WHEN count(n_contests_all_methods) = 0 AND count(*) = 1 THEN min(n_contests)
              WHEN count(n_contests_all_methods) = count(*)
               AND min(n_contests_all_methods) = max(n_contests_all_methods)
               AND min(n_contests_all_methods) BETWEEN max(n_contests) AND sum(n_contests)
              THEN min(n_contests_all_methods) END AS distinct_contests,
         CASE WHEN count(n_contests_all_methods) = 0 AND count(*) = 1 AND min(n_contests) = 1
              THEN sum(total_votes)
              WHEN count(top_contest_votes) = count(*) AND min(top_contest_votes) = max(top_contest_votes)
              THEN min(top_contest_votes) END AS top_votes
  FROM enr_ballot_mode_county_summary
  GROUP BY "Year", "State_Abbr", geo_code, election_date, election_type,
           contest_category, source_trust, county_fips_2022, geo_grain
), enr AS (
  SELECT "Year", "State_Abbr", geo_code, election_date, election_type, trust_lane,
         contest_category, source_trust, county_fips_2022, geo_grain, canonical_geo_label,
         enr_total_votes, enr_vote_method_count, CAST(distinct_contests AS BIGINT) AS enr_n_contests,
         CASE WHEN contest_category = 'candidate' AND distinct_contests >= 1
                   AND top_votes BETWEEN 0 AND enr_total_votes
                   AND (distinct_contests > 1 OR top_votes = enr_total_votes)
              THEN CAST(top_votes AS BIGINT) END AS enr_top_contest_votes
  FROM grouped
), dates AS (
  SELECT "Year", "State_Abbr", geo_code, election_type, trust_lane,
         count(DISTINCT election_date) AS enr_election_date_count
  FROM enr
  GROUP BY 1, 2, 3, 4, 5
), categories AS (
  -- The ballot total spans categories and counts only first choices in ranked races.
  SELECT "Year", "State_Abbr", geo_code, election_date, election_type, trust_lane,
         count(DISTINCT contest_category) AS enr_contest_category_count
  FROM enr
  GROUP BY 1, 2, 3, 4, 5, 6
), methods AS (
  -- Each method repeats the same public total. Never reconstruct it from the visible parts.
  SELECT "Year", "State_Abbr", geo_code, election_type, trust_lane,
         CASE WHEN count(county_total_ballots) = count(*)
                   AND min(county_total_ballots) = max(county_total_ballots)
              THEN CAST(min(county_total_ballots) AS BIGINT) END AS reported_total
  FROM cvr_county_ballot_method_summary
  GROUP BY 1, 2, 3, 4, 5
), counts AS (
  SELECT e.*, d.enr_election_date_count, g.enr_contest_category_count,
         (e.enr_n_contests = 1) IS TRUE AS enr_is_single_contest,
         c.trust_lane AS cvr_trust_lane,
         c.trust_lane IS NOT NULL AND c.top_contest_ballots_evaluated IS NULL AS cvr_is_privacy_masked,
         c.top_contest_ballots_evaluated AS cvr_top_contest_ballots_evaluated,
         CASE WHEN c.top_contest_ballots_evaluated IS NOT NULL
              THEN CAST(c.n_contests AS BIGINT) END AS cvr_n_contests,
         CASE WHEN c.top_contest_ballots_evaluated IS NOT NULL
              THEN c.all_contests_ballot_evaluations END AS cvr_all_contests_ballot_evaluations,
         CASE WHEN c.top_contest_ballots_evaluated IS NOT NULL
              THEN m.reported_total END AS cvr_county_total_ballots,
         CASE WHEN e.election_type = 'general'
                   AND (c.trust_lane IS NULL OR c.top_contest_ballots_evaluated IS NOT NULL)
                   AND se.turnout_error IS NOT TRUE AND ce.turnout_error IS NOT TRUE
              THEN CASE e.geo_grain WHEN 'county' THEN k.eavs_turnout_tot
                                    WHEN 'state' THEN s.turnout_tot END
         END AS benchmark_eavs_turnout_tot,
         CASE WHEN e."State_Abbr" = 'NC' THEN 'nc_gs_163_132_5g_small_precinct_masking'
              ELSE 'none_known' END AS statutory_noise_regime
  FROM enr e
  LEFT JOIN dates d ON d."Year" = e."Year" AND d."State_Abbr" = e."State_Abbr"
    AND d.geo_code = e.geo_code AND d.election_type = e.election_type AND d.trust_lane = e.trust_lane
  LEFT JOIN categories g ON g."Year" = e."Year" AND g."State_Abbr" = e."State_Abbr"
    AND g.geo_code = e.geo_code AND g.election_date = e.election_date
    AND g.election_type = e.election_type AND g.trust_lane = e.trust_lane
  LEFT JOIN cvr_county_forensics_summary c
    ON c."Year" = e."Year" AND c."State_Abbr" = e."State_Abbr" AND c.geo_code = e.geo_code
   AND c.election_type = e.election_type AND c.trust_lane = e.trust_lane
   AND c.source_trust = e.source_trust AND c.geo_grain = e.geo_grain
  LEFT JOIN methods m ON m."Year" = c."Year" AND m."State_Abbr" = c."State_Abbr"
    AND m.geo_code = c.geo_code AND m.election_type = c.election_type AND m.trust_lane = c.trust_lane
  LEFT JOIN county_totals k ON e.geo_grain = 'county' AND k."Year" = e."Year"
    AND k."State_Abbr" = e."State_Abbr" AND k.county_fips_2022 = e.county_fips_2022
  LEFT JOIN state_totals s ON e.geo_grain = 'state' AND s."Year" = e."Year"
    AND s."State_Abbr" = e."State_Abbr"
  LEFT JOIN county_errors ce ON e.geo_grain = 'county' AND ce."Year" = e."Year"
    AND ce."State_Abbr" = e."State_Abbr" AND ce.county_fips_2022 = e.county_fips_2022
  LEFT JOIN state_errors se ON se."Year" = e."Year" AND se."State_Abbr" = e."State_Abbr"
), ratios AS (
  SELECT *,
         CASE WHEN enr_top_contest_votes IS NOT NULL
                   AND enr_election_date_count = 1 AND election_date <> 'unknown'
                   AND election_type = 'general' AND NOT cvr_is_privacy_masked
              THEN share(enr_top_contest_votes, cvr_top_contest_ballots_evaluated) END AS enr_vs_cvr_top_ratio,
         CASE WHEN enr_top_contest_votes IS NOT NULL
                   AND enr_election_date_count = 1 AND election_date <> 'unknown'
                   AND election_type = 'general' AND NOT cvr_is_privacy_masked
              THEN share(enr_top_contest_votes, benchmark_eavs_turnout_tot) END AS enr_vs_eavs_turnout_ratio,
         CASE WHEN enr_n_contests = cvr_n_contests AND enr_election_date_count = 1
                   AND enr_contest_category_count = 1 AND contest_category <> 'ranked_choice'
                   AND election_date <> 'unknown' AND NOT cvr_is_privacy_masked
              THEN share(enr_total_votes, cvr_all_contests_ballot_evaluations) END AS enr_vs_cvr_all_contests_ratio
  FROM counts
)
SELECT *,
       CASE WHEN cvr_is_privacy_masked THEN 'masked_for_privacy'
            WHEN enr_election_date_count > 1 THEN 'enr_multi_date_ambiguous'
            WHEN election_date = 'unknown' THEN 'enr_date_unknown'
            WHEN enr_n_contests IS NULL THEN 'enr_contest_scope_unknown'
            -- Equal counts do not identify the same races. Keep the multi-contest caution
            -- even if the all-contest ratio is available, except for the NC privacy warning.
            WHEN enr_n_contests > 1 THEN
              CASE WHEN "State_Abbr" = 'NC' AND (enr_vs_cvr_top_ratio NOT BETWEEN 0.95 AND 1.05
                   OR enr_vs_eavs_turnout_ratio NOT BETWEEN 0.95 AND 1.05
                   OR enr_vs_cvr_all_contests_ratio NOT BETWEEN 0.95 AND 1.05)
                   THEN 'statutory_privacy_noise_present' ELSE 'enr_multi_contest_unguarded' END
            WHEN enr_vs_cvr_top_ratio > 1.05
              OR enr_vs_eavs_turnout_ratio > 1.05
              OR enr_vs_cvr_all_contests_ratio > 1.05
            THEN CASE WHEN "State_Abbr" = 'NC' THEN 'statutory_privacy_noise_present'
                      ELSE 'overcount_gt_5pct' END
            WHEN enr_vs_cvr_top_ratio < 0.95
              OR enr_vs_eavs_turnout_ratio < 0.95
              OR enr_vs_cvr_all_contests_ratio < 0.95
            THEN CASE WHEN "State_Abbr" = 'NC' THEN 'statutory_privacy_noise_present'
                      ELSE 'rolloff_or_shortfall_gt_5pct' END
            WHEN coalesce(enr_vs_cvr_top_ratio, enr_vs_eavs_turnout_ratio, enr_vs_cvr_all_contests_ratio)
                 IS NOT NULL THEN 'matched_within_5pct'
            ELSE 'no_comparable_counts'
       END AS stage_reconciliation_status
FROM ratios
