-- One row per office (or atomically-aggregated intra-county `local_swaps` pair) and rate: the two counts behind it.
-- `since` is the first year of the question. A share can't be over 1. A ratio can.
-- `is_unsure` marks a share where an office's (or combined swap pair's) own counts contradict each other
-- (mail conservation, mail_cure_rej > mail_rej_tot, rejection reasons > mail_rej_tot, or confirmation-notice outcomes > confnotc_tot).
WITH units AS (
  SELECT "Year", "State_Abbr", county_fips_2022, voters, CAST(1 AS BIGINT) AS unit_offices,
         registration_error, blanked,
         mail_trans_tot, mail_ret, mail_count, mail_rej_tot, turnout_mail,
         mail_cure_count, mail_cure_tot, mail_cure_rej,
         mail_rej_late, mail_rej_novotersign, mail_rej_nomatchsign,
         remov_tot, remov_novote, regist_tot, regist_actv,
         confnotc_tot, confnotc_unret, confnotc_udeliv, confnotc_update, confnotc_nochange, confnotc_invalid,
         mail_ret_dropbox_tot, pworker_new, pworker_tot, dropbox_tot
  FROM county_unmarked_rows
  WHERE local_swap_id IS NULL
  UNION ALL
  -- Aggregate verified intra-county `local_swaps` pairs atomically before office-level conservation
  -- and pairwise checks so half a swapped pair is never dropped while keeping the other half.
  SELECT "Year", "State_Abbr", county_fips_2022, sum(voters) AS voters, count(*) AS unit_offices,
         bool_or(registration_error) AS registration_error,
         make_array(
           CASE WHEN bool_or(array_has(blanked, 'mail_ret')) THEN 'mail_ret' END,
           CASE WHEN bool_or(array_has(blanked, 'mail_trans_tot')) THEN 'mail_trans_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'mail_rej_tot')) THEN 'mail_rej_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'mail_cure_count')) THEN 'mail_cure_count' END,
           CASE WHEN bool_or(array_has(blanked, 'mail_cure_tot')) THEN 'mail_cure_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'mail_cure_rej')) THEN 'mail_cure_rej' END,
           CASE WHEN bool_or(array_has(blanked, 'remov_tot')) THEN 'remov_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'regist_tot')) THEN 'regist_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'remov_novote')) THEN 'remov_novote' END,
           CASE WHEN bool_or(array_has(blanked, 'confnotc_tot')) THEN 'confnotc_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'confnotc_unret')) THEN 'confnotc_unret' END,
           CASE WHEN bool_or(array_has(blanked, 'confnotc_udeliv')) THEN 'confnotc_udeliv' END,
           CASE WHEN bool_or(array_has(blanked, 'confnotc_update')) THEN 'confnotc_update' END,
           CASE WHEN bool_or(array_has(blanked, 'confnotc_nochange')) THEN 'confnotc_nochange' END,
           CASE WHEN bool_or(array_has(blanked, 'regist_actv')) THEN 'regist_actv' END,
           CASE WHEN bool_or(array_has(blanked, 'mail_ret_dropbox_tot')) THEN 'mail_ret_dropbox_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'pworker_new')) THEN 'pworker_new' END,
           CASE WHEN bool_or(array_has(blanked, 'pworker_tot')) THEN 'pworker_tot' END,
           CASE WHEN bool_or(array_has(blanked, 'dropbox_tot')) THEN 'dropbox_tot' END
         ) AS blanked,
         CASE WHEN count(mail_trans_tot) = count(*) THEN sum(mail_trans_tot) END AS mail_trans_tot,
         CASE WHEN count(mail_ret) = count(*) THEN sum(mail_ret) END AS mail_ret,
         CASE WHEN count(mail_count) = count(*) THEN sum(mail_count) END AS mail_count,
         CASE WHEN count(mail_rej_tot) = count(*) THEN sum(mail_rej_tot) END AS mail_rej_tot,
         CASE WHEN count(turnout_mail) = count(*) THEN sum(turnout_mail) END AS turnout_mail,
         CASE WHEN count(mail_cure_count) = count(*) THEN sum(mail_cure_count) END AS mail_cure_count,
         CASE WHEN count(mail_cure_tot) = count(*) THEN sum(mail_cure_tot) END AS mail_cure_tot,
         CASE WHEN count(mail_cure_rej) = count(*) THEN sum(mail_cure_rej) END AS mail_cure_rej,
         sum(mail_rej_late) AS mail_rej_late,
         sum(mail_rej_novotersign) AS mail_rej_novotersign,
         sum(mail_rej_nomatchsign) AS mail_rej_nomatchsign,
         CASE WHEN count(remov_tot) = count(*) THEN sum(remov_tot) END AS remov_tot,
         CASE WHEN count(remov_novote) = count(*) THEN sum(remov_novote) END AS remov_novote,
         CASE WHEN count(regist_tot) = count(*) THEN sum(regist_tot) END AS regist_tot,
         CASE WHEN count(regist_actv) = count(*) THEN sum(regist_actv) END AS regist_actv,
         CASE WHEN count(confnotc_tot) = count(*) THEN sum(confnotc_tot) END AS confnotc_tot,
         CASE WHEN count(confnotc_unret) = count(*) THEN sum(confnotc_unret) END AS confnotc_unret,
         CASE WHEN count(confnotc_udeliv) = count(*) THEN sum(confnotc_udeliv) END AS confnotc_udeliv,
         CASE WHEN count(confnotc_update) = count(*) THEN sum(confnotc_update) END AS confnotc_update,
         CASE WHEN count(confnotc_nochange) = count(*) THEN sum(confnotc_nochange) END AS confnotc_nochange,
         sum(confnotc_invalid) AS confnotc_invalid,
         CASE WHEN count(mail_ret_dropbox_tot) = count(*) THEN sum(mail_ret_dropbox_tot) END AS mail_ret_dropbox_tot,
         CASE WHEN count(pworker_new) = count(*) THEN sum(pworker_new) END AS pworker_new,
         CASE WHEN count(pworker_tot) = count(*) THEN sum(pworker_tot) END AS pworker_tot,
         CASE WHEN count(dropbox_tot) = count(*) THEN sum(dropbox_tot) END AS dropbox_tot
  FROM county_unmarked_rows
  WHERE local_swap_id IS NOT NULL
  GROUP BY "Year", "State_Abbr", county_fips_2022, local_swap_id
)
SELECT "Year", "State_Abbr", county_fips_2022, voters, unit_offices,
       pair['topic'] AS topic, pair['rate'] AS rate, pair['part'] AS part, pair['whole'] AS whole,
       pair['is_ratio'] AS is_ratio,
       CASE
         WHEN pair['rate'] = 'rejected' THEN mail_unsure OR cure_rej_bad OR rej_reasons_bad
         WHEN pair['rate'] IN ('cure_success', 'cure_rejection') THEN cure_rej_bad
         WHEN pair['rate'] IN ('returned', 'cured', 'dropbox_returned') THEN mail_impossible
         WHEN pair['rate'] IN ('notice_unreturned', 'notice_undeliverable', 'notice_update', 'notice_nochange') THEN notice_outcomes_bad
         ELSE false
       END AS is_unsure,
       CASE
         WHEN pair['rate'] IN ('returned', 'rejected') THEN mail_overage
         ELSE false
       END AS has_mail_overage,
       array_has_any(blanked, make_array(pair['part_col'], pair['whole_col'])) IS TRUE AS has_wrong_answer
FROM (
  SELECT *, unnest(make_array(
    named_struct('topic', 'mail', 'rate', 'returned', 'part', mail_ret, 'whole', mail_trans_tot, 'part_col', 'mail_ret', 'whole_col', 'mail_trans_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'mail', 'rate', 'rejected', 'part', mail_rej_tot, 'whole', mail_ret, 'part_col', 'mail_rej_tot', 'whole_col', 'mail_ret', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'mail', 'rate', 'cure_success', 'part', mail_cure_count, 'whole', mail_cure_tot, 'part_col', 'mail_cure_count', 'whole_col', 'mail_cure_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'mail', 'rate', 'cure_rejection', 'part', mail_cure_rej, 'whole', mail_cure_tot, 'part_col', 'mail_cure_rej', 'whole_col', 'mail_cure_tot', 'since', 2024, 'is_ratio', false),
    named_struct('topic', 'mail', 'rate', 'cured', 'part', mail_cure_count, 'whole', mail_ret, 'part_col', 'mail_cure_count', 'whole_col', 'mail_ret', 'since', 2022, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'removed', 'part', remov_tot, 'whole', regist_tot, 'part_col', 'remov_tot', 'whole_col', 'regist_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'removed_nonvoting', 'part', remov_novote, 'whole', regist_tot, 'part_col', 'remov_novote', 'whole_col', 'regist_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'noticed', 'part', confnotc_tot, 'whole', regist_tot, 'part_col', 'confnotc_tot', 'whole_col', 'regist_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'notice_unreturned', 'part', confnotc_unret, 'whole', confnotc_tot, 'part_col', 'confnotc_unret', 'whole_col', 'confnotc_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'notice_undeliverable', 'part', confnotc_udeliv, 'whole', confnotc_tot, 'part_col', 'confnotc_udeliv', 'whole_col', 'confnotc_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'notice_update', 'part', confnotc_update, 'whole', confnotc_tot, 'part_col', 'confnotc_update', 'whole_col', 'confnotc_tot', 'since', 2024, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'notice_nochange', 'part', confnotc_nochange, 'whole', confnotc_tot, 'part_col', 'confnotc_nochange', 'whole_col', 'confnotc_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'registration', 'rate', 'active', 'part', regist_actv, 'whole', regist_tot, 'part_col', 'regist_actv', 'whole_col', 'regist_tot', 'since', 0, 'is_ratio', false),
    named_struct('topic', 'polling', 'rate', 'dropbox_returned', 'part', mail_ret_dropbox_tot, 'whole', mail_ret, 'part_col', 'mail_ret_dropbox_tot', 'whole_col', 'mail_ret', 'since', 2022, 'is_ratio', false),
    named_struct('topic', 'polling', 'rate', 'new_pollworkers', 'part', pworker_new, 'whole', pworker_tot, 'part_col', 'pworker_new', 'whole_col', 'pworker_tot', 'since', 2022, 'is_ratio', false),
    named_struct('topic', 'polling', 'rate', 'dropboxes', 'part', dropbox_tot, 'whole', regist_tot, 'part_col', 'dropbox_tot', 'whole_col', 'regist_tot', 'since', 2022, 'is_ratio', true)
  )) AS pair
  FROM (SELECT *, impossible_mail(mail_trans_tot, mail_ret, mail_count, mail_rej_tot, turnout_mail) AS mail_impossible,
               mail_rejections_unsure("Year", "State_Abbr", mail_trans_tot, mail_ret, mail_count, mail_rej_tot, turnout_mail) AS mail_unsure,
               (mail_count + mail_rej_tot > mail_ret) IS TRUE AS mail_overage,
               (mail_cure_rej > mail_rej_tot) IS TRUE AS cure_rej_bad,
               (mail_rej_late > mail_rej_tot) IS TRUE
                 OR (mail_rej_novotersign > mail_rej_tot) IS TRUE
                 OR (mail_rej_nomatchsign > mail_rej_tot) IS TRUE
                 OR (coalesce(mail_rej_late, 0.0) + coalesce(mail_rej_novotersign, 0.0) + coalesce(mail_rej_nomatchsign, 0.0) > mail_rej_tot) IS TRUE AS rej_reasons_bad,
               (coalesce(confnotc_unret, 0.0) + coalesce(confnotc_udeliv, 0.0) + coalesce(confnotc_nochange, 0.0)
                 + CASE WHEN "Year" >= 2024 THEN coalesce(confnotc_update, 0.0) ELSE 0.0 END
                 + coalesce(confnotc_invalid, 0.0) > confnotc_tot) IS TRUE AS notice_outcomes_bad
        FROM units a) o
) r
WHERE "Year" >= pair['since'] AND NOT (registration_error AND pair['topic'] = 'registration')
