-- Each number in our survey table that isn't what the government's 2004 to 2024 file has on that row, and how we know.
-- A code for no answer, such as -88, counts as no number on both sides.
WITH changed AS (
  SELECT p.line, p.question, CASE WHEN p.filed_number >= 0 THEN p.filed_number END AS filed_number,
         CASE WHEN p.number >= 0 THEN p.number END AS number, p.reason, p.source_line
  FROM survey_put_right p
  WHERE CASE WHEN p.filed_number >= 0 THEN p.filed_number END IS DISTINCT FROM CASE WHEN p.number >= 0 THEN p.number END
), others AS (
  -- What the same office answered in the three nearest other surveys.
  SELECT c.line, c.question, s."Year", s.line AS other_line, a.answer,
         row_number() OVER (PARTITION BY c.line, c.question ORDER BY abs(s."Year" - o."Year"), s.line) AS nth
  FROM changed c
  JOIN survey_offices o ON o.line = c.line
  JOIN survey_offices s ON s."State_Abbr" = o."State_Abbr" AND s."FIPSCode" = o."FIPSCode" AND s."Year" <> o."Year"
  JOIN survey_final_answers a ON a.line = s.line AND a.question = c.question AND a.answer >= 0
), near AS (
  SELECT line, question, string_agg(concat(with_commas(answer), ' in ', "Year"), ', ' ORDER BY "Year", other_line) AS given
  FROM others
  WHERE nth <= 3
  GROUP BY line, question
)
SELECT o.eavs_row_id, o."Year", o."State_Abbr", c.question, c.filed_number, c.number, c.reason, s.eavs_row_id AS filed_on,
       concat(
         CASE WHEN c.reason = 'zero_2006' AND c.number = 0 THEN 'In 2006 the federal 2004-2024 file has nothing where an office gave 0. The federal file for 2006 alone has the 0.'
              WHEN c.reason = 'zero_2006' THEN 'In 2006 the federal 2004-2024 file has a 0 where an office gave no answer. The federal file for 2006 alone has no 0 in any of these places.'
              WHEN c.reason = 'added_up_again' THEN 'The federal number was worked out from this row''s other answers when one of them was another office''s. This is the same sum with this office''s own ones.'
              WHEN s.line IS NULL THEN 'The number on this office''s row is another office''s, and the federal file lost this one''s.'
              ELSE concat('The federal file has this office''s number on the row of ', initcap(s."Jurisdiction_Name"), '.') END,
         CASE WHEN c.reason <> 'zero_2006' THEN ' This office''s nearest other surveys have ' || n.given || '.' END) AS evidence
FROM changed c
JOIN survey_offices o ON o.line = c.line
LEFT JOIN survey_offices s ON s.line = c.source_line
LEFT JOIN near n ON n.line = c.line AND n.question = c.question
