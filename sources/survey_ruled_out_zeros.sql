-- Zeros that other answers of the same office rule out. The office most likely had no answer and wrote 0.
-- `other_answer`: no voters with a provisional ballot, for example, next to 7,937 such ballots counted. One or two could
-- be filed under another question, so a small number doesn't rule the 0 out.
-- `total_leaves_room`: the list of the 0 adds up to its total in the office's other surveys, also in one right before or after. In this one it misses
-- about as many as the office usually gives for the question with the 0, and no other 0 in the list could stand for them.
WITH lists AS (
  SELECT total, list, question FROM survey_lists WHERE adds_up
), sums AS (
  SELECT total.eavs_row_id, total."Year", total."State_Abbr", total.office_code, lists.total, lists.list, total.number AS whole, total.number - sum(part.number) AS left_over
  FROM survey_unmarked_numbers total
  JOIN lists ON lists.total = total.question
  JOIN survey_numbers part ON part.eavs_row_id = total.eavs_row_id AND part.question = lists.question
  LEFT JOIN survey_unmarked_numbers unmarked ON unmarked.eavs_row_id = part.eavs_row_id AND unmarked.question = part.question
  WHERE total.number > 0
  -- A part that is marked as wrong can be what the list misses.
  GROUP BY total.eavs_row_id, total."Year", total."State_Abbr", total.office_code, lists.total, lists.list, total.number HAVING count(*) = count(unmarked.question)
), short_lists AS (
  SELECT one.eavs_row_id, one.total, one.list, one.left_over
  FROM sums one
  JOIN sums other ON other."State_Abbr" = one."State_Abbr" AND other.office_code = one.office_code AND other.total = one.total AND other.list = one.list AND other."Year" <> one."Year"
  WHERE one.left_over >= 20 AND 20 * one.left_over >= one.whole
  GROUP BY one.eavs_row_id, one.total, one.list, one.whole, one.left_over
  HAVING count(*) >= 2 AND median(abs(other.left_over) / other.whole) <= 0.02 AND one.whole BETWEEN 0.4 * median(other.whole) AND 2.5 * median(other.whole)
    -- Where the list doesn't add up in the surveys right before and after either, something else is missing from it, or the question changed.
    AND coalesce(min(CASE WHEN abs(other."Year" - one."Year") = 2 THEN abs(other.left_over) / other.whole END), 0) <= 0.05
), zeros AS (
  SELECT zero.eavs_row_id, zero.question, zero."Year", zero."State_Abbr", short_lists.total, short_lists.list, short_lists.left_over, median(other.number) AS usual, min(other.number) AS lowest, count(*) AS surveys, min(other."Year") AS first_year
  FROM short_lists
  JOIN lists ON lists.total = short_lists.total AND lists.list = short_lists.list
  JOIN survey_unmarked_numbers zero ON zero.eavs_row_id = short_lists.eavs_row_id AND zero.question = lists.question AND zero.number = 0
  JOIN survey_unmarked_numbers other ON other."State_Abbr" = zero."State_Abbr" AND other.office_code = zero.office_code AND other.question = zero.question AND other."Year" <> zero."Year"
  GROUP BY zero.eavs_row_id, zero.question, zero."Year", zero."State_Abbr", short_lists.total, short_lists.list, short_lists.left_over
), alone AS (
  SELECT *, sum(CASE WHEN 5 * usual >= left_over THEN 1 ELSE 0 END) OVER (PARTITION BY eavs_row_id, total, list) AS candidates FROM zeros
), found AS (
  SELECT zero.eavs_row_id, zero.question, zero."Year", zero."State_Abbr", 'other_answer' AS reading, pairs.other_question, other.number AS other_number, other.number >= pairs.at_least AS is_ruled_out
  FROM survey_unmarked_numbers zero
  JOIN survey_zero_pairs pairs ON pairs.question = zero.question
  JOIN survey_unmarked_numbers other ON other.eavs_row_id = zero.eavs_row_id AND other.question = pairs.other_question
  WHERE zero.number = 0 AND other.number > 0
  UNION ALL
  SELECT eavs_row_id, question, "Year", "State_Abbr", 'total_leaves_room', total, max(left_over), true
  -- Before an office's first number, its state may not have had the thing yet, such as registration online.
  FROM alone WHERE candidates = 1 AND first_year < "Year" AND surveys >= 3 AND usual >= 20 AND lowest > 0 AND left_over BETWEEN 0.4 * usual AND 2.5 * usual
  GROUP BY eavs_row_id, question, "Year", "State_Abbr", total
)
SELECT found.*,
  EXISTS (
    SELECT 1 FROM survey_answers answer JOIN survey_place_codes code ON code.eavs_row_id = found.eavs_row_id
    WHERE answer.rule = concat('zeros_are_marked.', found.question) AND answer."State_Abbr" = found."State_Abbr"
      AND answer.years = CAST(found."Year" AS VARCHAR) AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM found
