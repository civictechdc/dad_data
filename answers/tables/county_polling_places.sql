-- Polling places, precincts and voters by county in 2020 and 2024, without site counts that are
-- clearly typing mistakes. Voters per site uses only the offices that report both.
WITH offices AS (
  SELECT "Year", county_fips_2022, voters, reported(regist_actv) AS active, reported(turnout_tot) AS turnout, reported(turnout_ed) AS election_day,
         reported(turnout_ev) AS early,
         -- Some offices count all-mail voters inside their mail voters. Then only the larger number counts.
         CASE WHEN reported(turnout_mail) > 0 AND reported(turnout_allmail) > 0
                   AND coalesce(reported(turnout_ed), 0.0) + coalesce(reported(turnout_ev), 0.0)
                       + reported(turnout_mail) + reported(turnout_allmail) > 1.05 * reported(turnout_tot)
                   AND reported(turnout_tot) > 0
              THEN greatest(reported(turnout_mail), reported(turnout_allmail))
              WHEN coalesce(reported(turnout_mail), reported(turnout_allmail)) IS NOT NULL
              THEN coalesce(reported(turnout_mail), 0.0) + coalesce(reported(turnout_allmail), 0.0)
         END AS mail_combined,
         reported(precinct_tot) AS precincts, reported(pollplace_ev_tot) AS early_sites, reported(pworker_tot) AS workers,
         unless(impossible_sites(reported(pollplace_ed_tot), reported(regist_actv), reported(precinct_tot)), reported(pollplace_ed_tot)) AS sites
  FROM county_rows
  WHERE "Year" IN (2020, 2024)
), counties AS (
  SELECT "Year", county_fips_2022,
         unless(few_answered(sum(voters) FILTER (WHERE active IS NOT NULL), sum(voters)), sum(active)) AS active,
         unless(few_answered(sum(voters) FILTER (WHERE turnout IS NOT NULL), sum(voters)), sum(turnout)) AS turnout,
         unless(few_answered(sum(voters) FILTER (WHERE election_day IS NOT NULL), sum(voters)), sum(election_day)) AS election_day,
         unless(few_answered(sum(voters) FILTER (WHERE early IS NOT NULL), sum(voters)), sum(early)) AS early,
         unless(few_answered(sum(voters) FILTER (WHERE mail_combined IS NOT NULL), sum(voters)), sum(mail_combined)) AS mail,
         unless(few_answered(sum(voters) FILTER (WHERE precincts IS NOT NULL), sum(voters)), sum(precincts)) AS precincts,
         unless(few_answered(sum(voters) FILTER (WHERE sites IS NOT NULL), sum(voters)), sum(sites)) AS all_sites,
         unless(few_answered(sum(voters) FILTER (WHERE early_sites IS NOT NULL), sum(voters)), sum(early_sites)) AS early_sites,
         unless(few_answered(sum(voters) FILTER (WHERE workers IS NOT NULL), sum(voters)), sum(workers)) AS workers,
         unless(few_answered(sum(voters) FILTER (WHERE sites IS NOT NULL AND election_day IS NOT NULL), sum(voters)),
                share(sum(election_day) FILTER (WHERE sites > 0), sum(sites) FILTER (WHERE election_day IS NOT NULL))) AS voters_per_site,
         unless(few_answered(sum(voters) FILTER (WHERE sites IS NOT NULL AND active IS NOT NULL), sum(voters)),
                share(sum(active) FILTER (WHERE sites > 0), sum(sites) FILTER (WHERE active IS NOT NULL))) AS active_per_site
  FROM offices
  GROUP BY "Year", county_fips_2022
)
SELECT * EXCEPT (all_sites, voters_per_site, active_per_site), unless(impossible_sites(all_sites, active, precincts), all_sites) AS sites,
       unless(impossible_sites(all_sites, active, precincts), voters_per_site) AS voters_per_site,
       unless(impossible_sites(all_sites, active, precincts), active_per_site) AS active_per_site,
       (coalesce(election_day, 0.0) + coalesce(early, 0.0) + coalesce(mail, 0.0) <= 1.05 * turnout) IS TRUE AS modes_add_up
FROM counties
