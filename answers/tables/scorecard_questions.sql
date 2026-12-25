-- The survey's 42 main questions, which both transparency scorecards count.
SELECT unnest(make_array(
  'turnout_tot', 'regist_tot', 'regist_actv', 'reg_tot', 'reg_valid', 'reg_updt', 'reg_rej', 'remov_tot',
  'mail_trans_tot', 'mail_ret', 'mail_rej_tot', 'prov_tot', 'prov_countfull', 'prov_countpart', 'prov_rej', 'prov_oth',
  'trans_tot', 'retrn_tot', 'count_tot', 'rej_tot', 'rej_late_tot', 'rej_sign_tot', 'fpca_rej_tot', 'mail_cure_tot',
  'mail_cure_count', 'mail_cure_rej', 'dropbox_tot', 'dropbox_ed_tot', 'dropbox_ev_tot', 'mail_ret_dropbox_tot',
  'confnotc_tot', 'confnotc_udeliv', 'confnotc_unret', 'confnotc_nochange', 'confnotc_update', 'sdr_tot', 'sdr_ed',
  'sdr_noed', 'pworker_tot', 'pworker_new', 'drenovvpat_use', 'epb_use'
)) AS variable
