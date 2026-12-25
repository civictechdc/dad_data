-- Totals that don't equal their parts, where the state's differences cancel out. That happens when some
-- places have each other's number for the total or for one part: the state's sum stays right.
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
added AS (
  SELECT total.eavs_row_id, totals.total, totals.parts, total.number, sum(part.number) AS parts_added
  FROM survey_numbers total
  JOIN totals ON totals.total = total.question
  JOIN survey_numbers part ON part.eavs_row_id = total.eavs_row_id AND regexp_like(part.question, totals.parts)
  GROUP BY total.eavs_row_id, totals.total, totals.parts, total.number
),
compared AS (
  SELECT added.*, split_part(eavs_row_id, '|', 1) AS filed_year, split_part(eavs_row_id, '|', 2) AS state_code,
    number - parts_added AS difference
  FROM added
),
states AS (
  SELECT filed_year, state_code, total, parts,
    count(*) AS offices, count(CASE WHEN difference <> 0 THEN 1 END) AS offices_off, sum(difference) AS net_difference,
    max(abs(difference)) AS largest_difference
  FROM compared
  GROUP BY filed_year, state_code, total, parts
)
SELECT compared.eavs_row_id, compared.total, compared.parts,
  CAST(compared.filed_year AS BIGINT) AS "Year", compared.state_code AS "State_Abbr",
  split_part(compared.eavs_row_id, '|', 4) AS office_name,
  compared.number, compared.parts_added, states.largest_difference,
  EXISTS (
    SELECT 1 FROM survey_answers answer
    WHERE answer.rule = concat('totals_keep_their_parts.', compared.total) AND answer."State_Abbr" = compared.state_code
      AND answer.years = compared.filed_year
  ) AS answered
FROM compared
JOIN states ON states.filed_year = compared.filed_year AND states.state_code = compared.state_code
  AND states.total = compared.total AND states.parts = compared.parts
WHERE compared.difference <> 0 AND states.offices_off >= 2 AND states.net_difference = 0
