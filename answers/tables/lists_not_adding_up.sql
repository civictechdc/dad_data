-- Offices whose list of voters doesn't add up, for survey_unusual_numbers: the list two years before, plus the new voters,
-- minus those taken off, should give the list now. It rarely does to the voter, and some states count voters who moved within
-- the state on one side only. So each office is compared with the typical office of its state in the same survey.
-- Only one of the four numbers gets the label: the one with which the list would fit, had the office given what its other
-- surveys suggest. Where no single one explains at least half of the gap, we can't tell, and none is listed.
-- Tested with the numbers on our list of errors left in (2027-01-01): 30% of those it names are on that list, against 3% of all.
WITH lists AS (
  SELECT l.eavs_row_id, l."Year", l."State_Abbr", l.office_code, l.place_id, l.place_name, l.number AS voters, joined.number AS joined, gone.number AS gone,
         lag(l.eavs_row_id) OVER office AS row_before, lag(l."Year") OVER office AS year_before, lag(l.number) OVER office AS voters_before,
         lag(l."Year", 2) OVER office AS year_earlier, lag(l.number, 2) OVER office AS voters_earlier,
         lead(l."Year") OVER office AS year_after, lead(l.number) OVER office AS voters_after
  FROM usable_numbers l
  LEFT JOIN usable_numbers joined ON joined.eavs_row_id = l.eavs_row_id AND joined.question = 'reg_valid' AND joined.number > 0
  LEFT JOIN usable_numbers gone ON gone.eavs_row_id = l.eavs_row_id AND gone.question = 'remov_tot' AND gone.number > 0
  WHERE l.question = 'regist_tot' AND l.number > 0
  WINDOW office AS (PARTITION BY l."State_Abbr", l.office_code ORDER BY l."Year")
), usual AS (
  -- The office's other surveys, for a list of the same size.
  SELECT one.eavs_row_id, max(one.voters) * median(other.joined / other.voters) AS joined, max(one.voters) * median(other.gone / other.voters) AS gone
  FROM lists one
  JOIN lists other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other."Year" <> one."Year"
  GROUP BY one.eavs_row_id
), gaps AS (
  SELECT *, voters_before + joined - gone AS expected, greatest(voters, voters_before) AS size,
         (voters - voters_before - joined + gone) / greatest(voters, voters_before) AS gap
  FROM lists
  WHERE year_before = "Year" - 2 AND joined IS NOT NULL AND gone IS NOT NULL
), states AS (
  SELECT *, median(gap) OVER state AS usual_gap, count(*) OVER state AS offices
  FROM gaps
  WINDOW state AS (PARTITION BY "Year", "State_Abbr")
), compared AS (
  SELECT *, gap - usual_gap AS off, median(abs(gap - usual_gap)) OVER (PARTITION BY "Year", "State_Abbr") AS usually_off
  FROM states
), tried AS (
  -- How far off the list still is with a usual number in the place of each of the four. For a list that is the middle of two
  -- others: of the surveys on both sides where there are two, so that one odd list can't make its neighbor look odd.
  SELECT c.*, usual.joined AS usual_joined, usual.gone AS usual_gone,
         abs(c.off + (c.joined - usual.joined) / c.size) AS without_joined,
         abs(c.off - (c.gone - usual.gone) / c.size) AS without_gone,
         abs(c.off - (c.voters - (c.voters_before + coalesce(c.voters_after, c.voters_earlier)) / 2) / c.size) AS without_list,
         abs(c.off + (c.voters_before - (c.voters + coalesce(c.voters_earlier, c.voters_after)) / 2) / c.size) AS without_list_before
  FROM compared c
  JOIN usual ON usual.eavs_row_id = c.eavs_row_id
  -- With only two lists, nothing says which of them is odd.
  WHERE c.offices >= 10 AND c.voters >= 1000 AND abs(c.off) > 0.15 AND abs(c.off) > 5 * greatest(c.usually_off, 0.01)
    AND coalesce(c.voters_earlier, c.voters_after) IS NOT NULL
), named AS (
  SELECT *, CASE least(without_joined, without_gone, without_list, without_list_before)
              WHEN without_gone THEN 'remov_tot' WHEN without_joined THEN 'reg_valid' WHEN without_list THEN 'regist_tot' ELSE 'regist_tot before' END AS odd
  FROM tried
  WHERE least(without_joined, without_gone, without_list, without_list_before) < 0.5 * abs(off)
), told AS (
  SELECT CASE odd WHEN 'regist_tot before' THEN row_before ELSE eavs_row_id END AS eavs_row_id, split_part(odd, ' ', 1) AS question,
         CASE odd WHEN 'regist_tot before' THEN year_before ELSE "Year" END AS "Year", "State_Abbr", place_id, place_name,
         CASE odd WHEN 'remov_tot' THEN gone WHEN 'reg_valid' THEN joined WHEN 'regist_tot' THEN voters ELSE voters_before END AS number,
         CASE odd WHEN 'remov_tot' THEN usual_gone WHEN 'reg_valid' THEN usual_joined END AS usual_number, abs(off) AS off,
         'By the office''s own numbers, its list in ' || CAST("Year" AS VARCHAR) || ' should have ' || with_commas(CAST(expected AS BIGINT)) || ' voters: '
           || with_commas(CAST(voters_before AS BIGINT)) || ' in ' || CAST(year_before AS VARCHAR) || ', plus ' || with_commas(CAST(joined AS BIGINT)) || ' new ones, minus '
           || with_commas(CAST(gone AS BIGINT)) || ' taken off. It has ' || with_commas(CAST(voters AS BIGINT)) || ', which is ' || with_commas(CAST(abs(voters - expected) AS BIGINT))
           || CASE WHEN voters > expected THEN ' more.' ELSE ' fewer.' END || ' In the typical office of its state, '
           || CASE WHEN round(100 * abs(usual_gap)) = 0 THEN 'such a sum fits the list.'
                ELSE 'the list is about ' || CAST(CAST(round(100 * abs(usual_gap)) AS BIGINT) AS VARCHAR) || '% ' || CASE WHEN usual_gap > 0 THEN 'larger' ELSE 'smaller' END || ' than such a sum.' END
           || CASE odd
                WHEN 'remov_tot' THEN ' The number taken off is the likely reason: for a list of this size, the office usually reports about ' || with_commas(CAST(round(usual_gone) AS BIGINT)) || '.'
                WHEN 'reg_valid' THEN ' The number of new voters is the likely reason: for a list of this size, the office usually reports about ' || with_commas(CAST(round(usual_joined) AS BIGINT)) || '.'
                ELSE ' Its list in ' || CAST(CASE odd WHEN 'regist_tot' THEN "Year" ELSE year_before END AS VARCHAR) || ' is the likely reason: the office gave '
                  || with_commas(CAST(CASE odd WHEN 'regist_tot' THEN voters_before ELSE voters END AS BIGINT)) || ' in ' || CAST(CASE odd WHEN 'regist_tot' THEN year_before ELSE "Year" END AS VARCHAR) || ' and '
                  || with_commas(CAST(CASE odd WHEN 'regist_tot' THEN coalesce(voters_after, voters_earlier) ELSE coalesce(voters_earlier, voters_after) END AS BIGINT)) || ' in '
                  || CAST(CASE odd WHEN 'regist_tot' THEN coalesce(year_after, year_earlier) ELSE coalesce(year_earlier, year_after) END AS VARCHAR) || '.' END AS evidence
  FROM named
), parts AS (
  -- One reason or one way to sign up can be all that makes the total odd. Then it is as doubtful as the total.
  -- survey_unusual_numbers compares voters who died with the deaths in the county, which says more.
  SELECT part.eavs_row_id, part.question, told."Year", told."State_Abbr", told.place_id, told.place_name, part.number, told.off,
         'This alone is above the ' || with_commas(CAST(round(told.usual_number) AS BIGINT)) || ' that the office usually reports for all ' || totals.words || '. ' || told.evidence AS evidence
  FROM told
  JOIN survey_totals totals ON totals.total = told.question
  JOIN usable_numbers part ON part.eavs_row_id = told.eavs_row_id AND regexp_like(part.question, totals.parts)
  WHERE told.number > told.usual_number AND part.number > told.usual_number AND part.question NOT IN (told.question, 'remov_death')
)
-- One list can fail twice, next to the one before and the one after. Then the larger gap explains it.
SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, evidence
FROM (
  SELECT *, row_number() OVER (PARTITION BY eavs_row_id, question ORDER BY off DESC, evidence) AS place
  FROM (SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, off, evidence FROM told UNION ALL SELECT * FROM parts) AS every_one
) AS ranked
WHERE place = 1
