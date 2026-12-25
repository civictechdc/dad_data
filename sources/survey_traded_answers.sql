-- Two questions of one section that hold each other's usual numbers in a few offices. `survey_traded_questions` looks at whole states.
WITH numbers AS (
  SELECT eavs_row_id, question, section, "Year", "State_Abbr", number, ln(number + 0.5) AS size, usual_size - size AS to_usual
  FROM survey_unmarked_numbers
  WHERE number > 0 AND usual_size IS NOT NULL AND section <> 'dropbox' AND NOT regexp_like(question, '_count[12]$')
),
-- How far an office usually is from its other years: a question that jumps around proves less.
spreads AS (
  SELECT question, "State_Abbr", greatest(median(abs(to_usual)), 0.25) AS spread FROM numbers GROUP BY question, "State_Abbr"
),
-- `usual` is the size the office would have had that year, going by its other years.
odd AS (
  SELECT numbers.eavs_row_id, numbers.question, numbers.section, numbers."Year", numbers."State_Abbr", numbers.number, numbers.size,
    numbers.size + numbers.to_usual AS usual, spreads.spread, abs(numbers.to_usual) / spreads.spread AS miss
  FROM spreads JOIN numbers ON numbers.question = spreads.question AND numbers."State_Abbr" = spreads."State_Abbr"
  WHERE abs(numbers.to_usual) >= 3 * spreads.spread
),
pairs AS (
  SELECT one.eavs_row_id, one."Year", one."State_Abbr", one.question, other.question AS other_question, one.number, other.number AS other_number,
    exp(one.usual) AS usual_number, exp(other.usual) AS other_usual_number, least(one.miss, other.miss) AS own_miss,
    greatest(abs(other.size - one.usual) / one.spread, abs(one.size - other.usual) / other.spread) AS traded_miss
  FROM odd one JOIN odd other ON other.eavs_row_id = one.eavs_row_id AND other.section = one.section AND other.question > one.question
  -- "Other" means something else each time.
  WHERE greatest(one.number, other.number) >= 20 AND NOT (regexp_like(one.question, '_oth[0-9]') AND regexp_like(other.question, '_oth[0-9]'))
),
found AS (
  SELECT pairs.*, count(*) OVER (PARTITION BY question, other_question, "State_Abbr", "Year") AS offices
  FROM pairs WHERE traded_miss <= 1.5
)
SELECT eavs_row_id, "Year", "State_Abbr", split_part(eavs_row_id, '|', 4) AS office_name, question, other_question, number, other_number,
  usual_number, other_usual_number, own_miss, traded_miss, offices,
  -- One pair proves little: questions of two different sections, which can't have traded, fit about half as often.
  -- Three offices with the same pair don't fit by chance, and hardly any numbers this far off fit this well.
  offices >= 3 OR (own_miss >= 5 AND traded_miss <= 0.75) AS traded,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('answers_have_not_traded.', found.question) AND answer."State_Abbr" = found."State_Abbr"
      AND answer.years = CAST(found."Year" AS VARCHAR) AND answer.place_id IN ('all', split_part(found.eavs_row_id, '|', 3))
  ) AS answered
FROM found
