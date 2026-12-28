-- Zeros that other answers of the same office rule out. The office most likely had no answer and wrote 0.
-- `other_answer`: no voters with a provisional ballot, for example, next to 7,937 such ballots counted. One or two could
-- be filed under another question, so a small number doesn't rule the 0 out.
-- `total_leaves_room`: the list of the 0 adds up to its total in the office's other surveys, also in one right before or after. In this one it misses
-- about as many as the office usually gives for the question with the 0, and no other part with a 0 or a blank could stand for them.
-- `usual_share`: at the lowest share of mail ballots in any other survey of the office, its voters would have sent 20 or more.
WITH lists AS (
  SELECT total, list, question, first_year, last_year FROM survey_lists WHERE adds_up
), sums AS (
  SELECT total.eavs_row_id, total."Year", total."State_Abbr", total.office_code, lists.total, lists.list, total.number AS whole, total.number - sum(part.number) AS left_over
  FROM survey_unmarked_numbers total
  JOIN lists ON lists.total = total.question
  JOIN survey_numbers part ON part.eavs_row_id = total.eavs_row_id AND part.question = lists.question
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = part.eavs_row_id AND unmarked.question = part.question
  WHERE total.number > 0
    AND (TRY_CAST(lists.first_year AS BIGINT) IS NULL OR CAST(total."Year" AS BIGINT) >= TRY_CAST(lists.first_year AS BIGINT))
    AND (TRY_CAST(lists.last_year AS BIGINT) IS NULL OR CAST(total."Year" AS BIGINT) <= TRY_CAST(lists.last_year AS BIGINT))
  -- A part that is marked as wrong can be what the list misses.
  GROUP BY total.eavs_row_id, total."Year", total."State_Abbr", total.office_code, lists.total, lists.list, total.number HAVING count(*) = count(unmarked.question)
), short_lists AS (
  SELECT one.eavs_row_id, one."Year", one."State_Abbr", one.office_code, one.total, one.list, one.left_over
  FROM sums one
  JOIN sums other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other.total = one.total AND other.list = one.list AND other."Year" <> one."Year"
  WHERE one.left_over >= 20 AND 20 * one.left_over >= one.whole
  GROUP BY one.eavs_row_id, one."Year", one."State_Abbr", one.office_code, one.total, one.list, one.whole, one.left_over
  HAVING count(*) >= 2 AND median(abs(other.left_over) / other.whole) <= 0.02 AND one.whole BETWEEN 0.4 * median(other.whole) AND 2.5 * median(other.whole)
    -- Where the list doesn't add up in the surveys right before and after either, something else is missing from it, or the question changed.
    AND coalesce(min(CASE WHEN abs(other."Year" - one."Year") = 2 THEN abs(other.left_over) / other.whole END), 0) <= 0.05
), missing AS (
  -- The parts that could stand for what the list misses: with a 0, or blank where the office gave a number right before or after.
  SELECT short_lists.eavs_row_id, lists.question, short_lists."Year", short_lists."State_Abbr", short_lists.total, short_lists.list, short_lists.left_over,
    own.number AS answer, median(other.number) AS usual, max(CASE WHEN abs(other."Year" - short_lists."Year") = 2 THEN other.number ELSE 0 END) AS next_to_it, min(other.number) AS lowest, count(*) AS surveys, min(other."Year") AS first_year,
    -- The office gave this number right before or after, and the list missed as much all the same.
    max(CASE WHEN abs(other."Year" - short_lists."Year") = 2 AND other.number > 0 AND abs(next_to.left_over) > 0.05 * next_to.whole THEN 1 ELSE 0 END) AS misses_more
  FROM short_lists
  JOIN lists ON lists.total = short_lists.total AND lists.list = short_lists.list
  LEFT JOIN survey_unmarked_numbers own ON own.eavs_row_id = short_lists.eavs_row_id AND own.question = lists.question
  JOIN survey_unmarked_numbers other ON other."State_Abbr" = short_lists."State_Abbr" AND other.office_code = short_lists.office_code AND other.question = lists.question AND other."Year" <> short_lists."Year"
  LEFT JOIN sums next_to ON next_to.eavs_row_id = other.eavs_row_id AND next_to.total = short_lists.total AND next_to.list = short_lists.list
  WHERE coalesce(own.number, 0) = 0
    AND (TRY_CAST(lists.first_year AS BIGINT) IS NULL OR CAST(short_lists."Year" AS BIGINT) >= TRY_CAST(lists.first_year AS BIGINT))
    AND (TRY_CAST(lists.last_year AS BIGINT) IS NULL OR CAST(short_lists."Year" AS BIGINT) <= TRY_CAST(lists.last_year AS BIGINT))
    AND (TRY_CAST(lists.first_year AS BIGINT) IS NULL OR CAST(other."Year" AS BIGINT) >= TRY_CAST(lists.first_year AS BIGINT))
    AND (TRY_CAST(lists.last_year AS BIGINT) IS NULL OR CAST(other."Year" AS BIGINT) <= TRY_CAST(lists.last_year AS BIGINT))
  GROUP BY short_lists.eavs_row_id, lists.question, short_lists."Year", short_lists."State_Abbr", short_lists.total, short_lists.list, short_lists.left_over, own.number
), alone AS (
  SELECT *, sum(CASE WHEN 5 * CASE WHEN answer = 0 THEN usual ELSE next_to_it END >= left_over THEN 1 ELSE 0 END) OVER (PARTITION BY eavs_row_id, total, list) AS candidates FROM missing
), mail_ballots AS (
  SELECT eavs_row_id, "Year", "State_Abbr", office_code, max(CASE WHEN question = 'turnout_tot' THEN number END) AS voters,
         max(CASE WHEN question <> 'turnout_tot' THEN number END) AS by_mail
  FROM survey_unmarked_numbers WHERE question IN ('turnout_tot', 'mail_ret', 'mail_count', 'turnout_mail', 'turnout_allmail')
  GROUP BY eavs_row_id, "Year", "State_Abbr", office_code
), usual_shares AS (
  SELECT one.eavs_row_id, one.voters, min(other.by_mail / other.voters) AS lowest
  FROM mail_ballots one
  JOIN mail_ballots other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other."Year" <> one."Year"
  WHERE one.by_mail = 0 AND other.voters > 0 AND other.by_mail IS NOT NULL
  GROUP BY one.eavs_row_id, one.voters HAVING count(CASE WHEN other.voters >= 100 THEN 1 END) >= 3
), found AS (
  SELECT zero.eavs_row_id, zero.question, zero."Year", zero."State_Abbr", 'other_answer' AS reading, pairs.other_question, other.number AS other_number, other.number >= pairs.at_least AS is_ruled_out
  FROM survey_unmarked_numbers zero
  JOIN survey_zero_pairs pairs ON pairs.question = zero.question
  JOIN survey_unmarked_numbers other ON other.eavs_row_id = zero.eavs_row_id AND other.question = pairs.other_question
  WHERE zero.number = 0 AND other.number > 0
  UNION ALL
  SELECT eavs_row_id, question, "Year", "State_Abbr", 'total_leaves_room', total, max(left_over), true
  -- Before an office's first number, its state may not have had the thing yet, such as registration online.
  -- What "other" stands for changes from survey to survey, so it has no usual number.
  FROM alone WHERE answer = 0 AND candidates = 1 AND misses_more = 0 AND NOT regexp_like(question, '_oth[0-9]*$') AND first_year < "Year" AND surveys >= 3 AND usual >= 20 AND lowest > 0 AND left_over BETWEEN 0.4 * usual AND 2.5 * usual
  GROUP BY eavs_row_id, question, "Year", "State_Abbr", total
  UNION ALL
  SELECT zero.eavs_row_id, zero.question, zero."Year", zero."State_Abbr", 'usual_share', 'turnout_tot', usual_shares.voters, true
  FROM usual_shares
  JOIN survey_unmarked_numbers zero ON zero.eavs_row_id = usual_shares.eavs_row_id AND zero.number = 0
  WHERE zero.question IN ('mail_trans_tot', 'mail_ret', 'mail_count', 'turnout_mail') AND usual_shares.lowest * usual_shares.voters >= 20
)
SELECT found.*,
  code.eavs_row_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('zeros_are_marked.', found.question) AND answer."State_Abbr" = found."State_Abbr"
      AND answer.years = CAST(found."Year" AS VARCHAR) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM found
LEFT JOIN survey_place_codes code ON code.eavs_row_id = found.eavs_row_id
