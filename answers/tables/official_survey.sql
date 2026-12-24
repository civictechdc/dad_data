-- What local election officials told a national survey, by how many voters their office serves.
WITH answers AS (
  SELECT s."Year", s.question, t.tier,
         100 * CASE t.tier WHEN '0_5k' THEN s.up_to_5000 WHEN '5k_25k' THEN s.up_to_25000
                           WHEN '25k_100k' THEN s.up_to_100000 ELSE s.over_100000 END AS percent
  FROM election_official_survey s
  CROSS JOIN (VALUES ('0_5k'), ('5k_25k'), ('25k_100k'), ('over_100k')) t (tier)
  WHERE s.answer = 'Yes'
)
SELECT "Year", tier AS evic_jurisdiction_size_tier,
       max(percent) FILTER (WHERE question = 'RETIREMENTELIG') AS evic_natl_tier_retire_elig_pct,
       max(percent) FILTER (WHERE question = 'LEAVELEO') AS evic_natl_tier_leave_leo_pct,
       max(percent) FILTER (WHERE question = 'HARASS_MYSELF') AS evic_natl_tier_harass_myself_pct
FROM answers
GROUP BY "Year", tier
