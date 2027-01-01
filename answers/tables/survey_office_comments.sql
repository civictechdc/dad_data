-- The comments that election offices wrote into the federal survey, each next to the office's numbers that it is
-- about. `survey_comment_topics` says which numbers belong to which questions, since the numbering changes over the years.
-- The comments are always on the right of a join. On the left, DocSpec gathers them in memory again at each join, and
-- their size multiplies until the build runs out.
-- Older extracts can still contain a bare missing-value token. Exclude it before
-- resolving ownership so it cannot block the move of a substantive comment.
WITH RECURSIVE valid_comments AS (
  SELECT * FROM survey_comments WHERE NOT regexp_like(comment, '^\s*null\s*$', 'i')
), topics AS (
  SELECT *, '^(' || replace(replace(numbers, '*', '.*'), ';', '|') || ')$' AS pattern FROM survey_comment_topics
), places AS (
  SELECT eavs_row_id, "Year", "State_Abbr", "Jurisdiction_Name", canonical_geo_id, county_fips_2022,
         upper(trim(split_part("Jurisdiction_Name", ' - ', 1))) AS town_part,
         CASE
           -- A few offices have no code here, only a name, such as Puerto Rico and in 2010 Wisconsin's counties.
           WHEN split_part(eavs_row_id, '|', 3) = 'NA' THEN county_key(regexp_replace("Jurisdiction_Name", ' 00$', ''))
           -- In 2014 Wisconsin's towns have only the last five digits here, and the county's before them in the comments. Not in 2012: the
           -- wards of that year have numbers of their own, and 72 of them end like another town's code.
           WHEN "State_Abbr" = 'WI' AND "Year" = 2014 THEN right(split_part(eavs_row_id, '|', 3), 5)
           ELSE lpad(split_part(eavs_row_id, '|', 3), 10, '0')
         END AS place_key
  FROM jurisdictions
  -- A place with two rows in one year has its comments on the first.
  WHERE split_part(eavs_row_id, '|', 5) = '1'
), wi_2012_places AS (
  -- In 2012 Wisconsin comments are keyed by 10-digit ward codes while the survey table holds whole towns.
  -- Match each ward to its unique parent town via (county_fips_2022, town_part), or unique multi-county town_part,
  -- avoiding the 72 colliding 5-digit ward-code suffixes.
  SELECT eavs_row_id, county_fips_2022, town_part,
         count(*) OVER (PARTITION BY county_fips_2022, town_part) AS cc_cnt,
         count(*) OVER (PARTITION BY town_part) AS nm_cnt
  FROM places
  WHERE "Year" = 2012 AND "State_Abbr" = 'WI' AND town_part <> ''
), wi_2012_county AS (
  SELECT eavs_row_id, county_fips_2022, town_part
  FROM wi_2012_places
  WHERE county_fips_2022 IS NOT NULL AND cc_cnt = 1
), wi_2012_multi AS (
  SELECT eavs_row_id, town_part
  FROM wi_2012_places
  WHERE county_fips_2022 IS NULL AND nm_cnt = 1
), named_places AS (
  -- Only unique non-empty NA-coded place names may match an office that lacks a coded row.
  SELECT eavs_row_id, "Year", "State_Abbr", place_key
  FROM (
    SELECT eavs_row_id, "Year", "State_Abbr", place_key,
           count(*) OVER (PARTITION BY "Year", "State_Abbr", place_key) AS same_name
    FROM places
    WHERE split_part(eavs_row_id, '|', 3) = 'NA' AND place_key <> ''
  ) n
  WHERE same_name = 1
), names AS (
  SELECT "Year", survey_code, max(office_name) AS office_name FROM valid_comments GROUP BY "Year", survey_code
), offices AS (
  -- Each office that wrote a comment, with its row in the survey table: by its code, or (for 2012 WI wards)
  -- by unique parent town name, or else by its unique NA name.
  SELECT o."Year", o.survey_code, o.office_name, o."State_Abbr",
         CASE WHEN coded.eavs_row_id IS NOT NULL THEN coded.eavs_row_id
              WHEN wi_c.eavs_row_id IS NOT NULL THEN wi_c.eavs_row_id
              WHEN wi_m.eavs_row_id IS NOT NULL THEN wi_m.eavs_row_id
              WHEN o.name_key <> '' THEN named.eavs_row_id END AS eavs_row_id
  FROM (
    SELECT n.*, s."State_Abbr",
           CASE WHEN s."State_Abbr" = 'WI' AND n."Year" = 2014 THEN right(n.survey_code, 5) ELSE n.survey_code END AS place_key,
           CASE WHEN n.survey_code LIKE '00000%' THEN '55' || substr(n.survey_code, 6, 3) ELSE left(n.survey_code, 5) END AS county_key_5,
           upper(trim(split_part(coalesce(n.office_name, ''), ' - ', 1))) AS town_part,
           county_key(regexp_replace(n.office_name, ' 00$', '')) AS name_key
    -- Wisconsin's towns have codes that start with 00000 in some years.
    FROM dim_state s JOIN names n ON s.state_fips = CASE WHEN n.survey_code LIKE '00000%' THEN '55' ELSE left(n.survey_code, 2) END
  ) o
  LEFT JOIN places coded ON coded."Year" = o."Year" AND coded."State_Abbr" = o."State_Abbr" AND coded.place_key = o.place_key
    AND split_part(coded.eavs_row_id, '|', 3) <> 'NA'
    AND NOT (o."Year" = 2012 AND o."State_Abbr" = 'WI')
  LEFT JOIN wi_2012_county wi_c ON o."Year" = 2012 AND o."State_Abbr" = 'WI'
    AND wi_c.county_fips_2022 = o.county_key_5 AND wi_c.town_part = o.town_part
    AND coded.eavs_row_id IS NULL
  LEFT JOIN wi_2012_multi wi_m ON o."Year" = 2012 AND o."State_Abbr" = 'WI'
    AND wi_m.town_part = o.town_part
    AND coded.eavs_row_id IS NULL AND wi_c.eavs_row_id IS NULL
  LEFT JOIN named_places named ON named."Year" = o."Year" AND named."State_Abbr" = o."State_Abbr" AND named.place_key = o.name_key
    AND coded.eavs_row_id IS NULL AND wi_c.eavs_row_id IS NULL AND wi_m.eavs_row_id IS NULL AND o.name_key <> ''
), strayed AS (
  -- Comments that are on the wrong row in the file for that year too. `survey_changed_words` says whose they are.
  -- Keep only non-empty, unambiguous one-to-one moves so no source row maps to two owners and no two source rows
  -- land on the same destination (Year, own_code, questions).
  SELECT "Year", survey_code, questions, eavs_row_id, own_code, own_office_name
  FROM (
    SELECT "Year", survey_code, questions, eavs_row_id, own_code, own_office_name,
           count(*) OVER (PARTITION BY "Year", own_code, questions) AS moved_to_same_office
    FROM (
      SELECT c."Year", c.survey_code, c.questions,
             min(w.eavs_row_id) AS eavs_row_id, min(w.own_code) AS own_code, min(w.own_office_name) AS own_office_name
      FROM (
        SELECT t.questions, m."Year", m.eavs_row_id,
               CASE
                 WHEN split_part(m.eavs_row_id, '|', 3) <> 'NA' THEN lpad(split_part(m.eavs_row_id, '|', 3), 10, '0')
                 ELSE dst.survey_code
               END AS own_code,
               dst.office_name AS own_office_name,
               filed.survey_code AS filed_code,
               survey_comment_key(m.words) AS letters
        FROM survey_changed_words m
        JOIN topics t ON m."Year" BETWEEN t.first_year AND t.last_year
          AND t.comments <> '' AND m.question = t.comments
        JOIN offices filed ON filed.eavs_row_id = m.filed_on
        LEFT JOIN offices dst ON dst.eavs_row_id = m.eavs_row_id
        WHERE m.words IS NOT NULL AND m.filed_on IS NOT NULL
      ) w
      JOIN valid_comments c ON c."Year" = w."Year" AND c.survey_code = w.filed_code AND c.questions = w.questions
        AND survey_comment_key(c.comment) = w.letters
      WHERE w.own_code IS NOT NULL AND w.own_code <> c.survey_code
      GROUP BY c."Year", c.survey_code, c.questions
      HAVING count(DISTINCT w.own_code) = 1 AND count(DISTINCT w.eavs_row_id) = 1
    ) one_owner
  ) one_to_one
  WHERE moved_to_same_office = 1
), blocked AS (
  -- An edge whose destination holds a comment that is not moving away blocks that edge, and recursively blocks
  -- every edge feeding into it. Because `strayed` is 1-to-1 and terminals have out-degree 0, recursion always ends.
  SELECT s."Year", s.survey_code, s.questions
  FROM strayed s
  LEFT JOIN strayed onward ON onward."Year" = s."Year" AND onward.survey_code = s.own_code AND onward.questions = s.questions
  JOIN (SELECT "Year", survey_code, questions FROM valid_comments) own
    ON own."Year" = s."Year" AND own.survey_code = s.own_code AND own.questions = s.questions
  WHERE onward.survey_code IS NULL
  UNION ALL
  SELECT s."Year", s.survey_code, s.questions
  FROM blocked b
  JOIN strayed s ON s."Year" = b."Year" AND s.own_code = b.survey_code AND s.questions = b.questions
), moved AS (
  SELECT s."Year", s.survey_code, s.questions, s.eavs_row_id, s.own_code, s.own_office_name
  FROM strayed s
  LEFT JOIN blocked b ON b."Year" = s."Year" AND b.survey_code = s.survey_code AND b.questions = s.questions
  WHERE b.survey_code IS NULL
), comments AS (
  SELECT c."Year", coalesce(m.own_code, c.survey_code) AS survey_code, c.questions, o."State_Abbr",
         coalesce(m.eavs_row_id, o.eavs_row_id) AS eavs_row_id,
         CASE WHEN m.own_code IS NULL THEN coalesce(c.office_name, o.office_name, 'Office ' || c.survey_code)
              ELSE coalesce(m.own_office_name, 'Office ' || m.own_code) END AS office_name,
         c.comment
  FROM offices o JOIN (
    moved m RIGHT JOIN valid_comments c ON m."Year" = c."Year" AND m.survey_code = c.survey_code AND m.questions = c.questions
  ) ON o."Year" = c."Year" AND o.survey_code = c.survey_code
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
  SELECT c."Year", c.survey_code, c.questions, c."State_Abbr", c.eavs_row_id, p.canonical_geo_id AS place_id,
         coalesce(p."Jurisdiction_Name", c.office_name) AS place_name, c.comment,
         count(*) OVER (PARTITION BY c."Year", c."State_Abbr", c.questions, md5(c.comment)) AS offices_with_same_comment
  FROM places p RIGHT JOIN comments c ON p.eavs_row_id = c.eavs_row_id
), described AS (
  SELECT t.topic, t.numbers, c.* FROM topics t JOIN placed c ON t.questions = c.questions AND c."Year" BETWEEN t.first_year AND t.last_year
)
SELECT c.*, CASE WHEN c.eavs_row_id IS NOT NULL THEN coalesce(j.numbers_marked, 0) END AS numbers_marked,
       CASE WHEN c.eavs_row_id IS NOT NULL THEN coalesce(j.numbers_unanswered, 0) END AS numbers_unanswered
FROM judged_topics j RIGHT JOIN described c ON j.eavs_row_id = c.eavs_row_id AND j.questions = c.questions
