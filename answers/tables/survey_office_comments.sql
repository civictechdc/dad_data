-- The comments that election offices wrote into the federal survey, each next to the office's numbers that it is
-- about. `survey_comment_topics` says which numbers belong to which questions, since the numbering changes over the years.
-- The comments are always on the right of a join. On the left, DocSpec gathers them in memory again at each join, and
-- their size multiplies until the build runs out.
WITH places AS (
  SELECT eavs_row_id, "Year", "State_Abbr", "Jurisdiction_Name", canonical_geo_id,
         CASE
           -- In 2010 Wisconsin's counties have no code, only a name.
           WHEN "State_Abbr" = 'WI' AND "Year" = 2010 THEN upper(replace("Jurisdiction_Name", ' COUNTY', ''))
           -- In 2014 its towns have only the last five digits here, and the county's before them in the comments. Not in 2012: the
           -- wards of that year have numbers of their own, and 72 of them end like another town's code.
           WHEN "State_Abbr" = 'WI' AND "Year" = 2014 THEN right(split_part(eavs_row_id, '|', 3), 5)
           ELSE lpad(split_part(eavs_row_id, '|', 3), 10, '0')
         END AS place_key
  FROM jurisdictions
  -- A place with two rows in one year has its comments on the first.
  WHERE split_part(eavs_row_id, '|', 5) = '1' AND (split_part(eavs_row_id, '|', 3) <> 'NA' OR ("State_Abbr" = 'WI' AND "Year" = 2010))
), names AS (
  SELECT "Year", survey_code, coalesce(max(office_name), 'Office ' || survey_code) AS office_name FROM survey_comments GROUP BY "Year", survey_code
), comments AS (
  SELECT c."Year", c.survey_code, c.questions, coalesce(c.office_name, n.office_name) AS office_name, c.comment, s."State_Abbr",
         CASE WHEN s."State_Abbr" = 'WI' AND c."Year" = 2010 THEN upper(replace(c.office_name, ' COUNTY', ''))
              WHEN s."State_Abbr" = 'WI' AND c."Year" = 2014 THEN right(c.survey_code, 5) ELSE c.survey_code END AS place_key
  -- Wisconsin's towns have codes that start with 00000 in some years.
  FROM dim_state s JOIN (
    names n JOIN survey_comments c ON n."Year" = c."Year" AND n.survey_code = c.survey_code
  ) ON s.state_fips = CASE WHEN c.survey_code LIKE '00000%' THEN '55' ELSE left(c.survey_code, 2) END
), topics AS (
  SELECT *, '^(' || replace(replace(numbers, '*', '.*'), ';', '|') || ')$' AS pattern FROM survey_comment_topics
), judged AS (
  SELECT eavs_row_id, question, 1 AS marked, 0 AS unanswered FROM survey_inconsistent_numbers WHERE eavs_row_id IS NOT NULL
  UNION ALL SELECT eavs_row_id, question, 0, 1 FROM survey_unanswered_numbers
), topics_of_numbers AS (
  SELECT j.question, t.questions, t.first_year, t.last_year
  FROM (SELECT DISTINCT question FROM judged) j JOIN topics t ON regexp_like(j.question, t.pattern)
), judged_topics AS (
  SELECT j.eavs_row_id, t.questions, sum(j.marked) AS numbers_marked, sum(j.unanswered) AS numbers_unanswered
  FROM judged j
  JOIN topics_of_numbers t ON t.question = j.question
    AND CAST(split_part(j.eavs_row_id, '|', 1) AS BIGINT) BETWEEN t.first_year AND t.last_year
  GROUP BY j.eavs_row_id, t.questions
), placed AS (
  SELECT c."Year", c.survey_code, c.questions, c."State_Abbr", p.eavs_row_id, p.canonical_geo_id AS place_id,
         coalesce(p."Jurisdiction_Name", c.office_name) AS place_name, c.comment,
         count(*) OVER (PARTITION BY c."Year", c."State_Abbr", c.questions, md5(c.comment)) AS offices_with_same_comment
  FROM places p RIGHT JOIN comments c ON p."Year" = c."Year" AND p."State_Abbr" = c."State_Abbr" AND p.place_key = c.place_key
), described AS (
  SELECT t.topic, t.numbers, c.* FROM topics t JOIN placed c ON t.questions = c.questions AND c."Year" BETWEEN t.first_year AND t.last_year
)
SELECT c.*, CASE WHEN c.eavs_row_id IS NOT NULL THEN coalesce(j.numbers_marked, 0) END AS numbers_marked,
       CASE WHEN c.eavs_row_id IS NOT NULL THEN coalesce(j.numbers_unanswered, 0) END AS numbers_unanswered
FROM judged_topics j RIGHT JOIN described c ON j.eavs_row_id = c.eavs_row_id AND j.questions = c.questions
