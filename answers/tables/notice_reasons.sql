-- Why a state's offices sent confirmation notices. The top reason is shown only when the reasons explain 50% to 100%
-- of the notices. Where the state's number for one of the reasons is wrong, the others don't add up to anything.
SELECT r."Year", r."State_Abbr", unless(max(w."Year") IS NOT NULL OR sum(share_of_notices) > 1, sum(share_of_notices)) AS state_confnotc_reasons_accounted_share,
       CASE WHEN sum(share_of_notices) BETWEEN 0.5 AND 1
            THEN first_value(reason_key ORDER BY share_of_notices DESC, reason_key) END AS state_confnotc_top_reason_key,
       CASE WHEN sum(share_of_notices) BETWEEN 0.5 AND 1 THEN max(share_of_notices) END AS state_confnotc_top_reason_share
FROM notice_reason_shares r
LEFT JOIN (SELECT DISTINCT "Year", "State_Abbr" FROM jurisdictions WHERE regexp_like(wrong_state, 'confrsn_')) w
  ON w."Year" = r."Year" AND w."State_Abbr" = r."State_Abbr"
WHERE meets_coverage_threshold AND share_of_notices IS NOT NULL
GROUP BY r."Year", r."State_Abbr"
