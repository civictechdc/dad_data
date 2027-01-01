-- Survey rates by congressional district. Counties that cross a district line are shared out by
-- population, and the lowest and highest rates possible are given beside the estimate. Each rate
-- uses the finest places that cover the district: towns, then counties, then the whole state. A
-- district gets no estimate when the places that answered hold under half its people. Rejected
-- provisional ballots are a share of the ones that an office decided on, as in EAC Appendix D. Mail counts
-- that contradict each other are left out, by office where there are several in a place.
WITH places AS (
  SELECT c."Year", 'county' AS unit_kind, c.county_fips_2022 AS unit,
         unless(s.turnout_error IS TRUE OR e.turnout_error IS TRUE, c.eavs_turnout_tot) AS turnout_tot,
         c.eavs_regist_tot AS regist_tot,
         unless(s.mail_swap IS TRUE OR e.mail_swap IS TRUE OR s.zero_mail_rejections IS TRUE OR c.mail_unsure, m.whole) AS mail_ret,
         unless(s.mail_swap IS TRUE OR e.mail_swap IS TRUE OR s.zero_mail_rejections IS TRUE OR c.mail_unsure, m.part) AS mail_rej_tot,
         c.prov_outcomes, c.prov_outcomes_rejected AS prov_rej,
         unless(s.zero_removals IS TRUE OR e.registration_error IS TRUE OR c.excluded_share >= 0.10, c.eavs_remov_tot) AS remov_tot
  FROM (SELECT *, mail_rejections_unsure("Year", "State_Abbr", eavs_mail_trans_tot, eavs_mail_ret, eavs_mail_count, eavs_mail_rej_tot, eavs_turnout_mail) AS mail_unsure FROM county_totals) c
  LEFT JOIN county_rates m ON m."Year" = c."Year" AND m."State_Abbr" = c."State_Abbr" AND m.county_fips_2022 = c.county_fips_2022 AND m.rate = 'rejected'
  LEFT JOIN state_errors s ON s."Year" = c."Year" AND s."State_Abbr" = c."State_Abbr"
  LEFT JOIN county_errors e ON e."Year" = c."Year" AND e."State_Abbr" = c."State_Abbr" AND e.county_fips_2022 = c.county_fips_2022
  UNION ALL
  SELECT j."Year", 'town', j.canonical_geo_id,
         CASE WHEN bool_or(e.turnout_error IS TRUE OR s.turnout_error IS TRUE OR c.turnout_error IS TRUE) IS NOT TRUE THEN sum(j.turnout_tot) END,
         sum(j.regist_tot),
         CASE WHEN bool_or(e.mail_swap IS TRUE OR s.mail_swap IS TRUE OR c.mail_swap IS TRUE OR s.zero_mail_rejections IS TRUE OR j.mail_unsure) IS NOT TRUE THEN sum(j.mail_ret) END,
         CASE WHEN bool_or(e.mail_swap IS TRUE OR s.mail_swap IS TRUE OR c.mail_swap IS TRUE OR s.zero_mail_rejections IS TRUE OR j.mail_unsure) IS NOT TRUE THEN sum(j.mail_rej_tot) END,
         sum(j.prov_outcomes), sum(j.prov_rej) FILTER (WHERE j.prov_outcomes IS NOT NULL),
         CASE WHEN bool_or(e.registration_error IS TRUE OR s.zero_removals IS TRUE OR c.registration_error IS TRUE) IS NOT TRUE THEN sum(j.remov_tot) END
  FROM (SELECT *, provisional_outcomes(prov_tot, prov_countfull, prov_countpart, prov_rej, prov_oth) AS prov_outcomes,
               mail_rejections_unsure("Year", "State_Abbr", mail_trans_tot, mail_ret, mail_count, mail_rej_tot, turnout_mail) AS mail_unsure
        FROM (SELECT * REPLACE ({each number in timeseries: unless($c < 0 OR regexp_like('$c', wrong_row), $c) AS $c})
              FROM (SELECT * REPLACE (unless(registration_conflict, regist_tot) AS regist_tot,
                                      unless(registration_conflict, regist_actv) AS regist_actv)
                    FROM jurisdictions) rc) r) j
  LEFT JOIN office_errors e ON e."Year" = j."Year" AND e."State_Abbr" = j."State_Abbr" AND e.canonical_geo_id = coalesce(j.canonical_geo_id, j."FIPSCode")
  LEFT JOIN state_errors s ON s."Year" = j."Year" AND s."State_Abbr" = j."State_Abbr"
  LEFT JOIN county_errors c ON c."Year" = j."Year" AND c."State_Abbr" = j."State_Abbr" AND c.county_fips_2022 = j.county_fips_2022
  WHERE j."State_Abbr" IN ('CT', 'MA', 'ME', 'NH', 'RI', 'WI') AND code(j.geo_resolution) IN ('municipality_single_county', 'multi_county', 'municipal_board')
  GROUP BY j."Year", j.canonical_geo_id
), state_agg AS (
  SELECT r."Year", r."State_Abbr",
         bool_or(s.turnout_error IS TRUE) AS turnout_bad,
         bool_or(s.mail_swap IS TRUE OR s.zero_mail_rejections IS TRUE) AS mail_bad,
         bool_or(s.zero_removals IS TRUE) AS remov_bad,
         sum(r.voters) AS voters,
         sum(r.voters) FILTER (WHERE r.turnout_tot IS NOT NULL AND r.regist_tot IS NOT NULL) AS turnout_v,
         sum(r.turnout_tot) FILTER (WHERE r.regist_tot IS NOT NULL) AS turnout_part,
         sum(r.regist_tot) FILTER (WHERE r.turnout_tot IS NOT NULL) AS turnout_whole,
         sum(r.voters) FILTER (WHERE r.mail_rej_tot IS NOT NULL AND r.mail_ret IS NOT NULL AND NOT r.mail_unsure) AS mail_v,
         sum(r.mail_rej_tot) FILTER (WHERE r.mail_ret IS NOT NULL AND NOT r.mail_unsure) AS mail_part,
         sum(r.mail_ret) FILTER (WHERE r.mail_rej_tot IS NOT NULL AND NOT r.mail_unsure) AS mail_whole,
         sum(r.voters) FILTER (WHERE r.prov_outcomes IS NOT NULL) AS prov_v,
         sum(r.prov_rej) FILTER (WHERE r.prov_outcomes IS NOT NULL) AS prov_part,
         sum(r.prov_outcomes) AS prov_whole,
         sum(r.voters) FILTER (WHERE r.remov_tot IS NOT NULL AND r.regist_tot IS NOT NULL) AS remov_v,
         sum(r.remov_tot) FILTER (WHERE r.regist_tot IS NOT NULL) AS remov_part,
         sum(r.regist_tot) FILTER (WHERE r.remov_tot IS NOT NULL) AS remov_whole
  FROM (SELECT *, provisional_outcomes(prov_tot, prov_countfull, prov_countpart, prov_rej, prov_oth) AS prov_outcomes,
               mail_rejections_unsure("Year", "State_Abbr", mail_trans_tot, mail_ret, mail_count, mail_rej_tot, turnout_mail) AS mail_unsure
        FROM state_unmarked_rows) r
  LEFT JOIN state_errors s ON s."Year" = r."Year" AND s."State_Abbr" = r."State_Abbr"
  GROUP BY r."Year", r."State_Abbr"
), state_counts AS (
  SELECT "Year", 'state' AS unit_kind, "State_Abbr" AS unit, m.metric_name,
         CASE m.metric_name
           WHEN 'mail_rejection_rate' THEN unless(mail_bad OR few_answered(mail_v, voters), mail_part)
           WHEN 'provisional_rejection_rate' THEN unless(few_answered(prov_v, voters), prov_part)
           WHEN 'purge_rate' THEN unless(remov_bad OR few_answered(remov_v, voters), remov_part)
           ELSE unless(turnout_bad OR few_answered(turnout_v, voters), turnout_part)
         END AS part,
         CASE m.metric_name
           WHEN 'mail_rejection_rate' THEN unless(mail_bad OR few_answered(mail_v, voters), mail_whole)
           WHEN 'provisional_rejection_rate' THEN unless(few_answered(prov_v, voters), prov_whole)
           WHEN 'purge_rate' THEN unless(remov_bad OR few_answered(remov_v, voters), remov_whole)
           ELSE unless(turnout_bad OR few_answered(turnout_v, voters), turnout_whole)
         END AS whole
  FROM state_agg
  CROSS JOIN (VALUES ('mail_rejection_rate'), ('provisional_rejection_rate'), ('purge_rate'), ('turnout_rate_registered')) m (metric_name)
), counts AS (
  SELECT p."Year", p.unit_kind, p.unit, m.metric_name,
         CASE m.metric_name WHEN 'mail_rejection_rate' THEN mail_rej_tot WHEN 'provisional_rejection_rate' THEN prov_rej
              WHEN 'purge_rate' THEN remov_tot ELSE turnout_tot END AS part,
         CASE m.metric_name WHEN 'mail_rejection_rate' THEN mail_ret WHEN 'provisional_rejection_rate' THEN prov_outcomes ELSE regist_tot END AS whole
  FROM places p
  CROSS JOIN (VALUES ('mail_rejection_rate'), ('provisional_rejection_rate'), ('purge_rate'), ('turnout_rate_registered')) m (metric_name)
  UNION ALL
  SELECT "Year", unit_kind, unit, metric_name, part, whole FROM state_counts
), years AS (
  SELECT DISTINCT "Year" FROM jurisdictions
), town_years AS (
  -- Town lines come from the survey year's own precincts, or else from 2024.
  SELECT y."Year", t.congress, t."Year" AS town_year,
         row_number() OVER (PARTITION BY y."Year", t.congress ORDER BY t."Year" = y."Year" DESC, t."Year" = 2024 DESC, t."Year" DESC) AS choice
  FROM years y
  CROSS JOIN (SELECT DISTINCT "Year", congress FROM town_districts) t
), towns AS (
  SELECT y."Year", t.*  EXCEPT ("Year"),
         sum(CASE WHEN p.unit IS NOT NULL THEN t.adults ELSE 0.0 END) OVER (PARTITION BY y."Year", t.congress, t.cd_geoid)
           / sum(t.adults) OVER (PARTITION BY y."Year", t.congress, t.cd_geoid) AS covered
  FROM town_years y
  JOIN town_districts t ON t."Year" = y.town_year AND t.congress = y.congress
  JOIN (SELECT DISTINCT congress, cd_geoid FROM county_districts) d ON d.congress = t.congress AND d.cd_geoid = t.cd_geoid
  LEFT JOIN places p ON p.unit_kind = 'town' AND p."Year" = y."Year" AND p.unit = t.canonical_geo_id
  WHERE y.choice = 1
), town_cds AS (
  SELECT DISTINCT "Year", congress, cd_geoid FROM towns WHERE covered >= 0.95
), county_states AS (
  SELECT DISTINCT "Year", "State_Abbr" FROM county_totals
), territory_delegates AS (
  -- Non-voting U.S. territory delegates absent from Census PL county_districts keep exact SS98 GEOIDs (never SS00).
  SELECT cd_geoid, "State_Abbr"
  FROM (VALUES ('6098', 'AS'), ('6698', 'GU'), ('6998', 'MP'), ('7298', 'PR'), ('7898', 'VI')) td (cd_geoid, "State_Abbr")
), shares AS (
  SELECT 1 AS choice, 'vcu_town' AS grain, 'vcu_block_vap_2020' AS weight_basis, 'town' AS unit_kind, "Year", congress, cd_geoid,
         canonical_geo_id AS unit, share, adults AS weight, is_split OR share < 1 - 1e-9 AS is_split, is_small
  FROM towns WHERE covered >= 0.95
  UNION ALL
  SELECT 2, 'county', 'precinct_block_vap_nlcd_2020', 'county', p."Year", p.congress, p.cd_geoid, p.county, p.share, p.weight, p.is_split, false
  FROM precinct_county_districts p
  LEFT ANTI JOIN town_cds t ON t."Year" = p."Year" AND t.congress = p.congress AND t.cd_geoid = p.cd_geoid
  WHERE p.is_complete
  UNION ALL
  SELECT 3, 'county', c.weight_basis, 'county', y."Year", c.congress, c.cd_geoid, c.county, c.share, c.weight, c.is_split, false
  FROM county_districts c
  CROSS JOIN years y
  LEFT ANTI JOIN town_cds t ON t."Year" = y."Year" AND t.congress = c.congress AND t.cd_geoid = c.cd_geoid
  LEFT ANTI JOIN (SELECT DISTINCT "Year", congress, cd_geoid FROM precinct_county_districts WHERE is_complete) p
    ON p."Year" = y."Year" AND p.congress = c.congress AND p.cd_geoid = c.cd_geoid
  UNION ALL
  SELECT DISTINCT 4, 'statewide_at_large', 'statewide_at_large', 'state', y."Year", c.congress, c.cd_geoid, c."State_Abbr", 1.0, 1.0, false, false
  FROM county_districts c
  CROSS JOIN years y
  LEFT ANTI JOIN town_cds t ON t."Year" = y."Year" AND t.congress = c.congress AND t.cd_geoid = c.cd_geoid
  LEFT ANTI JOIN county_states cs ON cs."Year" = y."Year" AND cs."State_Abbr" = c."State_Abbr"
  WHERE c.is_whole_state
  UNION ALL
  SELECT DISTINCT 4, 'statewide_at_large', 'statewide_at_large', 'state', y."Year", cg.congress, td.cd_geoid, td."State_Abbr", 1.0, 1.0, false, false
  FROM territory_delegates td
  CROSS JOIN (SELECT DISTINCT congress FROM county_districts) cg
  CROSS JOIN years y
  LEFT ANTI JOIN county_districts c ON c.congress = cg.congress AND c.cd_geoid = td.cd_geoid
), districts AS (
  -- Sums add decimals from here on, because a sum of doubles changes its last digits with the order they are added in.
  SELECT choice, grain, weight_basis, "Year", congress, cd_geoid, count(*) AS units, count(*) FILTER (WHERE is_split) AS split_units,
         CAST(sum(CAST(weight AS DECIMAL(28, 12))) AS DOUBLE) AS weight, bool_or(is_small) AS is_small
  FROM shares
  GROUP BY choice, grain, weight_basis, "Year", congress, cd_geoid
), counted AS (
  -- A split county's people could all live on either side of the line, which sets the lowest and
  -- highest counts possible in each part. A unit with a verified zero denominator (d = 0, with
  -- part = 0 or valid-skip NULL) contributes 0 to both numerator and denominator and counts as
  -- observed in s.units / s.weight so small-denominator CDs do not blow up Manski bounds.
  SELECT s.choice, s."Year", s.congress, s.cd_geoid, c.metric_name, s.weight,
         CAST(s.share * c.whole AS DECIMAL(28, 12)) AS whole,
         CAST(CASE WHEN s.is_split THEN 0.0 ELSE s.share * c.whole END AS DECIMAL(28, 12)) AS whole_unsplit,
         CAST(s.share * coalesce(c.part, 0.0) AS DECIMAL(28, 12)) AS estimate,
         CAST(CASE WHEN s.is_split THEN greatest(0.0, coalesce(c.part, 0.0) - (c.whole - s.share * c.whole)) ELSE coalesce(c.part, 0.0) END AS DECIMAL(28, 12)) AS lowest,
         CAST(CASE WHEN s.is_split THEN least(coalesce(c.part, 0.0), s.share * c.whole) ELSE coalesce(c.part, 0.0) END AS DECIMAL(28, 12)) AS highest
  FROM shares s
  JOIN counts c ON c.unit_kind = s.unit_kind AND c."Year" = s."Year" AND c.unit = s.unit
  WHERE (c.part >= 0 AND c.part <= c.whole) OR (c.whole = 0 AND c.part IS NULL)
), sums AS (
  SELECT choice, "Year", congress, cd_geoid, metric_name, count(*) AS units,
         CAST(sum(CAST(weight AS DECIMAL(28, 12))) AS DOUBLE) AS weight, CAST(sum(whole) AS DOUBLE) AS whole,
         CAST(sum(whole_unsplit) AS DOUBLE) AS whole_unsplit, CAST(sum(estimate) AS DOUBLE) AS estimate,
         CAST(sum(lowest) AS DOUBLE) AS lowest, CAST(sum(highest) AS DOUBLE) AS highest
  FROM counted
  GROUP BY choice, "Year", congress, cd_geoid, metric_name
), covered AS (
  -- Places with no answer could have any rate from 0 to 1.
  SELECT s.*, d.* EXCEPT (choice, "Year", congress, cd_geoid, units, weight), d.units AS all_units, s.units < d.units AS has_missing,
         CASE WHEN s.units = d.units THEN 1.0 WHEN d.weight > 0 THEN least(s.weight / d.weight, 1.0)
              ELSE CAST(s.units AS DOUBLE) / d.units END AS covered,
         row_number() OVER (PARTITION BY s."Year", s.congress, s.cd_geoid, s.metric_name ORDER BY s.choice) AS best
  FROM sums s
  JOIN districts d ON d.choice = s.choice AND d."Year" = s."Year" AND d.congress = s.congress AND d.cd_geoid = s.cd_geoid
  WHERE s.whole > 0
), cd_counties AS (
  -- Count distinct overlapping counties (county_fips_2022) per congressional district so vcu_town
  -- rows report true county counts in n_counties_total while keeping town counts in vcu_unit_count.
  SELECT congress, cd_geoid, count(DISTINCT county) AS counties,
         count(DISTINCT county) FILTER (WHERE is_split) AS split_counties
  FROM county_districts
  GROUP BY congress, cd_geoid
), rates AS (
  SELECT *, estimate / whole AS rate,
         greatest(0.0, least(covered * lowest / whole, estimate / whole)) AS low,
         least(1.0, greatest(covered * highest / whole + 1.0 - covered, estimate / whole)) AS high,
         least(greatest(whole_unsplit / whole * covered, 0.0), 1.0) AS exact_share
  FROM covered
  WHERE best = 1
)
SELECT r."Year", r.congress, r.cd_geoid, r.metric_name, CASE WHEN r.choice = 4 THEN r.grain ELSE 'rate_from_counts' END AS aggregation_mode, r.weight_basis,
       CASE WHEN r.choice = 1 THEN coalesce(cc.counties, r.all_units) ELSE r.all_units END AS n_counties_total,
       CASE WHEN r.choice = 1 THEN coalesce(cc.counties, r.all_units) - coalesce(cc.split_counties, r.split_units) ELSE r.all_units - r.split_units END AS n_unsplit_counties,
       CASE WHEN r.choice = 1 THEN coalesce(cc.split_counties, r.split_units) ELSE r.split_units END AS n_split_counties, r.exact_share,
       r.split_units > 0 AS has_split_counties, r.exact_share < 0.5 OR r.has_missing AS requires_manski_bounds, r.covered AS answered_people_share,
       r.low AS cd_metric_lower, CASE WHEN r.whole >= 10 AND r.covered >= 0.5 THEN r.rate END AS cd_metric_weighted_est, r.high AS cd_metric_upper,
       greatest(steady(r.high) - steady(r.low), 0.0) AS manski_bound_width, r.whole AS cd_denom_weighted_est,
       CASE WHEN r.split_units = 0 AND NOT r.has_missing THEN r.rate END AS cd_metric_point_safe, r.grain AS cd_aggregation_grain,
       CASE WHEN r.choice = 1 THEN r.all_units END AS vcu_unit_count, CASE WHEN r.choice = 1 THEN r.is_small END AS das_small_area_risk_flag
FROM rates r
LEFT JOIN cd_counties cc ON cc.congress = r.congress AND cc.cd_geoid = r.cd_geoid
