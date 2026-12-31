-- Keep rounding drift at 100%. A larger excess can reflect overlapping reasons.
WITH reasons AS (
  SELECT r."Year", r."State_Abbr", max(w."Year") IS NOT NULL AS has_error,
         CASE WHEN sum(share_of_notices) <= 1 + 1e-12
              THEN least(sum(share_of_notices), 1.0) END AS accounted,
         first_value(reason_key ORDER BY share_of_notices DESC, reason_key) AS top_reason,
         max(share_of_notices) AS top_share
  FROM notice_reason_shares r
  LEFT JOIN (SELECT DISTINCT "Year", "State_Abbr" FROM jurisdictions WHERE regexp_like(wrong_state, 'confrsn_')) w
    ON w."Year" = r."Year" AND w."State_Abbr" = r."State_Abbr"
  WHERE meets_coverage_threshold AND share_of_notices IS NOT NULL
  GROUP BY r."Year", r."State_Abbr"
)
SELECT "Year", "State_Abbr",
       unless(has_error, accounted) AS state_confnotc_reasons_accounted_share,
       CASE WHEN accounted >= 0.5 THEN top_reason END AS state_confnotc_top_reason_key,
       CASE WHEN accounted >= 0.5 THEN least(top_share, 1.0) END AS state_confnotc_top_reason_share
FROM reasons
