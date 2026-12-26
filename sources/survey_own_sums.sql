-- Totals that don't fit the parts the same office gives, in states where nearly every other office adds up.
-- A part that the office left blank can explain a total above the others: `part_is_blank` says so.
-- Many offices file the voters of all-mail elections as mail voters too. There the sum may leave them out.
WITH totals AS (
  SELECT * FROM (VALUES
    ('regist_tot', '^regist_(actv|inctv)$'),
    ('reg_tot', '^reg_(valid|prereg|dup|updt|rej|injurischng|outjurischng|oth[123])$'),
    ('reg_tot', '^regtot_'),
    ('reg_valid', '^regnew_'),
    ('reg_dup', '^regdup_'),
    ('reg_rej', '^regrej_'),
    ('confnotc_tot', '^confnotc_(nochange|update|invalid|udeliv|unret|oth[123])$'),
    ('remov_tot', '^remov_(moved|death|convic|novote|incomp|voterreq|duplicate|oth[123])$'),
    ('turnout_tot', '^turnout_(ed|uocava|mail|prov|ev|allmail|oth)$'),
    ('mail_rej_tot', '^mail_rej_(late|no|un|miss|mult|death|oth|inelig)'),
    ('prov_rej_tot', '^prov_rej_(no|wrong|id|incomplete|miss|already|oth)'),
    ('trans_tot', '^trans_(us|oc|oth)$'),
    ('retrn_tot', '^retrn_(us|oc|oth)$'),
    ('count_tot', '^count_(us|oc|oth)$'),
    ('trans_tot', '^trans_(mail|email|fax|online|oth)_tot$'),
    ('retrn_tot', '^retrn_(mail|email|fax|online|oth)_tot$'),
    ('count_tot', '^count_(mail|email|fax|online|oth)_tot$')
  ) AS list (total, parts)
),
questions AS (
  SELECT totals.total, totals.parts, asked.question
  FROM (SELECT DISTINCT question FROM survey_numbers) AS asked JOIN totals ON regexp_like(asked.question, totals.parts)
),
added AS (
  SELECT total.eavs_row_id, split_part(total.eavs_row_id, '|', 1) AS "Year", split_part(total.eavs_row_id, '|', 2) AS "State_Abbr",
    questions.total, questions.parts, total.number, count(*) AS parts_given,
    CASE WHEN abs(total.number - sum(CASE WHEN part.question <> 'turnout_allmail' THEN part.number ELSE 0 END)) < abs(total.number - sum(part.number))
      THEN sum(CASE WHEN part.question <> 'turnout_allmail' THEN part.number ELSE 0 END) ELSE sum(part.number) END AS parts_added
  FROM questions JOIN survey_numbers part ON part.question = questions.question
  JOIN survey_numbers total ON total.eavs_row_id = part.eavs_row_id AND total.question = questions.total
  GROUP BY total.eavs_row_id, questions.total, questions.parts, total.number
),
-- The state gives a part where at least one in ten offices has a number above 0.
offices AS (
  SELECT "Year", "State_Abbr", total, parts, count(*) AS offices, count(CASE WHEN number = parts_added THEN 1 END) AS offices_that_fit
  FROM added WHERE number > 0 GROUP BY "Year", "State_Abbr", total, parts
),
given AS (
  SELECT added."Year", added."State_Abbr", added.total, added.parts, part.question, count(CASE WHEN part.number > 0 THEN 1 END) AS offices
  FROM added JOIN questions ON questions.total = added.total AND questions.parts = added.parts
  JOIN survey_numbers part ON part.eavs_row_id = added.eavs_row_id AND part.question = questions.question
  GROUP BY added."Year", added."State_Abbr", added.total, added.parts, part.question
),
off AS (
  SELECT added.*, offices.offices, offices.offices_that_fit
  FROM added JOIN offices ON offices."Year" = added."Year" AND offices."State_Abbr" = added."State_Abbr" AND offices.total = added.total AND offices.parts = added.parts
  WHERE offices.offices >= 8 AND 5 * offices.offices_that_fit >= 4 * offices.offices
    AND abs(added.number - added.parts_added) >= 20 AND 10 * abs(added.number - added.parts_added) >= greatest(added.number, added.parts_added)
),
blank AS (
  SELECT off.eavs_row_id, off.parts, count(*) AS parts_blank
  FROM off JOIN questions ON questions.total = off.total AND questions.parts = off.parts
  LEFT JOIN given ON given."Year" = off."Year" AND given."State_Abbr" = off."State_Abbr" AND given.total = off.total
    AND given.parts = off.parts AND given.question = questions.question
  LEFT JOIN survey_numbers part ON part.eavs_row_id = off.eavs_row_id AND part.question = questions.question
  -- Changes of address are most of all forms, so without them the sum says nothing.
  WHERE part.number IS NULL AND (10 * coalesce(given.offices, 0) >= off.offices OR questions.question = 'reg_injurischng')
  GROUP BY off.eavs_row_id, off.parts
),
-- Where a part is already marked as wrong, the sum says nothing.
unmarked AS (
  SELECT off.eavs_row_id, off.parts, count(*) AS parts_unmarked
  FROM off JOIN questions ON questions.total = off.total AND questions.parts = off.parts
  JOIN survey_unmarked_numbers part ON part.eavs_row_id = off.eavs_row_id AND part.question = questions.question
  GROUP BY off.eavs_row_id, off.parts
)
SELECT off.eavs_row_id, off.total, off.parts, CAST(off."Year" AS BIGINT) AS "Year", off."State_Abbr", split_part(off.eavs_row_id, '|', 4) AS office_name,
  off.number, off.parts_added, off.offices, off.offices_that_fit,
  coalesce(blank.parts_blank, 0) > 0 AND off.parts_added < off.number AS part_is_blank,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('totals_fit_their_parts.', off.total) AND answer."State_Abbr" = off."State_Abbr"
      AND answer.years = off."Year" AND answer.place_id IN ('all', code.place_id)
  ) AS answered
FROM off JOIN unmarked ON unmarked.eavs_row_id = off.eavs_row_id AND unmarked.parts = off.parts AND unmarked.parts_unmarked = off.parts_given
JOIN survey_unmarked_numbers total ON total.eavs_row_id = off.eavs_row_id AND total.question = off.total
LEFT JOIN blank ON blank.eavs_row_id = off.eavs_row_id AND blank.parts = off.parts
LEFT JOIN survey_place_codes code ON code.eavs_row_id = off.eavs_row_id
