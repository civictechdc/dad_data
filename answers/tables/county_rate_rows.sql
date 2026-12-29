-- One row per office and rate: the two counts behind it. `since` is the first year of the question.
-- A share can't be over 1. A ratio can. `is_unsure` marks a share of the mail ballots where an office's own counts
-- contradict each other.
SELECT "Year", "State_Abbr", county_fips_2022, voters,
       pair['topic'] AS topic, pair['rate'] AS rate, pair['part'] AS part, pair['whole'] AS whole,
       pair['is_ratio'] AS is_ratio,
       CASE WHEN pair['rate'] = 'rejected' THEN mail_unsure ELSE pair['rate'] IN ('returned', 'cured', 'dropbox_returned') AND mail_impossible END AS is_unsure,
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
               mail_rejections_unsure("Year", "State_Abbr", mail_trans_tot, mail_ret, mail_count, mail_rej_tot, turnout_mail) AS mail_unsure
        FROM county_unmarked_rows a) o
) r
WHERE "Year" >= pair['since'] AND NOT (registration_error AND pair['topic'] = 'registration')
