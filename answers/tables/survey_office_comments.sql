-- The comments that election offices wrote into the federal survey, each next to the office's numbers that it is
-- about. `survey_comment_topics` says which numbers belong to which questions, since the numbering changes over the years.
-- The comments are always on the right of a join. On the left, DocSpec gathers them in memory again at each join, and
-- their size multiplies until the build runs out.
WITH topics AS (
  SELECT *, '^(' || replace(replace(numbers, '*', '.*'), ';', '|') || ')$' AS pattern FROM survey_comment_topics
), places AS (
  SELECT eavs_row_id, "Year", "State_Abbr", "Jurisdiction_Name", canonical_geo_id,
         CASE
           -- A few offices have no code here, only a name, such as Puerto Rico and in 2010 Wisconsin's counties.
           WHEN split_part(eavs_row_id, '|', 3) = 'NA' THEN county_key(regexp_replace("Jurisdiction_Name", ' 00$', ''))
           -- In 2014 Wisconsin's towns have only the last five digits here, and the county's before them in the comments. Not in 2012:
           -- the wards of that year have numbers of their own, and 72 of them end like another town's code.
           WHEN "State_Abbr" = 'WI' AND "Year" = 2014 THEN right(split_part(eavs_row_id, '|', 3), 5)
           ELSE lpad(split_part(eavs_row_id, '|', 3), 10, '0')
         END AS place_key
  FROM jurisdictions
  -- A place with two rows in one year has its comments on the first.
  WHERE split_part(eavs_row_id, '|', 5) = '1'
), names AS (
  SELECT "Year", survey_code, max(office_name) AS office_name FROM survey_comments GROUP BY "Year", survey_code
), offices AS (
  -- Each office that wrote a comment, with its row in the survey table: by its code, or else by its name.
  SELECT o."Year", o.survey_code, o.office_name, o."State_Abbr", coalesce(coded.eavs_row_id, named.eavs_row_id) AS eavs_row_id
  FROM (
    SELECT n.*, s."State_Abbr", CASE WHEN s."State_Abbr" = 'WI' AND n."Year" = 2014 THEN right(n.survey_code, 5) ELSE n.survey_code END AS place_key,
           county_key(regexp_replace(n.office_name, ' 00$', '')) AS name_key
    -- Wisconsin's towns have codes that start with 00000 in some years.
    FROM dim_state s JOIN names n ON s.state_fips = CASE WHEN n.survey_code LIKE '00000%' THEN '55' ELSE left(n.survey_code, 2) END
  ) o
  LEFT JOIN places coded ON coded."Year" = o."Year" AND coded."State_Abbr" = o."State_Abbr" AND coded.place_key = o.place_key
  LEFT JOIN places named ON named."Year" = o."Year" AND named."State_Abbr" = o."State_Abbr" AND named.place_key = o.name_key
), strayed AS (
  -- Comments that are on the wrong row in the file for that year too. `survey_changed_words` says whose they are. One that
  -- could be two offices', or one of two for the same office, stays where it is.
  SELECT *, split_part(eavs_row_id, '|', 2) AS "State_Abbr"
  FROM (
    SELECT c."Year", c.survey_code, c.questions, min(w.eavs_row_id) AS eavs_row_id, min(w.filed_on) AS filed_on,
           count(*) OVER (PARTITION BY min(w.eavs_row_id), c.questions) AS for_the_same_office
    FROM (
      SELECT t.questions, m."Year", m.eavs_row_id, m.filed_on, filed.survey_code, regexp_replace(upper(m.words), '[^A-Z0-9]', '', 'g') AS letters
      FROM survey_changed_words m
      JOIN topics t ON m."Year" BETWEEN t.first_year AND t.last_year AND m.question = t.comments
      JOIN offices filed ON filed.eavs_row_id = m.filed_on
      WHERE m.words IS NOT NULL
    ) w
    JOIN survey_comments c ON c."Year" = w."Year" AND c.survey_code = w.survey_code AND c.questions = w.questions
      AND regexp_replace(upper(c.comment), '[^A-Z0-9]', '', 'g') = w.letters
    WHERE w.letters <> ''
    GROUP BY c."Year", c.survey_code, c.questions
    HAVING count(DISTINCT w.eavs_row_id) = 1
  ) one_owner
  WHERE for_the_same_office = 1
), moved AS (
  -- They go to their office if it has no comment there. Where a whole list slipped, its comment there is another office's too:
  -- then they all go, but only if every one of the list can.
  SELECT "Year", survey_code, questions, eavs_row_id
  FROM (
    SELECT s.*, own.eavs_row_id IS NULL AS has_none, sum(CASE WHEN own.eavs_row_id IS NOT NULL AND gone.filed_on IS NULL THEN 1 ELSE 0 END)
             OVER (PARTITION BY s."Year", s."State_Abbr", s.questions) AS blocked
    FROM strayed s
    LEFT JOIN (SELECT DISTINCT filed_on, questions FROM strayed) gone ON gone.filed_on = s.eavs_row_id AND gone.questions = s.questions
    LEFT JOIN (
      SELECT DISTINCT o.eavs_row_id, c.questions FROM offices o JOIN (SELECT "Year", survey_code, questions FROM survey_comments) c
        ON o."Year" = c."Year" AND o.survey_code = c.survey_code
    ) own ON own.eavs_row_id = s.eavs_row_id AND own.questions = s.questions
  ) list
  WHERE has_none OR blocked = 0
), comments AS (
  SELECT c."Year", coalesce(lpad(split_part(m.eavs_row_id, '|', 3), 10, '0'), c.survey_code) AS survey_code, c.questions, o."State_Abbr",
         coalesce(m.eavs_row_id, o.eavs_row_id) AS eavs_row_id, coalesce(c.office_name, o.office_name, 'Office ' || c.survey_code) AS office_name, c.comment
  FROM offices o JOIN (
    moved m RIGHT JOIN survey_comments c ON m."Year" = c."Year" AND m.survey_code = c.survey_code AND m.questions = c.questions
  ) ON o."Year" = c."Year" AND o.survey_code = c.survey_code
), judged AS (
  SELECT eavs_row_id, question, 1 AS marked, 0 AS unanswered, 0 AS unusual FROM survey_inconsistent_numbers WHERE eavs_row_id IS NOT NULL
  UNION ALL SELECT eavs_row_id, question, 0, 1, 0 FROM survey_unanswered_numbers
  UNION ALL SELECT eavs_row_id, question, 0, 0, 1 FROM survey_unusual_numbers WHERE eavs_row_id IS NOT NULL
), topics_of_numbers AS (
  SELECT j.question, t.questions, t.first_year, t.last_year
  FROM (SELECT DISTINCT question FROM judged) j JOIN topics t ON regexp_like(j.question, t.pattern)
), judged_topics AS (
  SELECT j.eavs_row_id, t.questions, sum(j.marked) AS numbers_marked, sum(j.unanswered) AS numbers_unanswered, sum(j.unusual) AS numbers_unusual
  FROM judged j
  JOIN topics_of_numbers t ON t.question = j.question
    AND CAST(split_part(j.eavs_row_id, '|', 1) AS BIGINT) BETWEEN t.first_year AND t.last_year
  GROUP BY j.eavs_row_id, t.questions
), placed AS (
  SELECT c."Year", c.survey_code, c.questions, c."State_Abbr", c.eavs_row_id, p.canonical_geo_id AS place_id,
         coalesce(p."Jurisdiction_Name", c.office_name) AS place_name, c.comment,
         count(*) OVER (PARTITION BY c."Year", c."State_Abbr", c.questions, md5(c.comment)) AS offices_with_same_comment
  FROM places p RIGHT JOIN comments c ON p.eavs_row_id = c.eavs_row_id
), described AS (
  SELECT t.topic, t.numbers, c.* FROM topics t JOIN placed c ON t.questions = c.questions AND c."Year" BETWEEN t.first_year AND t.last_year
)
SELECT c.*, CASE WHEN c.eavs_row_id IS NOT NULL THEN coalesce(j.numbers_marked, 0) END AS numbers_marked,
       CASE WHEN c.eavs_row_id IS NOT NULL THEN coalesce(j.numbers_unanswered, 0) END AS numbers_unanswered,
       CASE WHEN c.eavs_row_id IS NOT NULL THEN coalesce(j.numbers_unusual, 0) END AS numbers_unusual
FROM judged_topics j RIGHT JOIN described c ON j.eavs_row_id = c.eavs_row_id AND j.questions = c.questions
