-- Offices with hardly more active voters than ballots cast, for survey_unusual_numbers. Some gave the number of people who voted,
-- or took the inactive voters off twice. Others gave their list of voters as ballots, so the label goes on the number that is
-- further from the office's other elections. Where voters can register at the polls, a whole state can be like that. Then it isn't listed.
WITH offices AS (
  SELECT active.eavs_row_id, active."Year", active."State_Abbr", active.office_code, active.place_id, active.place_name,
         active.number AS regist_actv, ballots.number AS turnout_tot, ballots.number / active.number AS share,
         inactive.number AS regist_inctv, sdr.number AS sdr_tot, total_reg.number AS regist_tot
  FROM usable_numbers active
  JOIN usable_numbers ballots ON ballots.eavs_row_id = active.eavs_row_id
  LEFT JOIN usable_numbers inactive ON inactive.eavs_row_id = active.eavs_row_id AND inactive.question = 'regist_inctv'
  LEFT JOIN usable_numbers sdr ON sdr.eavs_row_id = active.eavs_row_id AND sdr.question = 'sdr_tot'
  LEFT JOIN usable_numbers total_reg ON total_reg.eavs_row_id = active.eavs_row_id AND total_reg.question = 'regist_tot'
  WHERE active.question = 'regist_actv' AND active.number > 0 AND ballots.question = 'turnout_tot' AND ballots.number >= 100
), states AS (
  SELECT "Year", "State_Abbr", median(share) AS usual_share, count(sdr_tot) AS sdr_reported FROM offices GROUP BY "Year", "State_Abbr"
), others AS (
  -- More people vote for president, so only elections of the same kind are compared.
  SELECT one.eavs_row_id, median(other.share) AS usual_share, min(other.share) AS lowest, max(other.share) AS highest, count(*) AS elections,
         max(one.regist_actv) / median(other.regist_actv) AS active_change, max(one.turnout_tot) / median(other.turnout_tot) AS ballots_change
  FROM offices one
  JOIN offices other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other."Year" <> one."Year" AND other."Year" % 4 = one."Year" % 4
  GROUP BY one.eavs_row_id
  HAVING count(*) >= 2
), compared AS (
  -- Next to how much the state's other offices changed.
  SELECT x.*, abs(ln(x.ballots_change / median(x.ballots_change) OVER state)) > abs(ln(x.active_change / median(x.active_change) OVER state)) AS ballots_are_odd
  FROM others x JOIN offices o ON o.eavs_row_id = x.eavs_row_id
  WINDOW state AS (PARTITION BY o."Year", o."State_Abbr")
)
SELECT o.eavs_row_id, CASE WHEN c.ballots_are_odd THEN 'turnout_tot' ELSE 'regist_actv' END AS question, o."Year", o."State_Abbr", o.place_id, o.place_name,
       CASE WHEN c.ballots_are_odd THEN o.turnout_tot ELSE o.regist_actv END AS number,
       CASE WHEN o.regist_actv = o.turnout_tot THEN 'The office gave the same number, ' || with_commas(o.regist_actv) || ', for active voters and for ballots cast.'
         ELSE 'The office reported ' || with_commas(o.regist_actv) || ' active voters and ' || with_commas(o.turnout_tot) || ' ballots cast, or '
           || CAST(CAST(round(100 * o.share) AS BIGINT) AS VARCHAR) || ' ballots for every 100 active voters.' END
         || ' In its ' || CAST(c.elections AS VARCHAR) || ' other ' || CASE WHEN o."Year" % 4 = 0 THEN 'elections for president' ELSE 'midterm elections' END
         || ' it was ' || CASE WHEN round(100 * c.lowest) = round(100 * c.highest) THEN '' ELSE CAST(CAST(round(100 * c.lowest) AS BIGINT) AS VARCHAR) || ' to ' END
         || CAST(CAST(round(100 * c.highest) AS BIGINT) AS VARCHAR) || '. Its '
         || CASE WHEN c.ballots_are_odd THEN 'ballots' ELSE 'active voters' END || ' differ more from those elections than its ' || CASE WHEN c.ballots_are_odd THEN 'active voters.' ELSE 'ballots.' END AS evidence
FROM offices o
JOIN compared c ON c.eavs_row_id = o.eavs_row_id
JOIN states s ON s."Year" = o."Year" AND s."State_Abbr" = o."State_Abbr"
WHERE o.share > 0.95 AND o.share > 1.1 * c.usual_share AND o.share > 1.1 * s.usual_share
  -- Suppress SDR and inactive-reactivation states when ballots stay within active + SDR
  -- (or active + inactive + SDR <= 105% of total registered), unless active is an exact copy of ballots.
  AND NOT (
    o.regist_actv <> o.turnout_tot
    AND (
      o.turnout_tot <= o.regist_actv + coalesce(o.sdr_tot, 0)
      OR (
        o.turnout_tot <= o.regist_actv + coalesce(o.regist_inctv, 0) + coalesce(o.sdr_tot, 0)
        AND o.turnout_tot <= 1.05 * coalesce(o.regist_tot, o.regist_actv + coalesce(o.regist_inctv, 0))
      )
    )
  )
  -- Exempt statutory SDR states when sdr_tot was not asked (Year < 2008 or state all-NULL),
  -- unless extreme (turnout_tot > 1.25 * regist_actv) or exact copy.
  AND NOT (
    o.regist_actv <> o.turnout_tot
    AND o."State_Abbr" IN ('ID', 'ME', 'MN', 'NH', 'WI', 'WY')
    AND (o."Year" < 2008 OR s.sdr_reported = 0)
    AND o.turnout_tot <= 1.25 * o.regist_actv
  )
