-- Each answer in words in our survey table that isn't what the government's 2004 to 2024 file has on that row, and how we know.
-- A text that only says there is no answer, such as N/A, counts as none on both sides.
WITH filed AS (
  SELECT question, line, words FROM survey_filed_words WHERE NOT says_no_answer(words)
), changed AS (
  SELECT coalesce(f.question, w.question) AS question, coalesce(f.line, w.line) AS line, f.words AS filed_words, w.words
  FROM filed f
  FULL JOIN survey_words w ON w.question = f.question AND w.line = f.line
  WHERE f.words IS DISTINCT FROM w.words
), placed AS (
  -- `source` is the row that has this office's answer, and `owner` is the office that the words on this row belong to.
  SELECT c.*, o.eavs_row_id, o."Year", o."State_Abbr", o."FIPSCode", source.eavs_row_id AS filed_on, source."FIPSCode" AS filed_on_code,
         owner.eavs_row_id AS belongs_to, initcap(source."Jurisdiction_Name") AS source_name, initcap(owner."Jurisdiction_Name") AS owner_name
  FROM changed c
  JOIN survey_offices o ON o.line = c.line
  LEFT JOIN survey_moved_answers m ON m.question = c.question AND m.line = c.line
  LEFT JOIN survey_offices source ON source.line = m.source_line
  LEFT JOIN survey_moved_answers given ON given.question = c.question AND given.source_line = c.line
  LEFT JOIN survey_offices owner ON owner.line = given.line
), numbers AS (
  SELECT eavs_row_id, filed_on, count(*) AS moved FROM survey_changed_values WHERE filed_on IS NOT NULL GROUP BY eavs_row_id, filed_on
), one_year AS (
  -- The government also has a file for each year alone. Its comments can be on another row there.
  SELECT p.eavs_row_id, p.question,
         bool_or(ltrim(s.survey_code, '0') = ltrim(p."FIPSCode", '0')) AS on_own_row,
         bool_or(ltrim(s.survey_code, '0') = ltrim(p.filed_on_code, '0')) AS on_other_row
  FROM placed p
  JOIN survey_comments s ON s."Year" = p."Year"
    AND regexp_replace(upper(s.comment), '[^A-Z0-9]', '', 'g') = regexp_replace(upper(p.words), '[^A-Z0-9]', '', 'g')
  GROUP BY p.eavs_row_id, p.question
)
SELECT p.eavs_row_id, p."Year", p."State_Abbr", p.question, p.filed_words, p.words, p.filed_on,
       CASE WHEN p.filed_words IS NOT NULL THEN p.belongs_to END AS belongs_to,
       concat_ws(' ',
         CASE WHEN p.filed_words IS NULL THEN NULL
              WHEN p.owner_name IS NULL THEN 'The words on this office''s row are another office''s, and we can''t tell whose.'
              ELSE concat('The words on this office''s row belong to ', p.owner_name, '.') END,
         CASE WHEN p.words IS NOT NULL THEN concat('The federal file has this office''s words on the row of ', p.source_name, '.')
              WHEN p.source_name IS NULL THEN 'The federal file lost this office''s own answer.'
              ELSE concat('This office''s own answers are on the row of ', p.source_name, ', which has no words here.') END,
         CASE WHEN n.moved > 0 THEN concat('That row also has ', with_commas(n.moved), ' of this office''s numbers.') END,
         CASE WHEN y.on_own_row AND NOT y.on_other_row THEN concat('The federal file for ', p."Year", ' alone has the words on this office''s row.')
              WHEN y.on_other_row AND NOT y.on_own_row THEN concat('The federal file for ', p."Year", ' alone has the words on that other row too.') END) AS evidence
FROM placed p
LEFT JOIN numbers n ON n.eavs_row_id = p.eavs_row_id AND n.filed_on = p.filed_on
LEFT JOIN one_year y ON y.eavs_row_id = p.eavs_row_id AND y.question = p.question
