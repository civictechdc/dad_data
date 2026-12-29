-- Block-VAP weighted ZCTA-to-Congressional-District sharp Manski [LB, UB] structural bounds
-- across CD-118, CD-119, and CD-120 (per arxiv_2601_07668; never naive proportional point estimates).
WITH cd_rollup AS (
  SELECT CAST(m.congress AS BIGINT) AS congress,
         m.cd_geoid,
         s."State_Abbr",
         CAST(count(*) AS BIGINT) AS n_zctas_total,
         CAST(count(*) FILTER (WHERE NOT m.is_split_zcta) AS BIGINT) AS n_unsplit_zctas,
         CAST(count(*) FILTER (WHERE m.is_split_zcta) AS BIGINT) AS n_split_zctas,
         CAST(max(m.cd_total_vap) AS BIGINT) AS cd_total_vap,
         CAST(sum(m.vap_in_pair) AS BIGINT) AS cd_zcta_covered_vap,
         CAST(coalesce(sum(m.vap_in_pair) FILTER (WHERE NOT m.is_split_zcta), 0) AS BIGINT) AS cd_unsplit_zcta_vap,
         CAST(coalesce(sum(m.vap_in_pair) FILTER (WHERE m.is_split_zcta), 0) AS BIGINT) AS cd_split_zcta_vap,
         -- Exact sharp Fréchet-Hoeffding / Manski mass bounds at p = 0.50 (decimal sums for order invariance).
         CAST(sum(
           CASE WHEN NOT m.is_split_zcta THEN CAST(0.5 AS DECIMAL(28, 12)) * CAST(m.vap_in_pair AS DECIMAL(28, 12))
                ELSE greatest(CAST(0.0 AS DECIMAL(28, 12)),
                              CAST(0.5 AS DECIMAL(28, 12)) * CAST(m.zcta_total_vap AS DECIMAL(28, 12))
                              - (CAST(m.zcta_total_vap AS DECIMAL(28, 12)) - CAST(m.vap_in_pair AS DECIMAL(28, 12)))) END
         ) AS DOUBLE) AS p50_lb_mass,
         CAST(sum(
           CASE WHEN NOT m.is_split_zcta THEN CAST(0.5 AS DECIMAL(28, 12)) * CAST(m.vap_in_pair AS DECIMAL(28, 12))
                ELSE least(CAST(0.5 AS DECIMAL(28, 12)) * CAST(m.zcta_total_vap AS DECIMAL(28, 12)),
                           CAST(m.vap_in_pair AS DECIMAL(28, 12))) END
         ) AS DOUBLE) AS p50_ub_covered_mass,
         -- Exact worst-case sharp Manski uncertainty across all bounded [0, 1] ZCTA-level outcomes:
         -- each split ZCTA contributes at most min(vap_in_pair, zcta_total_vap - vap_in_pair).
         CAST(sum(
           CASE WHEN m.is_split_zcta
                THEN least(CAST(m.vap_in_pair AS DECIMAL(28, 12)),
                           CAST(m.zcta_total_vap AS DECIMAL(28, 12)) - CAST(m.vap_in_pair AS DECIMAL(28, 12)))
                ELSE CAST(0.0 AS DECIMAL(28, 12)) END
         ) AS DOUBLE) AS split_sharp_uncertain_vap,
         CAST(count(*) FILTER (WHERE m.hud_contradicted_zip) AS BIGINT) AS hud_contradicted_zcta_count,
         CAST(count(*) FILTER (WHERE m.hud_tract_file_disagrees) AS BIGINT) AS hud_tract_disagree_zcta_count,
         CAST(coalesce(sum(m.vap_in_pair) FILTER (WHERE m.hud_contradicted_zip), 0) AS BIGINT) AS hud_contradicted_vap_in_cd
  FROM census_cd_zcta_manski m
  JOIN dim_state s ON s.state_fips = left(m.cd_geoid, 2)
  WHERE NOT ends_with(upper(m.cd_geoid), 'ZZ') AND m.vap_in_pair > 0
  GROUP BY CAST(m.congress AS BIGINT), m.cd_geoid, s."State_Abbr"
), bounded AS (
  SELECT *,
         greatest(cd_total_vap - cd_zcta_covered_vap, 0) AS cd_unassigned_vap
  FROM cd_rollup
  WHERE cd_total_vap > 0
), rates AS (
  SELECT congress,
         cd_geoid,
         "State_Abbr",
         n_zctas_total,
         n_unsplit_zctas,
         n_split_zctas,
         cd_total_vap,
         cd_zcta_covered_vap,
         cd_unsplit_zcta_vap,
         cd_split_zcta_vap,
         cd_unassigned_vap,
         least(1.0, greatest(0.0, CAST(cd_zcta_covered_vap AS DOUBLE) / cd_total_vap)) AS cd_zcta_vap_coverage_share,
         least(1.0, greatest(0.0, CAST(cd_unsplit_zcta_vap AS DOUBLE) / cd_total_vap)) AS exact_unsplit_vap_share,
         least(1.0, greatest(0.0, CAST(cd_split_zcta_vap AS DOUBLE) / cd_total_vap)) AS split_vap_share,
         least(1.0, greatest(0.0, CAST(cd_unassigned_vap AS DOUBLE) / cd_total_vap)) AS unassigned_vap_share,
         least(1.0, greatest(0.0, p50_lb_mass / cd_total_vap)) AS manski_lb_p50,
         least(1.0, greatest(0.0, (p50_ub_covered_mass + cd_unassigned_vap) / cd_total_vap)) AS manski_ub_p50,
         least(1.0, greatest(0.0, (split_sharp_uncertain_vap + cd_unassigned_vap) / cd_total_vap)) AS manski_max_sharp_width,
         hud_contradicted_zcta_count,
         hud_tract_disagree_zcta_count,
         hud_contradicted_vap_in_cd,
         least(1.0, greatest(0.0, CAST(hud_contradicted_vap_in_cd AS DOUBLE) / cd_total_vap)) AS hud_contradicted_manski_lb,
         least(1.0, greatest(0.0, CAST(hud_contradicted_vap_in_cd + cd_unassigned_vap AS DOUBLE) / cd_total_vap)) AS hud_contradicted_manski_ub
  FROM bounded
)
SELECT congress,
       cd_geoid,
       "State_Abbr",
       n_zctas_total,
       n_unsplit_zctas,
       n_split_zctas,
       cd_total_vap,
       cd_zcta_covered_vap,
       cd_unsplit_zcta_vap,
       cd_split_zcta_vap,
       cd_unassigned_vap,
       cd_zcta_vap_coverage_share,
       exact_unsplit_vap_share,
       split_vap_share,
       unassigned_vap_share,
       manski_lb_p50,
       manski_ub_p50,
       greatest(manski_ub_p50 - manski_lb_p50, 0.0) AS manski_width_p50,
       manski_max_sharp_width,
       (n_split_zctas > 0 OR cd_unassigned_vap > 0 OR exact_unsplit_vap_share < 0.5) AS requires_manski_bounds,
       hud_contradicted_zcta_count,
       hud_tract_disagree_zcta_count,
       hud_contradicted_vap_in_cd,
       hud_contradicted_manski_lb,
       hud_contradicted_manski_ub
FROM rates
