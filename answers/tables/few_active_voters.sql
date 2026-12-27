-- Offices with hardly more active voters than ballots cast, for survey_unusual_numbers. Some gave the number of people who voted,
-- or took the inactive voters off twice. Where voters can register at the polls, a whole state can be like that. Then it isn't listed.
WITH offices AS (
  SELECT active.eavs_row_id, active."Year", active."State_Abbr", active.office_code, active.place_id, active.place_name,
         active.number AS regist_actv, ballots.number AS turnout_tot, ballots.number / active.number AS share
  FROM usable_numbers active
  JOIN usable_numbers ballots ON ballots.eavs_row_id = active.eavs_row_id
  WHERE active.question = 'regist_actv' AND active.number > 0 AND ballots.question = 'turnout_tot' AND ballots.number >= 100
), states AS (
  SELECT "Year", "State_Abbr", median(share) AS usual_share FROM offices GROUP BY "Year", "State_Abbr"
), compared AS (
  -- More people vote for president, so only elections of the same kind are compared.
  SELECT one.eavs_row_id, median(other.share) AS usual_share, min(other.share) AS lowest, max(other.share) AS highest, count(*) AS elections
  FROM offices one
  JOIN offices other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other."Year" <> one."Year" AND other."Year" % 4 = one."Year" % 4
  WHERE one.share > 0.95
  GROUP BY one.eavs_row_id
  HAVING count(*) >= 2
)
SELECT o.eavs_row_id, 'regist_actv' AS question, o."Year", o."State_Abbr", o.place_id, o.place_name, o.regist_actv AS number,
       CASE WHEN o.regist_actv = o.turnout_tot THEN 'The office gave the same number, ' || with_commas(o.regist_actv) || ', for active voters and for ballots cast.'
         ELSE 'The office reported ' || with_commas(o.regist_actv) || ' active voters and ' || with_commas(o.turnout_tot) || ' ballots cast, or '
           || CAST(CAST(round(100 * o.share) AS BIGINT) AS VARCHAR) || ' ballots for every 100 active voters.' END
         || ' In its ' || CAST(c.elections AS VARCHAR) || ' other ' || CASE WHEN o."Year" % 4 = 0 THEN 'elections for president' ELSE 'midterm elections' END
         || ' it was ' || CASE WHEN round(100 * c.lowest) = round(100 * c.highest) THEN '' ELSE CAST(CAST(round(100 * c.lowest) AS BIGINT) AS VARCHAR) || ' to ' END
         || CAST(CAST(round(100 * c.highest) AS BIGINT) AS VARCHAR) || '.' AS evidence
FROM offices o
JOIN compared c ON c.eavs_row_id = o.eavs_row_id
JOIN states s ON s."Year" = o."Year" AND s."State_Abbr" = o."State_Abbr"
WHERE o.share > 1.1 * c.usual_share AND o.share > 1.1 * s.usual_share
