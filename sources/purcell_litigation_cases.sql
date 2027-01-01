-- Keep the tracker's original court label. Some federal labels include a filing date.
WITH labels AS (
  SELECT *,
    lower(trim(state_name)) AS state_label,
    regexp_replace(lower(trim(regexp_replace(replace(court_name, '.', ''), '\s+', ' ', 'g'))),
                   ' (filed )?[a-z]+ [0-9]+, [0-9]{4}$', '') AS court
  FROM healthy_elections_cases
),
healthy AS (
  SELECT *,
    -- Require a reported state name or one of the tracker's court abbreviations.
    CASE
      WHEN starts_with(court, state_label || ' ') THEN substr(court, length(state_label) + 2)
      ELSE nullif(regexp_replace(court,
        '^(ala|alaska|ariz|ark|cal|colo|conn|del|fla|ga|iowa|ky|la|mass|me|mich|minn|miss|mo|mont|nc|nd|nev|nh|nj|nm|ny|ohio|okla|pa|penn|sc|tenn|tex|va|wis) ', ''), court)
    END AS state_court
  FROM labels
),
-- Older four-column FJC extracts need typed nulls for the two missing codes.
fjc_fields AS (
  SELECT * FROM federal_voting_cases
  UNION ALL BY NAME
  SELECT CAST(NULL AS VARCHAR) AS "CIRCUIT", CAST(NULL AS VARCHAR) AS "DISP" WHERE false
),
fjc AS (
  SELECT *, upper(trim("CIRCUIT")) AS circuit_code, trim("DISP") AS disposition
  FROM fjc_fields
),
cases AS (
  SELECT
    'democracy_docket' AS source_feed,
    'court_case' AS source_type,
    'All rights reserved by Democracy Docket' AS data_license,
    case_id,
    source_url,
    "State_Abbr",
    case_name,
    coalesce(case_parties, case_name) AS case_parties,
    date_filed,
    date_decided,
    'decided' AS end_reason,
    status,
    topics,
    summary_excerpt,
    case_text,
    document_html,
    false AS is_emergency
  FROM democracy_docket_cases
  UNION ALL BY NAME
  SELECT
    'healthy_elections_2020' AS source_feed,
    'court_case' AS source_type,
    'CC BY 4.0, free to reuse with credit' AS data_license,
    concat_ws(' ', case_id, case_name) AS case_id,
    'https://healthyelections-case-tracker.stanford.edu/' AS source_url,
    "State_Abbr",
    court_name,
    CASE
      WHEN court IN ('s ct', 'sct', 'sup ct', 'scotus', 'us supreme court',
                     'us sup ct', 'united states supreme court', 'supreme court of the united states')
        THEN 'scotus'
      -- A state "Cir. Ct." is a trial court, unlike a numbered federal circuit.
      WHEN court ~ '^(1st|2n?d|3r?d|[4-9]th|1[01]th|dc) (cir|circuit)$'
        OR court ~ '^(us|united states) court of appeals( for the [a-z0-9 ]+ circuit)?$'
        THEN 'federal_appellate'
      WHEN court ~ '^(us|united states) district court( for the .+)?$'
        OR court ~ '^[cemnsw] ?d ?(ala|ark|cal|fla|ga|ill|ind|iowa|ky|la|mich|miss|mo|nc|ny|ohio|okla|pa|penn|tenn|tex|tx|va|wash|wis)$'
        OR court ~ '^d ?(alaska|ariz|arizona|colo|conn|dc|haw|idaho|mass|md|me|minn|mont|nd|nev|nh|nj|nm|or|pr|ri|sc|sd|utah|vt)$'
        THEN 'federal_district'
      -- New York's Supreme Court hears trials. Its Court of Appeals is the highest court.
      WHEN court ~ '^(ny|new york) (sup|supr|supreme) (ct|court)(, .+)?$'
        OR state_court ~ '^(super|superior|cir|circuit|dist|district|chancery|trial) (ct|court)(, .+)?$'
        OR state_court ~ '^(ct|court) (of )?(common pleas|claims|cl)(, .+)?$'
        OR court ~ '^[a-z]+ (cnty|county) (dist|super) ct$'
        OR court = 'az st maricopa super ct'
        THEN 'state_trial'
      WHEN court ~ '^(ny|new york) (ct app|court of appeals)$'
        OR state_court ~ '^(sup|supreme|s|sup jud) (ct|court)$'
        OR court IN ('supreme court of ' || state_label, 'sct of ' || state_label)
        THEN 'state_supreme'
      WHEN state_court ~ '^((ct|court) (of )?(app|appeals?)|appellate court|(comm|commw|commonw|commonwealth) (ct|court))([, ]+.+)?$'
        OR court ~ '^[0-9]+(st|nd|rd|d|th) ct app$'
        OR court ~ '^(ny )?app div( .+)?$'
        THEN 'state_appellate'
    END AS court_level,
    case_name,
    case_name AS case_parties,
    docket_number,
    date_filed,
    date_decided,
    'last_order' AS end_reason,
    status,
    topics,
    summary_excerpt,
    case_text,
    document_html,
    false AS is_emergency
  FROM healthy
  UNION ALL BY NAME
  -- Purcell v. Gonzalez and RNC v. DNC were both decided on emergency requests.
  SELECT
    'scdb_2026_01' AS source_feed,
    'court_order' AS source_type,
    'CC BY-NC 3.0 US, noncommercial use with credit' AS data_license,
    case_id,
    'http://scdb.wustl.edu/_brickFiles/2026_01/SCDB_2026_01_caseCentered_Citation.csv.zip' AS source_url,
    "State_Abbr",
    'Supreme Court of the United States' AS court_name,
    'scotus' AS court_level,
    citation AS citation_primary,
    case_name,
    case_name AS case_parties,
    docket_number,
    date_decided,
    'decided' AS status,
    CASE issue_code
      WHEN '20010' THEN 'scdb_voting_rights'
      WHEN '20020' THEN 'scdb_apportionment'
      WHEN '20030' THEN 'scdb_ballot_access'
      WHEN '20090' THEN 'scdb_elections'
      ELSE 'scdb_other_election'
    END AS topics,
    concat_ws(
      '; ',
      CASE WHEN term IS NOT NULL THEN 'SCDB term=' || term END,
      CASE WHEN issue_code IS NOT NULL THEN 'issue=' || issue_code END
    ) AS summary_excerpt,
    concat_ws(' ', citation, case_name) AS case_text,
    coalesce(citation IN ('549 U.S. 1', '589 U.S. 423'), false) AS is_emergency
  FROM supreme_court_voting_cases
  UNION ALL BY NAME
  SELECT
    'fjc_idb_nos_441' AS source_feed,
    'court_case' AS source_type,
    'Public domain, as a U.S. government work' AS data_license,
    concat_ws(' ', "State_Abbr", date_filed, case_number) AS case_id,
    'https://www.fjc.gov/sites/default/files/idb/textfiles/cv88on_0.zip' AS source_url,
    "State_Abbr",
    'federal_district' AS court_level,
    CASE
      WHEN circuit_code IN ('0', '00', 'DC', 'D.C.') THEN 'DC'
      WHEN circuit_code ~ '^0*([1-9]|1[01])$' THEN ltrim(circuit_code, '0')
    END AS federal_circuit,
    date_filed,
    date_decided,
    -- Published codes omit padding. Zero is a code, while -8 means missing.
    CASE WHEN disposition ~ '^[0-9]+$'
         THEN 'fjc_disp_' || coalesce(nullif(ltrim(disposition, '0'), ''), '0')
         ELSE 'terminated' END AS end_reason,
    CASE WHEN date_decided IS NOT NULL THEN 'terminated' ELSE 'pending' END AS status,
    'fjc_nos_441_civil_rights_voting' AS topics,
    'FJC IDB NOS=441' AS summary_excerpt,
    false AS is_emergency
  FROM fjc
),
-- Healthy Elections lists filings separately. The Democracy Docket article
-- also links to news and commentary, so take only PDF links from it.
anchors AS (
  SELECT source_feed, case_id, source_url,
         unnest(string_to_array(document_html, 'href="')) AS fragment
  FROM cases
  WHERE document_html IS NOT NULL
),
links AS (
  SELECT source_feed, case_id, source_url,
         replace(split_part(fragment, '"', 1), '&amp;', '&') AS href
  FROM anchors
),
documents AS (
  SELECT DISTINCT source_feed, case_id,
         CASE WHEN href ~ '^file[?]id=[0-9]+$' THEN source_url || href ELSE href END AS url
  FROM links
  WHERE (source_feed = 'healthy_elections_2020' AND href ~ '^(https?://[^\s<>"]+|file[?]id=[0-9]+)$')
     OR (source_feed = 'democracy_docket' AND href ~* '^https?://[^\s<>"]+[.]pdf([?#][^\s<>"]*)?$')
),
orders AS (
  SELECT source_feed, case_id, CAST(string_agg(url, ' | ' ORDER BY url) AS VARCHAR) AS court_order_urls
  FROM documents
  GROUP BY source_feed, case_id
),
dated AS (
  SELECT
    *,
    coalesce(date_filed, date_decided) AS effective_date,
    -- SCDB has only a decision date. Keep earlier-than-filing orders visible in date_decided.
    CASE WHEN date_decided >= date_filed THEN date_decided END AS end_date
  FROM cases
)
SELECT
  dated.source_feed || ':' || dated.case_id AS case_uid,
  dated.source_feed,
  dated.case_id,
  source_url,
  "State_Abbr",
  federal_circuit,
  court_name,
  court_level,
  case_name,
  case_parties,
  docket_number,
  true AS is_voting_rights_case,
  CAST(left(effective_date, 4) AS BIGINT) AS "Year",
  date_filed,
  date_decided,
  date_decided < date_filed AS decision_before_filing,
  effective_date,
  end_date,
  CASE WHEN end_date IS NOT NULL THEN end_reason END AS ends_kind,
  source_type,
  status,
  topics,
  -- "Purcell" alone is often a person's name, so it needs a legal word beside it.
  coalesce(case_text ~* '\b(purcell (principle|doctrine|rule|bar|factor|v[.] gonzalez|stay|limit|restraint|exception|concern|standard|rationale|precedent)|(citing|under|invok(e|ed|es|ing)|barred by|pursuant to) purcell|549 u[.]s[.] 1|helen purcell.{0,80}gonzalez)\b', false) AS purcell_mentioned_flag,
  is_emergency OR coalesce(case_text ~* '\b(emergency (stay|application|injunction|relief)|preliminary injunction|temporary restraining order|writ of injunction|stay (granted|denied|pending)|enjoined|vacate stay|shadow docket)\b', false) AS emergency_relief_flag,
  court_order_urls,
  citation_primary,
  summary_excerpt,
  data_license
FROM dated LEFT JOIN orders USING (source_feed, case_id)
