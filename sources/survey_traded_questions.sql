-- Two questions of one section that each have the other's usual numbers, in nearly every office of a state.
WITH numbers AS (
  SELECT question, split_part(question, '_', 1) AS section, split_part(eavs_row_id, '|', 1) AS filed_year,
    split_part(eavs_row_id, '|', 2) AS state_code, coalesce(nullif(split_part(eavs_row_id, '|', 3), 'NA'), split_part(eavs_row_id, '|', 4)) AS office_code,
    number, ln(number + 0.5) AS size
  FROM survey_numbers
  WHERE number >= 0 AND split_part(eavs_row_id, '|', 5) = '1'
    -- The ways to register change with every new website, and "other" means something else each time.
    AND regexp_like(question, '^(reg|regist|turnout|remov|confnotc|mail|pollplace|prov|trans|retrn|count|rej|pworker)_') AND NOT regexp_like(question, '_(oth|spoil)')
),
years AS (
  SELECT question, state_code, office_code, median(size) AS usual_size
  FROM numbers GROUP BY question, state_code, office_code HAVING count(*) >= 4
),
sized AS (
  SELECT numbers.*, years.usual_size
  FROM years JOIN numbers ON numbers.question = years.question AND numbers.state_code = years.state_code
    AND numbers.office_code = years.office_code
),
misses AS (
  SELECT one.state_code, one.filed_year, one.question, other.question AS other_question, one.number, other.number AS other_number,
    least(abs(one.size - one.usual_size), 3) + least(abs(other.size - other.usual_size), 3) AS own_miss,
    least(abs(one.size - other.usual_size), 3) + least(abs(other.size - one.usual_size), 3) AS traded_miss
  FROM sized one JOIN sized other ON other.state_code = one.state_code AND other.filed_year = one.filed_year
    AND other.office_code = one.office_code AND other.section = one.section AND other.question > one.question
  WHERE one.number <> other.number
),
found AS (
  SELECT state_code, filed_year, question, other_question, count(*) AS offices, sum(number) AS number, sum(other_number) AS other_number,
    avg(own_miss) AS own_miss, avg(traded_miss) AS traded_miss,
    CAST(count(CASE WHEN traded_miss < own_miss THEN 1 END) AS DOUBLE) / count(*) AS share_fitting_better
  FROM misses GROUP BY state_code, filed_year, question, other_question
)
SELECT question, other_question, state_code AS "State_Abbr", CAST(filed_year AS BIGINT) AS "Year", offices,
  number, other_number, own_miss, traded_miss, share_fitting_better,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('questions_have_not_traded.', found.question) AND answer."State_Abbr" = found.state_code
      AND answer.years = found.filed_year
  ) AS answered
FROM found
WHERE ((offices >= 10 AND share_fitting_better >= 0.8)
    OR (offices BETWEEN 1 AND 9 AND share_fitting_better = 1.0 AND own_miss >= 1.5))
  AND traded_miss < own_miss / 2
