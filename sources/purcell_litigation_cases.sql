WITH cases AS (
  SELECT
    'democracy_docket' AS source_feed,
    case_id,
    source_url,
    "State_Abbr",
    CAST(NULL AS VARCHAR) AS court_name,
    case_name,
    coalesce(case_parties, case_name) AS case_parties,
    CAST(NULL AS VARCHAR) AS docket_number,
    date_filed,
    date_decided,
    status,
    topics,
    summary_excerpt,
    case_text,
    false AS is_emergency
  FROM democracy_docket_cases
  UNION ALL
  SELECT
    'healthy_elections_2020' AS source_feed,
    concat_ws(' ', case_id, case_name) AS case_id,
    'https://healthyelections-case-tracker.stanford.edu/' AS source_url,
    "State_Abbr",
    court_name,
    case_name,
    case_name AS case_parties,
    docket_number,
    date_filed,
    date_decided,
    status,
    topics,
    summary_excerpt,
    case_text,
    false AS is_emergency
  FROM healthy_elections_cases
  UNION ALL
  -- Purcell v. Gonzalez and RNC v. DNC were both decided on emergency requests.
  SELECT
    'scdb_2026_01' AS source_feed,
    case_id,
    'http://scdb.wustl.edu/_brickFiles/2026_01/SCDB_2026_01_caseCentered_Citation.csv.zip' AS source_url,
    "State_Abbr",
    'Supreme Court of the United States' AS court_name,
    case_name,
    case_name AS case_parties,
    docket_number,
    CAST(NULL AS VARCHAR) AS date_filed,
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
  UNION ALL
  SELECT
    'fjc_idb_nos_441' AS source_feed,
    concat_ws(' ', "State_Abbr", date_filed, case_number) AS case_id,
    'https://www.fjc.gov/sites/default/files/idb/textfiles/cv88on_0.zip' AS source_url,
    "State_Abbr",
    CAST(NULL AS VARCHAR) AS court_name,
    CAST(NULL AS VARCHAR) AS case_name,
    CAST(NULL AS VARCHAR) AS case_parties,
    CAST(NULL AS VARCHAR) AS docket_number,
    date_filed,
    date_decided,
    CASE WHEN date_decided IS NOT NULL THEN 'terminated' ELSE 'pending' END AS status,
    'fjc_nos_441_civil_rights_voting' AS topics,
    'FJC IDB NOS=441' AS summary_excerpt,
    CAST(NULL AS VARCHAR) AS case_text,
    false AS is_emergency
  FROM federal_voting_cases
),
dated AS (
  SELECT
    *,
    coalesce(date_filed, date_decided) AS effective_date
  FROM cases
)
SELECT
  source_feed || ':' || case_id AS case_uid,
  source_feed,
  case_id,
  source_url,
  "State_Abbr",
  court_name,
  case_name,
  case_parties,
  docket_number,
  true AS is_voting_rights_case,
  CAST(left(effective_date, 4) AS BIGINT) AS "Year",
  date_filed,
  date_decided,
  effective_date,
  status,
  topics,
  -- "Purcell" alone is often a person's name, so it needs a legal word beside it.
  coalesce(regexp_like(case_text, '\b(purcell (principle|doctrine|rule|bar|factor|v[.] gonzalez|stay|limit|restraint|exception|concern|standard|rationale|precedent)|(citing|under|invok(e|ed|es|ing)|barred by|pursuant to) purcell|549 u[.]s[.] 1|helen purcell.{0,80}gonzalez)\b', 'i'), false) AS purcell_mentioned_flag,
  is_emergency OR coalesce(regexp_like(case_text, '\b(emergency (stay|application|injunction|relief)|preliminary injunction|temporary restraining order|writ of injunction|stay (granted|denied|pending)|enjoined|vacate stay|shadow docket)\b', 'i'), false) AS emergency_relief_flag,
  summary_excerpt
FROM dated
