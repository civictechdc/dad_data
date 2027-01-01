-- Offices whose list of voters doesn't add up, for survey_unusual_numbers: the list two years before, plus the new voters,
-- minus those taken off, should give the list now. It rarely does to the voter, and some states count voters who moved within
-- the state on one side only. So each office is compared with the typical office of its state in the same survey.
-- Only one of the four numbers gets the label: the unique one with which the list would fit, had the office given what its
-- other surveys suggest. Where none or more than one explains at least half of the gap, we can't tell, and none is listed.
-- Tested with the numbers on our list of errors left in (2027-01-01): 33% of those it names are on that list, against 3% of all.
WITH office_lists AS (
  SELECT l.eavs_row_id, l."Year", l."State_Abbr", l.office_code, l.place_id, l.place_name, l.number AS voters,
         count(*) OVER (PARTITION BY l."State_Abbr", l.office_code, l."Year") AS office_year_rows
  FROM usable_numbers l
  LEFT JOIN usable_numbers active ON active.eavs_row_id = l.eavs_row_id AND active.question = 'regist_actv'
  LEFT JOIN usable_numbers inactive ON inactive.eavs_row_id = l.eavs_row_id AND inactive.question = 'regist_inctv'
  WHERE l.question = 'regist_tot' AND upper(coalesce(trim(l.office_code), '')) NOT IN ('', 'NA')
    -- A total that leaves out the inactive voters whom the office counts apart can't be compared with lists that have them.
    AND NOT (l.number = coalesce(active.number, -1) AND coalesce(inactive.number, 0) > 0.01 * l.number)
), lists AS (
  SELECT l.eavs_row_id, l."Year", l."State_Abbr", l.office_code, l.place_id, l.place_name, l.voters,
         joined.number AS joined, gone.number AS gone,
         lag(l.eavs_row_id) OVER office AS row_before,
         lag(l."Year") OVER office AS year_before,
         lag(l.place_id) OVER office AS place_id_before,
         lag(l.place_name) OVER office AS place_name_before,
         lag(l.voters) OVER office AS voters_before,
         lag(l."Year", 2) OVER office AS year_earlier,
         lag(l.voters, 2) OVER office AS voters_earlier,
         lead(l."Year") OVER office AS year_after,
         lead(l.voters) OVER office AS voters_after
  FROM office_lists l
  LEFT JOIN usable_numbers joined ON joined.eavs_row_id = l.eavs_row_id AND joined.question = 'reg_valid' AND joined.number > 0
  LEFT JOIN usable_numbers gone ON gone.eavs_row_id = l.eavs_row_id AND gone.question = 'remov_tot' AND gone.number > 0
  WHERE l.office_year_rows = 1 AND l.voters > 0
  WINDOW office AS (PARTITION BY l."State_Abbr", l.office_code ORDER BY l."Year", l.eavs_row_id)
), usual AS (
  -- The office's other surveys, for a list of the same size; require at least two other years per metric.
  SELECT one.eavs_row_id,
         CASE WHEN count(other.joined) >= 2 THEN max(one.voters) * median(other.joined / other.voters) END AS joined,
         CASE WHEN count(other.gone) >= 2 THEN max(one.voters) * median(other.gone / other.voters) END AS gone
  FROM lists one
  JOIN lists other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other."Year" <> one."Year"
  GROUP BY one.eavs_row_id
), gaps AS (
  SELECT *, voters_before + joined - gone AS expected, greatest(voters, voters_before) AS size,
         (voters - voters_before - joined + gone) / greatest(voters, voters_before) AS gap,
         CASE WHEN year_before - year_earlier <= 4 THEN year_earlier END AS near_year_earlier,
         CASE WHEN year_before - year_earlier <= 4 THEN voters_earlier END AS near_voters_earlier,
         CASE WHEN year_after - "Year" <= 4 THEN year_after END AS near_year_after,
         CASE WHEN year_after - "Year" <= 4 THEN voters_after END AS near_voters_after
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
  -- How far off the list still is with a usual number in the place of each of the four. For a list, compare with its two
  -- nearby neighbors (within 4 years) and require the list itself to sit strictly outside them so step-changes aren't blamed.
  SELECT c.*, usual.joined AS usual_joined, usual.gone AS usual_gone,
         abs(c.off + (c.joined - usual.joined) / c.size) AS without_joined,
         abs(c.off - (c.gone - usual.gone) / c.size) AS without_gone,
         CASE WHEN c.voters < least(c.voters_before, coalesce(c.near_voters_after, c.near_voters_earlier))
                OR c.voters > greatest(c.voters_before, coalesce(c.near_voters_after, c.near_voters_earlier))
              THEN abs(c.off - (c.voters - coalesce(c.near_voters_after, c.near_voters_earlier)) / c.size)
         END AS without_list,
         CASE WHEN c.voters_before < least(c.voters, coalesce(c.near_voters_earlier, c.near_voters_after))
                OR c.voters_before > greatest(c.voters, coalesce(c.near_voters_earlier, c.near_voters_after))
              THEN abs(c.off + (c.voters_before - coalesce(c.near_voters_earlier, c.near_voters_after)) / c.size)
         END AS without_list_before
  FROM compared c
  LEFT JOIN usual ON usual.eavs_row_id = c.eavs_row_id
  -- With only two nearby lists, nothing says which of them is odd.
  WHERE c.offices >= 10 AND c.size >= 1000 AND abs(c.off) > 0.15 AND abs(c.off) > 5 * greatest(c.usually_off, 0.01)
    AND coalesce(c.near_voters_earlier, c.near_voters_after) IS NOT NULL
), candidates AS (
  SELECT *,
         CASE WHEN without_joined < 0.5 * abs(off) THEN 1 ELSE 0 END
         + CASE WHEN without_gone < 0.5 * abs(off) THEN 1 ELSE 0 END
         + CASE WHEN without_list < 0.5 * abs(off) THEN 1 ELSE 0 END
         + CASE WHEN without_list_before < 0.5 * abs(off) THEN 1 ELSE 0 END AS matches,
         CASE
           WHEN without_gone < 0.5 * abs(off) THEN 'remov_tot'
           WHEN without_joined < 0.5 * abs(off) THEN 'reg_valid'
           WHEN without_list < 0.5 * abs(off) THEN 'regist_tot'
           WHEN without_list_before < 0.5 * abs(off) THEN 'regist_tot before'
         END AS odd
  FROM tried
), named AS (
  SELECT * FROM candidates WHERE matches = 1
), told AS (
  SELECT CASE odd WHEN 'regist_tot before' THEN row_before ELSE eavs_row_id END AS eavs_row_id, split_part(odd, ' ', 1) AS question,
         CASE odd WHEN 'regist_tot before' THEN year_before ELSE "Year" END AS "Year", "State_Abbr",
         CASE odd WHEN 'regist_tot before' THEN place_id_before ELSE place_id END AS place_id,
         CASE odd WHEN 'regist_tot before' THEN place_name_before ELSE place_name END AS place_name,
         CASE odd WHEN 'remov_tot' THEN gone WHEN 'reg_valid' THEN joined WHEN 'regist_tot' THEN voters ELSE voters_before END AS number,
         CASE odd WHEN 'remov_tot' THEN usual_gone WHEN 'reg_valid' THEN usual_joined END AS usual_number, abs(off) AS off,
         'By the office''s own numbers, its list in ' || CAST("Year" AS VARCHAR) || ' should have '
           || CASE WHEN CAST(expected AS BIGINT) < 0 THEN '-' || with_commas(CAST(abs(CAST(expected AS BIGINT)) AS BIGINT))
                ELSE with_commas(CAST(expected AS BIGINT)) END || ' voters: '
           || with_commas(CAST(voters_before AS BIGINT)) || ' in ' || CAST(year_before AS VARCHAR) || ', plus ' || with_commas(CAST(joined AS BIGINT)) || ' new ones, minus '
           || with_commas(CAST(gone AS BIGINT)) || ' taken off.'
           || CASE WHEN CAST(voters AS BIGINT) = CAST(expected AS BIGINT)
                THEN ' It has ' || with_commas(CAST(voters AS BIGINT)) || ', matching that sum.'
                ELSE ' It has ' || with_commas(CAST(voters AS BIGINT)) || ', which is '
                  || with_commas(CAST(abs(CAST(voters AS BIGINT) - CAST(expected AS BIGINT)) AS BIGINT))
                  || CASE WHEN CAST(voters AS BIGINT) > CAST(expected AS BIGINT) THEN ' more.' ELSE ' fewer.' END END
           || ' In the typical office of its state, '
           || CASE WHEN round(100 * abs(usual_gap)) = 0 THEN 'such a sum fits the list.'
                ELSE 'the list is about ' || CAST(CAST(round(100 * abs(usual_gap)) AS BIGINT) AS VARCHAR) || '% ' || CASE WHEN usual_gap > 0 THEN 'larger' ELSE 'smaller' END || ' than such a sum.' END
           || CASE odd
                WHEN 'remov_tot' THEN ' The number taken off is the likely reason: for a list of this size, the office usually reports about ' || with_commas(CAST(round(usual_gone) AS BIGINT)) || '.'
                WHEN 'reg_valid' THEN ' The number of new voters is the likely reason: for a list of this size, the office usually reports about ' || with_commas(CAST(round(usual_joined) AS BIGINT)) || '.'
                ELSE ' Its list in ' || CAST(CASE odd WHEN 'regist_tot' THEN "Year" ELSE year_before END AS VARCHAR) || ' is the likely reason: the office gave '
                  || with_commas(CAST(CASE odd WHEN 'regist_tot' THEN voters_before ELSE voters END AS BIGINT)) || ' in ' || CAST(CASE odd WHEN 'regist_tot' THEN year_before ELSE "Year" END AS VARCHAR) || ' and '
                  || with_commas(CAST(CASE odd WHEN 'regist_tot' THEN coalesce(near_voters_after, near_voters_earlier) ELSE coalesce(near_voters_earlier, near_voters_after) END AS BIGINT)) || ' in '
                  || CAST(CASE odd WHEN 'regist_tot' THEN coalesce(near_year_after, near_year_earlier) ELSE coalesce(near_year_earlier, near_year_after) END AS VARCHAR) || '.' END AS evidence
  FROM named
), parts AS (
  -- One reason or one way to sign up can be all that makes the total odd. Then it is as doubtful as the total.
  -- survey_unusual_numbers compares voters who died with the deaths in the county, which says more.
  SELECT part.eavs_row_id, part.question, told."Year", told."State_Abbr", told.place_id, told.place_name, part.number, told.off,
         'This alone is above the ' || with_commas(CAST(round(told.usual_number) AS BIGINT)) || ' that the office usually reports for all ' || totals.words || '. ' || told.evidence AS evidence
  FROM told
  JOIN survey_totals totals ON totals.total = told.question
  JOIN usable_numbers part ON part.eavs_row_id = told.eavs_row_id AND regexp_like(part.question, totals.parts)
  WHERE told.number > told.usual_number AND part.number > round(told.usual_number) AND part.question NOT IN (told.question, 'remov_death')
)
-- One list can fail twice, next to the one before and the one after. Then the larger gap explains it.
SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, evidence
FROM (
  SELECT *, row_number() OVER (PARTITION BY eavs_row_id, question ORDER BY off DESC, evidence) AS place
  FROM (SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, off, evidence FROM told UNION ALL SELECT * FROM parts) AS every_one
) AS ranked
WHERE place = 1
