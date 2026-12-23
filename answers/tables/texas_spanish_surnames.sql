-- The share of Texas voters with a Spanish surname, at the general election.
SELECT "Year", county_fips_2022, ssvr_share AS tx_ssvr_share, ss_turnout_share_weighted AS tx_ss_turnout_share
FROM tx_ssvr_county
