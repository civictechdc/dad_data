-- The comments that election offices wrote into the federal survey, each next to the office's numbers that it is
-- about. `survey_comment_topics` says which numbers belong to which questions, since the numbering changes over the years.
-- The comments are always on the right of a join. On the left, DocSpec gathers them in memory again at each join, and
-- their size multiplies until the build runs out.
WITH topics AS (
  SELECT *, '^(' || replace(replace(numbers, '*', '.*'), ';', '|') || ')$' AS pattern FROM survey_comment_topics
), moved AS (
  -- Comments that are on the wrong row in the file for that year too. `survey_changed_words` says whose they are.
  -- Keep only non-empty, unambiguous one-to-one moves so no source row maps to two owners and no two source rows
  -- land on the same destination (Year, survey_code, questions).
  SELECT "Year", survey_code, questions, own_code
  FROM (
    SELECT "Year", survey_code, questions, own_code,
           count(*) OVER (PARTITION BY "Year", own_code, questions) AS moved_to_same_office
    FROM (
      SELECT c."Year", c.survey_code, c.questions, min(w.own_code) AS own_code
      FROM (
        SELECT t.questions, m."Year", lpad(split_part(m.eavs_row_id, '|', 3), 10, '0') AS own_code,
               lpad(split_part(m.filed_on, '|', 3), 10, '0') AS filed_code,
               regexp_replace(upper(m.words), '[^A-Z0-9]', '', 'g') AS letters
        FROM survey_changed_words m
        JOIN topics t ON m."Year" BETWEEN t.first_year AND t.last_year
          AND t.comments <> '' AND m.question = t.comments
        WHERE m.words IS NOT NULL AND m.filed_on IS NOT NULL
          AND regexp_replace(upper(m.words), '[^A-Z0-9]', '', 'g') <> ''
      ) w
      JOIN survey_comments c ON c."Year" = w."Year" AND c.survey_code = w.filed_code AND c.questions = w.questions
        AND regexp_replace(upper(c.comment), '[^A-Z0-9]', '', 'g') = w.letters
      LEFT JOIN (SELECT "Year", survey_code, questions FROM survey_comments) own
        ON own."Year" = w."Year" AND own.survey_code = w.own_code AND own.questions = w.questions
      WHERE own.survey_code IS NULL
      GROUP BY c."Year", c.survey_code, c.questions
      HAVING count(DISTINCT w.own_code) = 1
    ) one_owner
  ) one_to_one
  WHERE moved_to_same_office = 1
), written AS (
  SELECT c."Year", coalesce(m.own_code, c.survey_code) AS survey_code, c.questions, CASE WHEN m.own_code IS NULL THEN c.office_name END AS office_name, c.comment
  FROM moved m RIGHT JOIN survey_comments c ON m."Year" = c."Year" AND m.survey_code = c.survey_code AND m.questions = c.questions
), places AS (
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
  SELECT "Year", survey_code, coalesce(max(office_name), 'Office ' || survey_code) AS office_name FROM written GROUP BY "Year", survey_code
), comments AS (
  SELECT c."Year", c.survey_code, c.questions, coalesce(c.office_name, n.office_name) AS office_name, c.comment, s."State_Abbr",
         CASE WHEN s."State_Abbr" = 'WI' AND c."Year" = 2010 THEN upper(replace(c.office_name, ' COUNTY', ''))
              WHEN s."State_Abbr" = 'WI' AND c."Year" = 2014 THEN right(c.survey_code, 5) ELSE c.survey_code END AS place_key
  -- Wisconsin's towns have codes that start with 00000 in some years.
  FROM dim_state s JOIN (
    names n JOIN written c ON n."Year" = c."Year" AND n.survey_code = c.survey_code
  ) ON s.state_fips = CASE WHEN c.survey_code LIKE '00000%' THEN '55' ELSE left(c.survey_code, 2) END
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
