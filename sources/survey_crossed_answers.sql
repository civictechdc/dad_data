-- Two questions that nearly every office of a state answers with the same number, such as rejected provisional ballots in all
-- and by reason. Where offices hold each other's number in one of the two, that list was joined to the wrong rows.
WITH numbers AS (
  SELECT eavs_row_id, split_part(eavs_row_id, '|', 1) AS year, split_part(eavs_row_id, '|', 2) AS state, question, number
  FROM survey_numbers WHERE regexp_like(question, '^(prov|turnout|mail|count|retrn|trans|regist|remov|confnot|sdr|reg_|rej|uocv|fwab)')
),
-- A number that many answers share proves nothing.
rare AS (
  SELECT year, state, number FROM numbers WHERE number >= 20 GROUP BY year, state, number HAVING count(*) BETWEEN 2 AND 12
),
answers AS (
  SELECT numbers.* FROM rare JOIN numbers ON numbers.year = rare.year AND numbers.state = rare.state AND numbers.number = rare.number
),
-- One office's answer to a question is another office's answer to the other question, and neither gives it to both.
links AS (
  SELECT one.year, one.state, one.question, other.question AS other_question, one.eavs_row_id, other.eavs_row_id AS other_eavs_row_id, one.number,
    own.number AS own_other_number, back.number AS other_own_number
  FROM answers one
  JOIN answers other ON other.year = one.year AND other.state = one.state AND other.number = one.number
    AND other.eavs_row_id <> one.eavs_row_id AND one.question < other.question
  JOIN survey_numbers own ON own.eavs_row_id = one.eavs_row_id AND own.question = other.question
  JOIN survey_numbers back ON back.eavs_row_id = other.eavs_row_id AND back.question = one.question
  WHERE abs(own.number - one.number) > 0.1 * one.number AND abs(back.number - one.number) > 0.1 * one.number
),
-- In a mixed list, an office that holds another's number has its own number at a third one, or at the other one.
pairs AS (
  SELECT DISTINCT links.year, links.state, links.question, links.other_question
  FROM links JOIN links next ON next.eavs_row_id = links.other_eavs_row_id AND next.question = links.question AND next.other_question = links.other_question
),
alike AS (
  SELECT pairs.year, pairs.state, pairs.question, pairs.other_question, count(*) AS offices, avg(CASE WHEN one.number = other.number THEN 1.0 ELSE 0.0 END) AS share_alike
  FROM pairs
  JOIN numbers one ON one.year = pairs.year AND one.state = pairs.state AND one.question = pairs.question
  JOIN numbers other ON other.eavs_row_id = one.eavs_row_id AND other.question = pairs.other_question
  WHERE greatest(one.number, other.number) >= 5
  GROUP BY pairs.year, pairs.state, pairs.question, pairs.other_question
),
found AS (
  SELECT links.*, alike.offices, alike.share_alike
  FROM alike JOIN links ON links.year = alike.year AND links.state = alike.state AND links.question = alike.question AND links.other_question = alike.other_question
  -- Where many offices differ, two of them hold each other's number by chance. Allow small states (3-7 offices, e.g. DE/HI/RI 2006) when mismatches are rare.
  WHERE alike.share_alike >= 0.55
    AND ((alike.offices >= 8 AND (alike.share_alike >= 0.9 OR alike.offices * (1 - alike.share_alike) <= 20))
      OR (alike.offices BETWEEN 3 AND 7 AND alike.offices * (1 - alike.share_alike) <= 2))
)
SELECT found.eavs_row_id, CAST(found.year AS BIGINT) AS "Year", found.state AS "State_Abbr", split_part(found.eavs_row_id, '|', 4) AS office_name,
  found.question, found.number, found.other_question, found.own_other_number, split_part(found.other_eavs_row_id, '|', 4) AS other_office_name,
  found.other_own_number, found.offices, found.share_alike,
  -- One of the office's two answers has a mark.
  one.eavs_row_id IS NULL OR other.eavs_row_id IS NULL AS marked
FROM found
LEFT JOIN survey_unmarked_numbers one ON one.eavs_row_id = found.eavs_row_id AND one.question = found.question
LEFT JOIN survey_unmarked_numbers other ON other.eavs_row_id = found.eavs_row_id AND other.question = found.other_question
