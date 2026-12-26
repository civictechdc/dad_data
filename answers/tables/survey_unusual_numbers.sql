-- Numbers that are far from the same office's other surveys, where nothing shows that they are wrong.
-- A number that is marked as inconsistent or read as no answer isn't here, and neither is one that another answer
-- of the same office contradicts, even if the lists of errors don't have it yet. `doubtful_numbers` adds those that
-- were read one by one, where we can't tell which of two answers is wrong.
-- Voters taken off the list because they died are compared with the people who died in the county. That is no proof
-- either: an office can catch up on several years at once, or file these voters under another reason.
-- A whole state is compared with its own other surveys, for every registered voter.
-- Mail ballots are compared with the state's own count for the county, where we have its file. The two agree within
-- about one percent in most counties. Where they don't, the state's file can be the one that is wrong.
WITH cells AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", t."FIPSCode" AS office_code, t."Jurisdiction_Name" AS place_name, j.canonical_geo_id AS place_id, j.turnout_allmail,
         unnest(make_array({each number in timeseries: named_struct('question', '$c', 'number', j.$c)})) AS cell
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
  WHERE t."FIPSCode" IS NOT NULL
), numbers AS (
  SELECT cells.*, cell['question'] AS question, cell['number'] AS number
  FROM cells
  LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
    ON marked.eavs_row_id = cells.eavs_row_id AND marked.question = cell['question']
  -- What a question about "other" kinds holds changes from one survey to the next.
  WHERE cell['number'] >= 0 AND marked.question IS NULL AND NOT regexp_like(cell['question'], '_oth[0-9]*$')
), typical AS (
  -- The state's typical office that year, so that a year with more of everything stays comparable.
  SELECT question, "State_Abbr", "Year", median(ln(number + 0.5)) AS size
  FROM numbers WHERE number > 0 GROUP BY question, "State_Abbr", "Year" HAVING count(*) >= 10
), sized AS (
  SELECT n.*, ln(n.number + 0.5) - t.size AS size
  FROM numbers n
  JOIN typical t ON t.question = n.question AND t."State_Abbr" = n."State_Abbr" AND t."Year" = n."Year"
), offices AS (
  SELECT question, "State_Abbr", office_code, count(*) AS surveys, array_sort(array_agg(size)) AS sizes, array_sort(array_agg(number)) AS counts
  FROM sized GROUP BY question, "State_Abbr", office_code HAVING count(*) >= 6
), compared AS (
  -- Only a number at either end can be far from all the others. The others are then the rest of the sorted list.
  SELECT s.*, o.surveys, o.sizes, o.counts,
         CASE WHEN s.size = o.sizes[o.surveys] AND s.number = o.counts[o.surveys] THEN 0
              WHEN s.size = o.sizes[1] AND s.number = o.counts[1] THEN 1 END AS below,
         CAST(floor(o.surveys / 2.0) AS BIGINT) AS lower_place, CAST(floor((o.surveys - 1) / 2.0) AS BIGINT) + 1 AS upper_place
  FROM sized s
  JOIN offices o ON o.question = s.question AND o."State_Abbr" = s."State_Abbr" AND o.office_code = s.office_code
), others AS (
  SELECT *,
         counts[1 + below] AS lowest_other, counts[surveys - 1 + below] AS highest_other,
         sizes[1 + below] AS smallest_size, sizes[surveys - 1 + below] AS largest_size,
         (sizes[lower_place + below] + sizes[upper_place + below]) / 2 AS usual_size,
         (counts[lower_place + below] + counts[upper_place + below]) / 2 AS usual_number
  FROM compared
), judged AS (
  SELECT *,
         coalesce(CASE below
           WHEN 0 THEN number >= 100 AND number >= 2 * (highest_other + 1) AND size - usual_size >= ln(5) AND size - largest_size >= ln(2)
           WHEN 1 THEN usual_number >= 100 AND 2 * (number + 1) <= lowest_other AND usual_size - size >= ln(5) AND smallest_size - size >= ln(2)
         END, false) AS is_far
  FROM others
), states AS (
  SELECT question, "State_Abbr", "Year", count(*) AS offices, sum(CASE WHEN is_far THEN 1 ELSE 0 END) AS far
  FROM judged GROUP BY question, "State_Abbr", "Year"
), far AS (
  SELECT j.*
  FROM judged j
  JOIN states s ON s.question = j.question AND s."State_Abbr" = j."State_Abbr" AND s."Year" = j."Year"
  -- Where three offices and a twentieth of the state jump at once, the state did something else that year, such as voting by mail.
  WHERE j.is_far AND (s.far < 3 OR 20 * s.far < s.offices)
  -- Five times off in plain numbers too, not only next to the state's typical office.
    AND (j.number >= 5 * j.usual_number OR 5 * j.number <= j.usual_number)
  -- An office that filed its voters under the question for elections by mail has few left for the other two.
    AND NOT (j.below = 1 AND j.question IN ('turnout_mail', 'turnout_ed') AND coalesce(j.turnout_allmail, 0) > 0)
), died AS (
  -- The two years before the election stand for the time since the last survey. The Bureau has no count by county for 2010, so the years around it do.
  SELECT county_fips, "Year", 2 * deaths AS people FROM county_deaths
  UNION ALL
  SELECT county_fips, 2010, sum(deaths) FROM county_deaths WHERE "Year" IN (2008, 2012) GROUP BY county_fips HAVING count(*) = 2
), counties AS (
  -- One of several offices of a county can have few deaths, but none has more than the whole county.
  SELECT eavs_row_id, county_fips_2022, CASE WHEN "Year" >= 2022 THEN county_fips_2022 ELSE county_fips_2020 END AS county_fips,
         count(*) OVER (PARTITION BY "Year", county_fips_2022) = 1 AS is_only_office
  FROM jurisdictions
), deaths AS (
  -- `jurisdictions` holds no number that the office's other reasons for removals contradict.
  SELECT j.eavs_row_id, 'remov_death' AS question, j."Year", j."State_Abbr", j.canonical_geo_id AS place_id, t."Jurisdiction_Name" AS place_name, j.remov_death AS number,
         'The office took ' || with_commas(j.remov_death) || ' voters off its list because they died. In the two years before, about '
           || with_commas(CAST(died.people AS BIGINT)) || ' people died '
           || CASE WHEN counties.is_only_office THEN 'there' ELSE 'in the whole county' END || ', by the Census Bureau''s estimates.' AS evidence
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
  JOIN counties ON counties.eavs_row_id = j.eavs_row_id
  JOIN died ON died.county_fips = counties.county_fips AND died."Year" = j."Year"
  WHERE (j.remov_death > 2 * died.people + 20 OR (counties.is_only_office AND died.people >= 100 AND 10 * j.remov_death < died.people)) AND coalesce(j.remov_tot, j.remov_death) >= j.remov_death
), mail AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", j.canonical_geo_id AS place_id, t."Jurisdiction_Name" AS place_name, s.state_admin_mail_source AS source,
         -- The office's voters by mail and in person make up all its ballots, and the state has another number of mail ballots. Then the state's file is off.
         coalesce(abs(j.mail_count - s.state_admin_mail_accepted) > 0.1 * s.state_admin_mail_accepted
           AND abs(coalesce(j.turnout_mail, 0) + coalesce(j.turnout_allmail, 0) - j.mail_count) <= 0.1 * j.mail_count
           AND abs(j.turnout_tot - coalesce(j.turnout_ed, 0) - coalesce(j.turnout_ev, 0) - coalesce(j.turnout_mail, 0) - coalesce(j.turnout_allmail, 0)) <= 0.03 * j.turnout_tot, false) AS state_is_off,
         unnest(make_array(
           named_struct('question', 'mail_trans_tot', 'words', 'sent', 'number', j.mail_trans_tot, 'official', s.state_admin_mail_sent),
           named_struct('question', 'mail_ret', 'words', 'that came back', 'number', j.mail_ret, 'official', s.state_admin_mail_returned),
           named_struct('question', 'mail_count', 'words', 'counted', 'number', j.mail_count, 'official', s.state_admin_mail_accepted),
           named_struct('question', 'mail_rej_tot', 'words', 'rejected', 'number', j.mail_rej_tot, 'official', s.state_admin_mail_rejected))) AS ballots
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
  JOIN counties ON counties.eavs_row_id = j.eavs_row_id AND counties.is_only_office
  JOIN state_mail_ballots s ON s."Year" = j."Year" AND s.county_fips_2022 = counties.county_fips_2022
), state_counts AS (
  SELECT eavs_row_id, ballots['question'] AS question, "Year", "State_Abbr", place_id, place_name, ballots['number'] AS number,
         'The office reported ' || with_commas(CAST(ballots['number'] AS BIGINT)) || ' mail ballots ' || ballots['words'] || '. '
           || CASE source
                WHEN 'ca_votecal' THEN 'California''s own vote-by-mail statistics have '
                WHEN 'nc_absentee' THEN 'North Carolina''s own file of absentee ballots has '
                WHEN 'nj_vote_by_mail' THEN 'New Jersey''s own chart of votes by mail has '
                WHEN 'pa_dos_mail' THEN 'Pennsylvania''s own mail ballot file has '
                WHEN 'ut_master' THEN 'Utah''s own ballot report has '
                WHEN 'wa_sos' THEN 'Washington''s own ballot reconciliation report has '
                ELSE 'The state''s own file has ' END
           || with_commas(CAST(ballots['official'] AS BIGINT)) || ' for the county.' AS evidence
  FROM mail
  WHERE NOT state_is_off AND ballots['number'] >= 0 AND ballots['official'] > 0 AND abs(ballots['number'] - ballots['official']) > 50
    -- Few ballots are rejected, so there a small difference is a large share.
    AND abs(ln(greatest(ballots['number'], 1) / ballots['official'])) > CASE WHEN ballots['question'] = 'mail_rej_tot' THEN ln(1.6) ELSE ln(1.1) END
), totals AS (
  -- `apart`: the parts don't overlap, so their sum can't be above the total either.
  SELECT * FROM (VALUES
    ('regist_tot', '^regist_(actv|inctv)$', true),
    ('regist_tot', '^(turnout_(tot|ed|ev|mail)|remov_tot)$', false),
    ('reg_tot', '^reg_(valid|prereg|dup|updt|rej|injurischng|outjurischng|oth[123])$', true),
    ('reg_tot', '^regtot_', true),
    ('reg_valid', '^regnew_', true),
    ('reg_dup', '^regdup_', true),
    ('reg_rej', '^regrej_', true),
    ('confnotc_tot', '^confnotc_(nochange|update|invalid|udeliv|unret|oth[123])$', true),
    ('remov_tot', '^remov_(moved|death|convic|novote|incomp|voterreq|duplicate|oth[123])$', true),
    ('fpca_tot', '^fpca_rej_tot$', false),
    ('trans_tot', '^trans_(us|oc|oth)$', true),
    ('trans_tot', '^(retrn|count|rej)_tot$', false),
    ('trans_tot', '^trans_(mail|email|fax|online|oth)_tot$', true),
    ('retrn_tot', '^retrn_(mail|email|fax|online|oth)_tot$', true),
    ('count_tot', '^count_(mail|email|fax|online|oth)_tot$', true),
    ('retrn_tot', '^retrn_(us|oc|oth)$', true),
    ('retrn_tot', '^(count|rej)_tot$', true),
    ('count_tot', '^count_(us|oc|oth)$', true),
    ('rej_tot', '^rej_(us|oc|oth)$', true),
    ('fwab_rec_tot', '^fwab_(count|rej)_tot$', true),
    ('mail_trans_tot', '^mail_(ret|undel|spoil|unret|inperprov)$', true),
    ('mail_trans_tot', '^(turnout_mail|mail_(count|rej_tot|cure_tot))$', false),
    ('mail_ret', '^mail_(count|rej_tot)$', true),
    ('mail_ret', '^(turnout_mail|mail_cure_tot|mail_ret_dropbox_tot)$', false),
    ('mail_rej_tot', '^mail_rej_(late|no|un|miss|mult|postmark|death|oth|inelig)', true),
    ('prov_tot', '^prov_(countfull|countpart|rej|oth)$', true),
    ('prov_rej', '^prov_rej_', false),
    ('turnout_tot', '^turnout_(ed|ev|mail|uocava|prov|oth)$', true),
    ('turnout_tot', '^(turnout_allmail|mail_count|prov_countfull)$', false),
    ('pollplace_tot', '^pollplace_(ed|ev)_tot$', false),
    ('pworker_tot', '^pworker_(ed|ev|new)$', false)
  ) AS list (total, parts, apart)
), filed AS (
  SELECT eavs_row_id, cell['question'] AS question, cell['number'] AS number
  FROM (
    SELECT t.eavs_row_id, unnest(make_array({each number in timeseries: named_struct('question', '$c', 'number', t.$c)},
      {each number in timeseries_details: named_struct('question', '$c', 'number', d.$c)})) AS cell
    FROM timeseries t
    JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
    JOIN (SELECT DISTINCT eavs_row_id FROM far) listed ON listed.eavs_row_id = t.eavs_row_id
  ) AS every_cell
  WHERE cell['number'] >= 0
), contradicted AS (
  -- Totals of the office that can't be right next to its parts. A sum gets some room, because offices sort their counts differently.
  SELECT whole.eavs_row_id, totals.total, totals.parts
  FROM filed whole
  JOIN totals ON totals.total = whole.question
  JOIN filed part ON part.eavs_row_id = whole.eavs_row_id AND regexp_like(part.question, totals.parts)
  GROUP BY whole.eavs_row_id, totals.total, totals.parts, totals.apart, whole.number
  HAVING max(part.number) > whole.number
    OR (totals.apart AND sum(part.number) > 1.1 * whole.number + 20)
  UNION ALL
  SELECT t.eavs_row_id, rules.total, rules.parts
  FROM timeseries t
  JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id
  JOIN (SELECT DISTINCT eavs_row_id FROM far) listed ON listed.eavs_row_id = t.eavs_row_id
  CROSS JOIN (VALUES
    ('voters_left_over', 'turnout_tot', '^turnout_'),
    ('counted_without_voters', 'mail_count', '^turnout_mail$'),
    ('mail_left_over', 'mail_ret', '^mail_(count|rej_tot)$'),
    ('mail_without_voters', 'mail_ret', '^(turnout_mail|mail_rej_tot)$'),
    ('no_polling_places', 'pollplace_tot', '^pollplace_ed_tot$')
  ) AS rules (rule, total, parts)
  WHERE CASE rules.rule
    -- Voters that no way of voting accounts for, in an office that says how they voted.
    WHEN 'voters_left_over' THEN t.turnout_ed IS NOT NULL
      AND 1.05 * (t.turnout_ed + coalesce(t.turnout_ev, 0) + coalesce(t.turnout_mail, 0) + coalesce(t.turnout_allmail, 0)
        + coalesce(d.turnout_oth, 0)
        -- Voters under these two are really voters of another kind where there are far more of them than such ballots.
        + CASE WHEN d.turnout_uocava > 2 * coalesce(t.count_tot, t.retrn_tot) + 20 THEN coalesce(t.count_tot, t.retrn_tot) ELSE coalesce(d.turnout_uocava, 0) END
        + CASE WHEN d.turnout_prov > 2 * t.prov_tot + 20 THEN t.prov_tot ELSE coalesce(d.turnout_prov, 0) END) + 20 < t.turnout_tot
    -- More mail ballots counted than voters by mail.
    WHEN 'counted_without_voters' THEN coalesce(t.turnout_mail, t.turnout_allmail) IS NOT NULL
      AND t.mail_count > 1.1 * (coalesce(t.turnout_mail, 0) + coalesce(t.turnout_allmail, 0)) + 20
    -- Fewer than half of the mail ballots that came back were counted or rejected.
    WHEN 'mail_left_over' THEN 2 * (t.mail_count + coalesce(t.mail_rej_tot, 0)) < t.mail_ret
    -- The same with voters by mail, unless the office filed some under the question for elections by mail.
    WHEN 'mail_without_voters' THEN coalesce(t.turnout_allmail, 0) = 0 AND 2 * (t.turnout_mail + coalesce(t.mail_rej_tot, 0)) < t.mail_ret
    -- No polling places in an office with voters, or fewer than half of its own total.
    WHEN 'no_polling_places' THEN (least(t.pollplace_ed_tot, t.pollplace_tot) = 0 AND greatest(t.regist_tot, t.turnout_tot) > 0)
      OR 2 * t.pollplace_ed_tot < t.pollplace_tot
  END
), found AS (
  SELECT j.eavs_row_id, j.question, j."Year", j."State_Abbr", j.place_id, j.place_name, j.number, j.usual_number, j.lowest_other, j.highest_other,
         j.surveys - 1 AS other_surveys,
         'The office''s ' || CAST(j.surveys - 1 AS VARCHAR) || ' other surveys with a usable number have ' || with_commas(j.lowest_other)
           || CASE WHEN j.lowest_other = j.highest_other THEN '' ELSE ' to ' || with_commas(j.highest_other) END || '.' AS evidence
  FROM far j
  WHERE NOT EXISTS (
    SELECT 1 FROM contradicted c
    WHERE c.eavs_row_id = j.eavs_row_id AND (c.total = j.question OR regexp_like(j.question, c.parts))
  )
), outside AS (
  SELECT *, 'far_from_deaths' AS reason FROM deaths
  UNION ALL
  SELECT *, 'far_from_state_count' FROM state_counts
), by_rule AS (
  SELECT coalesce(d.eavs_row_id, f.eavs_row_id) AS eavs_row_id, coalesce(d.question, f.question) AS question, coalesce(d."Year", f."Year") AS "Year",
         coalesce(d."State_Abbr", f."State_Abbr") AS "State_Abbr", coalesce(d.place_id, f.place_id) AS place_id, coalesce(d.place_name, f.place_name) AS place_name,
         coalesce(d.number, f.number) AS number, f.usual_number, f.lowest_other, f.highest_other, f.other_surveys,
         coalesce(d.reason, 'far_from_other_surveys') AS reason, concat_ws(' ', d.evidence, f.evidence) AS evidence
  FROM found f
  FULL JOIN outside d ON d.eavs_row_id = f.eavs_row_id AND d.question = f.question
), state_cells AS (
  -- Every question, next to the registered voters of the offices that answered it.
  SELECT eavs_row_id, "Year", "State_Abbr", regist_tot AS voters, unnest(make_array({each number in timeseries: named_struct('question', '$c', 'number', $c)})) AS cell
  FROM timeseries WHERE regist_tot > 0
  UNION ALL
  SELECT t.eavs_row_id, t."Year", t."State_Abbr", t.regist_tot, unnest(make_array({each number in timeseries_details: named_struct('question', '$c', 'number', d.$c)}))
  FROM timeseries t JOIN timeseries_details d ON d.eavs_row_id = t.eavs_row_id WHERE t.regist_tot > 0
), state_sums AS (
  SELECT cell['question'] AS question, c."State_Abbr", c."Year", sum(cell['number']) AS number, max(cell['number']) AS largest,
         sum(cell['number']) / sum(c.voters) AS share, sum(c.voters) AS voters, max(whole.voters) AS state_voters
  FROM state_cells c
  JOIN (SELECT "State_Abbr", "Year", sum(regist_tot) AS voters FROM timeseries WHERE regist_tot > 0 GROUP BY "State_Abbr", "Year") whole
    ON whole."State_Abbr" = c."State_Abbr" AND whole."Year" = c."Year"
  LEFT JOIN (SELECT DISTINCT eavs_row_id, question FROM survey_inconsistent_numbers WHERE level = 'office') marked
    ON marked.eavs_row_id = c.eavs_row_id AND marked.question = cell['question']
  WHERE cell['number'] >= 0 AND marked.question IS NULL
    -- What "other" kinds and the models of a machine stand for changes from one survey to the next. How people vote changes with the law.
    AND NOT regexp_like(cell['question'], '_oth[0-9]*(_|$)|_count[123]$|^vrs_|^turnout_(ed|ev|mail|allmail)$')
  GROUP BY cell['question'], c."State_Abbr", c."Year"
  -- The rest says nothing about the state where the offices with a usable number have fewer than half of its voters.
  HAVING sum(cell['number']) > 0 AND 2 * sum(c.voters) >= max(whole.voters)
), state_compared AS (
  SELECT one.question, one."State_Abbr", one."Year", one.number, one.share, one.voters, one.state_voters, count(*) AS other_surveys, min(other.share) AS lowest,
         max(other.share) AS highest, median(other.share) AS usual, min(other."Year") AS first_year
  FROM state_sums one
  JOIN state_sums other ON other.question = one.question AND other."State_Abbr" = one."State_Abbr" AND other."Year" <> one."Year"
  WHERE one.question IN (SELECT question FROM state_sums GROUP BY question HAVING max(largest) > 5)
  GROUP BY one.question, one."State_Abbr", one."Year", one.number, one.share, one.voters, one.state_voters HAVING count(*) >= 3
), mail_voters AS (
  SELECT one."State_Abbr", one."Year", one.share, median(other.share) AS usual
  FROM (SELECT "State_Abbr", "Year", sum(coalesce(turnout_mail, 0) + coalesce(turnout_allmail, 0)) / sum(turnout_tot) AS share FROM timeseries WHERE turnout_tot > 0 GROUP BY "State_Abbr", "Year") one
  JOIN (SELECT "State_Abbr", "Year", sum(coalesce(turnout_mail, 0) + coalesce(turnout_allmail, 0)) / sum(turnout_tot) AS share FROM timeseries WHERE turnout_tot > 0 GROUP BY "State_Abbr", "Year") other
    ON other."State_Abbr" = one."State_Abbr" AND other."Year" <> one."Year"
  GROUP BY one."State_Abbr", one."Year", one.share
), state_rates AS (
  -- For every 100,000 voters, or for every million where a rate would come out near 0.
  SELECT s.*, CASE WHEN least(share, lowest) < 0.00005 THEN 1000000 ELSE 100000 END AS per FROM state_compared s
), whole_states AS (
  -- The rule for one office trusts what a whole state does at once. Most mistakes in the survey are a whole state's, so this one looks at the states.
  SELECT s.question, s."Year", s."State_Abbr", s.number,
         CASE WHEN s.voters < s.state_voters THEN 'The offices with a usable number, which have ' || CAST(floor(100 * s.voters / s.state_voters) AS INT) || ' percent of the state''s registered voters, together gave '
              ELSE 'The state''s offices together gave ' END || with_commas(CAST(s.number AS BIGINT)) || ', which is '
           || CASE WHEN s.per * s.share < 1 THEN 'fewer than 1' ELSE with_commas(CAST(round(s.per * s.share) AS BIGINT)) END
           || ' for every ' || with_commas(s.per) || CASE WHEN s.voters < s.state_voters THEN ' of their' ELSE '' END || ' registered voters. In its ' || CAST(s.other_surveys AS VARCHAR) || ' other surveys with a usable number it was '
           || CASE WHEN s.per * s.lowest < 1 THEN 'fewer than 1' ELSE with_commas(CAST(round(s.per * s.lowest) AS BIGINT)) END
           || CASE WHEN round(s.per * s.lowest) = ceil(s.per * s.highest) THEN '' ELSE ' to ' || with_commas(CAST(ceil(s.per * s.highest) AS BIGINT)) END
           || '. A new law or a new way to count can explain that, and so can a mistake in the whole state.' AS evidence
  FROM state_rates s
  LEFT JOIN doubtful_numbers known ON known.eavs_row_id IS NULL AND known.question = s.question AND known."State_Abbr" = s."State_Abbr" AND CAST(known."Year" AS BIGINT) = s."Year"
  WHERE known.question IS NULL AND greatest(s.usual * s.voters, s.number) >= 200
    -- A question that a state had just begun to answer starts low.
    AND (s.share > 5 * s.highest OR (5 * s.share < s.lowest AND 1000000 * s.lowest >= 1 AND s."Year" > s.first_year))
    -- In 2020 far more people voted by mail nearly everywhere.
    AND NOT (s."Year" = 2020 AND s.question LIKE 'mail_%')
    -- Voters by mail are counted a second time in another section. Where that went up as well, more people did vote by mail.
    AND NOT (s.share > s.highest AND s.question IN ('mail_trans_tot', 'mail_ret', 'mail_count', 'mail_unret') AND EXISTS (
      SELECT 1 FROM mail_voters v WHERE v."State_Abbr" = s."State_Abbr" AND v."Year" = s."Year" AND v.share > 3 * v.usual))
), checked AS (
  -- Numbers that a person or an AI model read one by one, and couldn't settle. A line without an office is a state's total.
  SELECT CASE WHEN d.eavs_row_id IS NULL THEN 'state' ELSE 'office' END AS level, d.eavs_row_id, d.question,
         coalesce(j."Year", CAST(d."Year" AS BIGINT)) AS "Year", d."State_Abbr",
         CASE WHEN d.eavs_row_id IS NULL THEN d."State_Abbr" ELSE j.canonical_geo_id END AS place_id,
         t."Jurisdiction_Name" AS place_name, CAST(d.number AS DOUBLE) AS number, d.unusual
  FROM doubtful_numbers d
  LEFT JOIN jurisdictions j ON j.eavs_row_id = d.eavs_row_id
  LEFT JOIN timeseries t ON t.eavs_row_id = d.eavs_row_id
), listed AS (
  SELECT coalesce(c.level, 'office') AS level, coalesce(c.eavs_row_id, f.eavs_row_id) AS eavs_row_id, coalesce(c.question, f.question) AS question,
         coalesce(c."Year", f."Year") AS "Year", coalesce(c."State_Abbr", f."State_Abbr") AS "State_Abbr", coalesce(c.place_id, f.place_id) AS place_id,
         coalesce(c.place_name, f.place_name) AS place_name, coalesce(c.number, f.number) AS number,
         f.usual_number, f.lowest_other, f.highest_other, f.other_surveys,
         CASE WHEN c.question IS NULL THEN f.reason ELSE 'checked_one_by_one' END AS reason,
         coalesce(c.unusual, f.evidence) AS evidence
  FROM by_rule f
  FULL JOIN checked c ON c.eavs_row_id = f.eavs_row_id AND c.question = f.question
  UNION ALL
  SELECT 'state', NULL, question, "Year", "State_Abbr", "State_Abbr" AS place_id, NULL AS place_name, number, NULL AS usual_number, NULL AS lowest_other, NULL AS highest_other, NULL AS other_surveys,
         'state_far_from_other_surveys', evidence FROM whole_states
)
SELECT concat_ws('|', l.level, coalesce(l.eavs_row_id, concat_ws('|', l."Year", l.place_id)), l.question) AS number_id, l.*
FROM listed l
LEFT JOIN (SELECT DISTINCT level, eavs_row_id, "Year", place_id, question FROM survey_inconsistent_numbers) marked
  ON marked.level = l.level AND marked.question = l.question AND marked."Year" = l."Year"
 AND CASE WHEN l.level = 'office' THEN marked.eavs_row_id = l.eavs_row_id ELSE marked.place_id = l.place_id END
WHERE marked.question IS NULL
