-- Numbers that are far from the same office's other surveys, where nothing shows that they are wrong.
-- A number that is marked as inconsistent or read as no answer isn't here, and neither is one that another answer
-- of the same office contradicts, even if the lists of errors don't have it yet. `doubtful_numbers` adds those that
-- were read one by one, where we can't tell which of two answers is wrong.
-- Voters taken off the list because they died are compared with the people who died in the county. That is no proof
-- either: an office can catch up on several years at once, or file these voters under another reason.
-- A 0 is compared with the surveys right before and after it, because an office can give a 0 more than once.
-- A whole state is compared with its own other surveys, for every registered voter.
-- Mail ballots are compared with the state's own count for the county, where we have its file. The two agree within
-- about one percent in most counties. Where they don't, the state's file can be the one that is wrong.
WITH died AS (
  -- Sum the two survey-cycle endpoint years (avoiding doubling a single-year mortality spike such as 2020 COVID).
  -- The Bureau has no count by county for 2010, so 2008 and 2012 stand in.
  SELECT cur.county_fips, cur."Year", coalesce(cur.deaths + prev.deaths, 2 * cur.deaths) AS people
  FROM county_deaths cur
  LEFT JOIN county_deaths prev ON prev.county_fips = cur.county_fips AND prev."Year" = cur."Year" - 2
  UNION ALL
  SELECT county_fips, 2010, sum(deaths) FROM county_deaths WHERE "Year" IN (2008, 2012) GROUP BY county_fips HAVING count(*) = 2
), counties AS (
  -- One of several offices of a county can have few deaths, but none has more than the whole county.
  SELECT eavs_row_id, county_fips_2022, CASE WHEN "Year" >= 2022 THEN county_fips_2022 ELSE county_fips_2020 END AS county_fips,
         count(*) OVER (PARTITION BY "Year", county_fips_2022) = 1 AS is_only_office
  FROM jurisdictions
), deaths_history AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", j.canonical_geo_id AS place_id, t."Jurisdiction_Name" AS place_name,
         j.remov_death, j.remov_tot,
         lag(j.remov_death) OVER (PARTITION BY j."State_Abbr", coalesce(j.canonical_geo_id, j.eavs_row_id) ORDER BY j."Year") AS prior_remov_death
  FROM jurisdictions j
  JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
), deaths AS (
  -- `jurisdictions` holds no number that the office's other reasons for removals contradict.
  SELECT j.eavs_row_id, 'remov_death' AS question, j."Year", j."State_Abbr", j.place_id, j.place_name, j.remov_death AS number,
         'The office took ' || with_commas(j.remov_death) || ' voters off its list because they died. In the two years before, about '
           || with_commas(CAST(died.people AS BIGINT)) || ' people died '
           || CASE WHEN counties.is_only_office THEN 'there' ELSE 'in the whole county' END || ', by the Census Bureau''s estimates.'
           || CASE WHEN j.remov_death > 2 * died.people + 20 AND pd.people >= 100 AND j.prior_remov_death IS NOT NULL AND j.prior_remov_death < 0.4 * pd.people
                   THEN ' The office removed fewer than 40% of its county''s deaths in the prior cycle, so this may be a catch-up purge.'
                   ELSE '' END AS evidence
  FROM deaths_history j
  JOIN counties ON counties.eavs_row_id = j.eavs_row_id
  JOIN died ON died.county_fips = counties.county_fips AND died."Year" = j."Year"
  LEFT JOIN died pd ON pd.county_fips = counties.county_fips AND pd."Year" = j."Year" - 2
  WHERE (j.remov_death > 2 * died.people + 20 OR (counties.is_only_office AND died.people >= 100 AND 10 * j.remov_death < died.people)) AND coalesce(j.remov_tot, j.remov_death) >= j.remov_death
), mail AS (
  SELECT j.eavs_row_id, j."Year", j."State_Abbr", j.canonical_geo_id AS place_id, j.place_name, s.state_admin_mail_source AS source,
         -- The office's voters by mail and in person make up nearly all its ballots, and the state's number of mail ballots
         -- is much further from that. Then the state's file is off.
         coalesce(abs(j.mail_count - s.state_admin_mail_accepted) > 0.1 * s.state_admin_mail_accepted
           AND abs(coalesce(j.turnout_mail, 0) + coalesce(j.turnout_allmail, 0) - j.mail_count) <= 0.1 * j.mail_count
           AND 10 * abs(j.not_in_person - j.mail_count) <= j.turnout_tot
           AND 3 * abs(j.not_in_person - j.mail_count) < abs(j.not_in_person - s.state_admin_mail_accepted), false) AS state_is_off,
         unnest(make_array(
           named_struct('question', 'mail_trans_tot', 'words', 'sent', 'number', j.mail_trans_tot, 'official', s.state_admin_mail_sent),
           named_struct('question', 'mail_ret', 'words', 'that came back', 'number', j.mail_ret, 'official', s.state_admin_mail_returned),
           named_struct('question', 'mail_count', 'words', 'counted', 'number', j.mail_count, 'official', s.state_admin_mail_accepted),
           named_struct('question', 'mail_rej_tot', 'words', 'rejected', 'number', j.mail_rej_tot, 'official', s.state_admin_mail_rejected))) AS ballots
  FROM (
    SELECT j.*, t."Jurisdiction_Name" AS place_name,
           j.turnout_tot - coalesce(j.turnout_ed, 0) - coalesce(j.turnout_ev, 0) - coalesce(d.turnout_prov, 0) - coalesce(d.turnout_uocava, 0) AS not_in_person
    FROM jurisdictions j
    JOIN timeseries t ON t.eavs_row_id = j.eavs_row_id
    JOIN timeseries_details d ON d.eavs_row_id = j.eavs_row_id
  ) j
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
    JOIN (SELECT DISTINCT eavs_row_id FROM odd_numbers) listed ON listed.eavs_row_id = t.eavs_row_id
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
  JOIN (SELECT DISTINCT eavs_row_id FROM odd_numbers) listed ON listed.eavs_row_id = t.eavs_row_id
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
  SELECT j.*
  FROM odd_numbers j
  WHERE NOT EXISTS (
    SELECT 1 FROM contradicted c
    WHERE c.eavs_row_id = j.eavs_row_id AND (c.total = j.question OR regexp_like(j.question, c.parts))
  )
), outside AS (
  SELECT *, 'far_from_deaths' AS reason FROM deaths
  UNION ALL
  SELECT *, 'far_from_state_count' FROM state_counts
  UNION ALL
  SELECT *, 'active_voters_near_ballots' FROM few_active_voters
), by_rule AS (
  SELECT coalesce(d.eavs_row_id, f.eavs_row_id) AS eavs_row_id, coalesce(d.question, f.question) AS question, coalesce(d."Year", f."Year") AS "Year",
         coalesce(d."State_Abbr", f."State_Abbr") AS "State_Abbr", coalesce(d.place_id, f.place_id) AS place_id, coalesce(d.place_name, f.place_name) AS place_name,
         coalesce(d.number, f.number) AS number, f.usual_number, f.lowest_other, f.highest_other, f.other_surveys,
         coalesce(d.reason, f.reason) AS reason, concat_ws(' ', d.evidence, f.evidence) AS evidence
  FROM found f
  FULL JOIN outside d ON d.eavs_row_id = f.eavs_row_id AND d.question = f.question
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
         'state_far_from_other_surveys', evidence FROM unusual_states
)
SELECT concat_ws('|', l.level, coalesce(l.eavs_row_id, concat_ws('|', l."Year", l.place_id)), l.question) AS number_id, l.*,
       CASE l.reason
         WHEN 'far_from_state_count' THEN 'tier_2b_cross_source_divergence'
         WHEN 'far_from_deaths' THEN 'tier_2b_cross_source_divergence'
         WHEN 'checked_one_by_one' THEN 'tier_2c_human_reviewed_unresolved'
         WHEN 'active_voters_near_ballots' THEN 'tier_2a_single_source_outlier'
         WHEN 'zero_unlike_similar_offices' THEN 'tier_2a_single_source_outlier'
         WHEN 'far_from_other_surveys' THEN 'tier_2a_single_source_outlier'
         WHEN 'zero_unlike_other_surveys' THEN 'tier_2a_single_source_outlier'
         WHEN 'state_far_from_other_surveys' THEN 'tier_2a_single_source_outlier'
       END AS signal_tier,
       CASE l.reason
         WHEN 'far_from_state_count' THEN 'state_admin_mail'
         WHEN 'far_from_deaths' THEN 'census_deaths'
         WHEN 'checked_one_by_one' THEN 'manual_review'
         WHEN 'active_voters_near_ballots' THEN 'eavs_internal_ratio'
         WHEN 'zero_unlike_similar_offices' THEN 'eavs_peer_size'
         WHEN 'far_from_other_surveys' THEN 'eavs_longitudinal'
         WHEN 'zero_unlike_other_surveys' THEN 'eavs_longitudinal'
         WHEN 'state_far_from_other_surveys' THEN 'eavs_longitudinal'
       END AS corroboration_anchor,
       CASE l.reason
         WHEN 'far_from_state_count' THEN 'E2'
         WHEN 'far_from_deaths' THEN 'E3'
         WHEN 'checked_one_by_one' THEN 'E4'
         WHEN 'active_voters_near_ballots' THEN 'E5'
         WHEN 'zero_unlike_similar_offices' THEN 'E5'
         WHEN 'far_from_other_surveys' THEN 'E5'
         WHEN 'zero_unlike_other_surveys' THEN 'E5'
         WHEN 'state_far_from_other_surveys' THEN 'E5'
       END AS evidence_grade
FROM listed l
LEFT JOIN (SELECT DISTINCT level, eavs_row_id, "Year", place_id, question FROM survey_inconsistent_numbers) marked
  ON marked.level = l.level AND marked.question = l.question AND marked."Year" = l."Year"
 AND CASE WHEN l.level = 'office' THEN marked.eavs_row_id = l.eavs_row_id ELSE marked.place_id = l.place_id END
WHERE marked.question IS NULL
