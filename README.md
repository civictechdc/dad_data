# dad_data

Election data tables built from contracts, SQL and settings.

The tables are built here. The table of the federal election survey (EAVS), `timeseries`, and its place codes, `eavs_geo_bridge`, are made straight from the government's file.

## Show the data, and show where it is inconsistent

This rule comes before every other one here, for the tables and the website alike.

1. **Show what was filed.** A number that conflicts with another record stays visible as its source has it, marked as inconsistent, next to what it conflicts with and why. An empty cell means that the source has no number. It never means that we took one out.
2. **Normalize freely, and never change a value without explaining it.** Writing the same thing the same way is fine: a county's code, a state's name, a dash read as empty. Anything that gives a reader another value than the source has is a change: a corrected number, one moved to another row, a 0 read as no answer. Each change needs the value as filed, the new one, the reason and the evidence, where a reader can see them.
3. **Don't build on an inconsistent number.** It stays out of rates, totals, rankings and findings, and the page or table says so.

The website shows an inconsistent number on the page of its place. The page also lists the numbers we changed that it uses, with the number in the government's file, ours and the reason. The answer tables leave its cell empty, so that nobody adds it up by mistake, and `survey_inconsistent_numbers` lists every one as it was filed, with the evidence. That table is built from `corrections.csv` and `upstream_errata.csv`. `survey_changed_values` lists every number in the survey table that isn't what the government's file has on that row, with both numbers and the reason. It is built from the government's file and three lists of what that file has in the wrong place: `survey_moved_rows.csv`, `survey_added_up_again.csv` and `survey_zeros_2006.csv` in `sources/`. The survey table is made from the same rows, so no changed number is left out. `survey_changed_words` does the same for the comments and other answers in words that stood on another office's row. `survey_unanswered_numbers` lists every number that `jurisdictions.sql` reads as no answer, such as a 0 that a whole state gave, with the reason. It is made by comparing the two tables, and the build stops at a number without a reason. `survey_unusual_numbers` lists the numbers that are far from the same office's other surveys, but that nothing shows to be wrong. It also has the numbers of `answers/assets/doubtful_numbers.csv`, which the reviews read one by one and couldn't settle. We don't take them out of any other table, and the website labels them "Unusual, not proven wrong". `survey_office_comments` holds what the offices wrote in the survey about their numbers, next to the questions that each comment is about (`answers/assets/survey_comment_topics.csv`). Read it before you mark a number as wrong. `answers/assets/check_tests.csv` holds the results of tests of the survey checks: the date, how many mistakes were planted in a copy of the survey, and how many the checks caught. The website shows the newest line with its date. Add a line only for the checks that are on `main`. The file is empty until the first such test.

## How a table is made

1. A **contract** in `sources/` describes one source: where its files are, how to open them, and each column's meaning and SQL. It is an [ODCS](https://github.com/bitol-io/open-data-contract-standard) file, so the documentation is the thing that runs.
2. [Data Design Kit](https://github.com/mikewolfd/data-design-kit) (`ddk run`) turns the contracts into one job. `project.ddk.json` lists the contracts and holds the settings they share, such as the join from a county's name to its Census code.
3. `read.py` downloads the files and reads them as text. It changes no values.
4. [DocSpec](https://github.com/Formspec-Labs/docspec-rs) runs the SQL and writes one Parquet file per table.
5. The rules in the contract, such as a required column, a unique key or a rate between 0 and 1, are checked on every build. If one breaks, or a file is empty, the build stops, writes no catalog and moves its tables to `out/failed/`.
6. `ddk run` writes the catalog, which names the job that made each table and every rule it passed.

The **answer tables**, such as mail ballots, combine many sources. Their SQL is in `answers/`, and `answers.py` runs it as one DocSpec job. It uses one thread (`answers/limits.json`), so rows are always added up in the same order and two builds give the same bytes.

## Run it

You need [uv](https://docs.astral.sh/uv/) and Rust.

```sh
cargo install --locked --git https://github.com/Formspec-Labs/docspec-rs --rev 81882b6 docspec
uv run ddk run project.ddk.json --output out --docspec "$(which docspec)" --limits limits.json
uv run python answers.py --allow-missing
```

Tables go to `out/data/` and the catalog to `out/catalog/`. Downloads are kept in `out/downloads/` and reused. Add `--refresh` to download them again, or name tables to build only those.

## Add a source

Copy a file in `sources/`, change it, and add it to `project.ddk.json` and `sources.odps.json`. Most sources need no code. The [specification](https://github.com/mikewolfd/data-design-kit/blob/main/docs/specification.md#DDK-CATALOG-016) lists every setting.

- **Columns that many tables share**, such as the county code, are described once in `shared/`, with the rules for their values. Link to them.
- **A column with no SQL** is read from the raw column of the same name. Raw names are lowercase with underscores, and `%` becomes `percent`.
- **`number`, `whole`, `measure`, `percent`, `dollars`, `margin`, `share`, `portion`, `yes`, `election_day`, `state_in` and `county_key`** are shared calculations in `functions/`. Look there before writing SQL that repeats. A dash, `NA` or `N/A` is empty. Any other text that isn't a number, a percent or a yes or no stops the build, so a changed file can't turn into blanks. List a publisher's own words for "no answer" in the read setting `"missing"`, and use `is_number` to pick a table's rows out of other text.
- **How many places a file must have** is a rule in its contract: `rowCount` for a file about fixed years, or a query that names each year without all of a state's counties.
- **A column that some of a table's files don't have** must be named in those files' read setting `"absent"`. Otherwise a renamed column stops the build. A file that lists its `"columns"` doesn't need it.
- **County names** become Census codes with `"join": {"county": {"state": "PA", "name": "raw.COLUMN"}}`. A name that matches no county stops the build when the contract requires the code.
- **County codes** join with `"join": {"county_code": {"code": "raw.COLUMN"}}`, which fills in the state and county columns.
- **State names** become postal codes with `"join": {"state": {"name": "raw.COLUMN"}}`. State codes join with `"state_code": {"code": "raw.COLUMN"}`.
- **Company names** become one name for each company that sells election equipment with `"join": {"election_company": {"name": "raw.COLUMN"}}`.
- **A workbook whose column names are not in row 1** needs `"header"`, a list of the rows that hold them.
- **Column names under group headings**, such as "Active" over "Black" and "White", need `"join_header": true`, which makes `active_black`. `"names": {"1": "county"}` names a column that has no name, by position.
- **A file with no header** needs `"names"`, a list of its columns in order. With `"header"` too, the list replaces a header whose names are missing or repeat. For a very wide file, `{"8": "record"}` keeps only the columns it names, by position.
- **A column for each day**, month or the like becomes a row for each with `"stack": {"day": ["1", "2"]}`, which makes the columns `day` and `value`. In a file with no header, those columns come after the ones in `"names"`.
- **Many files with the same columns**, such as one for each year, can be one server. `"file"` is the rest of the address, with a name in braces such as `{year}`, and `"each": {"year": [2022, 2024]}` lists its values. Each value is a column too.
- **A text file with no separators** uses the format `fixed`. Its `"columns"` give each column's first and last position in a line.
- **A table in a PDF** uses the format `pdf`, with the `"page"` (a number, the first and last of several such as `[10, 30]`, or `"all"`) and the left and right side of each of its `"columns"`, in points. Every line of text becomes a row, so the `"where"` has to pick the rows to keep. `"turned": true` is for pages that are printed sideways, with lines that run upwards.
- **A heading that stands only in a row above the ones it is about**, such as a county's name, needs `"line": true`, which numbers the rows. A window function in `"values"`, ordered by `whole(raw.line)`, then carries the heading down, as in `nm_hand_counts`.
- **Text on a web page** uses the format `html`. Its `"columns"` name the heading that each column's text is under. A page is one row, with each paragraph on its own line. For a table on the page, name its first column in `"table"` instead.
- **A public service that answers with JSON** uses the format `json`, with `"rows"` for the part of the answer that holds the records. A name with dots, such as `area.features`, leads to a part inside another part. A map server's table uses `arcgis`, with a `"where"`. A site built on JSON:API, such as eac.gov, uses `jsonapi`: a column that points to another record, such as a maker, holds that record's title. A site that needs a form filled in takes its answers in `"form"`. Answers that come in pages need `"next"`, the part that holds the next page's address. A file with a record on each line needs `"lines": true`.
- **An XML file**, such as a tax return, uses the format `xml`. `"rows"` is the name of the part that holds one record, and `"columns"` are the parts to read, with dots as above.
- **A Socrata table**, such as those on data.ny.gov, needs `"group"`, so that the publisher adds up its rows before sending them. `"totals"` names the sums to ask for. `"search": {"COLUMN": "LIST.csv"}` asks only for rows that hold any of the `words` on a list in `sources/`, such as `election_companies.csv`.
- **Cast vote records from a Dominion voting system** use the format `cast_votes`. The reader adds them up, so no single ballot is kept. `"columns"` names what else to count by, such as `CountingGroup`. Records from an ES&S system use `cast_choices`, which gives the same table. For ballots that rank candidates, `ranked_votes` counts how many hold the same choices in the same order, from the same system's JSON files.
- **A csv file whose quote marks are part of its text**, not marks around a value, needs `"quote": false`.
- **A csv file with a few broken rows** can say how many may be left out, in `"bad_rows"`.
- **Two tables on one sheet** are read as two servers. `"last_row"` stops the first one.
- **Federal grants** use the format `usaspending`, with `"filters"` in USAspending's own terms and the `"columns"` to ask for.
- **Files that each hold some columns of the same rows**, such as Census survey tables, need `"group": true` and `max(raw.COLUMN)`.
- **Files in one zip that hold different columns of the same rows** go side by side with `"beside"`, a list with the `"member"` and `"names"` of each. A column that both have, such as a record number, must match in every row.
- **A file inside a zip** needs `"member"`. A `*` in it reads every file that fits as one table, and a very wide file can list the `"columns"` to keep. Tables that share an address share one download.
- **A table that needs several others** has a `.sql` file next to its contract, such as `tribal_aiannh_county_2024`.
- **A publisher that refuses programs**, or whose `robots.txt` asks them to stay out, needs `"by_hand": true`. The build then stops and says which file to download in a browser and where to save it. `read.py` looks at each site's `robots.txt` before it asks for a file, and stops at one that is closed.
- **A file that must not change**, such as a finished table or one placed by hand, needs `"sha256"`, its checksum. Any other file stops the build.
- **A list kept in this repository** is a server with `"type": "local"` and a `path`, such as `survey_answers`.
- **A new kind of file** needs one function in `read.py`.

## Numbers that look wrong

Some mistakes only show next to other rows: a count that doesn't fit the years around it, a missing county or town, or a town under another town's code. A contract can hold a rule that lists such rows, and `ddk run` stops and names each one. The rule is a standard SQL check of the [Open Data Contract Standard](https://github.com/bitol-io/open-data-contract-standard/blob/main/docs/data-quality.md) that counts the rows, so other tools can run it too. Its `wrongRows` entry names the other tables it reads. `survey_places` does this for the federal election survey, every Monday. So do `survey_parts`, for counts far larger than the total they belong to, `survey_two_answers`, for states that give one number for two questions, `survey_copied_answers`, for two rows with the same answers, `survey_contradictions`, for answers of one office that can't all be right, `survey_totals`, for state and county totals that wrong counts are still part of, `survey_differences`, for counts that differ from the file published for that year's election and aren't in the list of changed values, `survey_sums`, for totals that miss their parts by amounts that cancel out over a state, and three that look for numbers on another office's row in all 435 questions: `survey_slipped_rows`, for runs of offices, `survey_traded_rows`, for two offices, and `survey_mixed_lists`, for a list by name pasted next to a list by code, and `survey_traded_questions`, for two questions with each other's numbers. `survey_odd_offices` finds numbers that one office can't have, `survey_odd_states` numbers that aren't from their year, and `survey_same_order` lists sorted another way than their names. `survey_moved_lists` checks our own work: numbers that we moved must fit their offices better than the filed ones. `survey_own_sums` lists totals that don't fit the parts of the same office, `survey_shifted_parts` parts that stand on another office's row, however small they are, `survey_broken_lists` parts that make up exactly a wrong total or are all 0 below a total that isn't, `survey_missing_rejections` offices that report 0 rejected mail ballots where many would be usual, `survey_filed_again` questions that a state answered with an earlier survey's numbers, `survey_repeated_answers` the same for all questions of a section in a few offices, `survey_repeated_large_numbers` the same where one or two large numbers prove it, and `survey_traded_answers` pairs of answers that a few offices gave under each other's question. `survey_proven_totals` checks our marks: a mark on a total and its parts may not name the number that the office's other answers or years prove right. `survey_confirmed_numbers` does so for numbers that another section of the survey gives to the last ballot. A rule of `survey_places`, `marked_ballots_miss_votes`, does the same for ballots: they may not be marked where they fit the county's votes for president. Its rule `state_ballots_match_votes` finds a state whose ballots are off as a whole, and `survey_fixed_shares` finds answers that a state worked out as a share of another, where nearly all offices give the same one, or that it filed twice. `survey_low_parts` lists numbers far too low below a marked total that is far too low as well. `survey_ruled_out_zeros` lists zeros that another answer of the same office rules out, by the pairs of questions in `survey_zero_pairs.csv`, zeros in a list whose total leaves room for the number that the office usually gives, and zeros among mail ballots where even the office's lowest share in its other surveys would make 20 or more. `survey_state_files` compares registered voters and ballots with the counts that 14 states publish themselves by county or town, and lists differences over 5% and marks that the state's file speaks against. `survey_state_totals` adds up the ballots of each state whose offices all gave a number, and lists states more than 2% away from the state's own total. A rule of `survey_unmarked_numbers`, `ways_fit_official_count`, adds up the ways of voting where we show a state's own count, since they may not make more than it. `survey_town_votes` compares the ballots of five New England states with the votes in each town, by way of voting too in Rhode Island, and lists towns with fewer ballots than votes or far more. `survey_crossed_answers` looks for two offices that hold each other's number in one of two questions that the state's other offices answer alike, as happens when one of two joined lists was sorted differently. `answers/assets/state_files.csv` holds the result that the website shows; add a line when the comparison changes. `survey_errata` compares each figure in our explanations with the number that the office filed. `quality` in each contract holds the rules.

Each row it names needs an answer:

- **The number is wrong.** Add it to `answers/assets/corrections.csv`, with a line in `upstream_errata.csv` that says which places it is about and what it marks. The website then shows it as filed, marked as inconsistent, with the evidence for that place, and the tables keep it out of rates and totals. Write the evidence as one general sentence, then `Place (what was filed, what it conflicts with)` for each place, separated by semicolons, so that each page can show its own part. Name every place with its own numbers, not a few examples: a test checks it, unless the error is about a whole state. A number from outside the survey needs the name and address of its file in `source_reference`, in the form `name, address`. Compare it with a second source before you mark anything because of it: the vote files have mistakes too. The column `basis` says how sure we are: `contradiction` when the filed numbers can't all be right, such as more ballots counted than came back, and `judgment` when we judge the number to be wrong, such as one far from the office's other years. The website tells readers when a mark is our judgment. If one number can't be larger than another, add the pair to `sources/survey_limits.csv`, and every office and state is checked for it.
- **The number only sits on another place's row.** Add a line in `sources/survey_moved_rows.csv` that puts it back. If it has a mark, move the mark's lines from `corrections.csv` and `upstream_errata.csv` to the files of the same names in `answers/assets/until_release/`. If it has none, add one there: the filed number is wrong on the website too. The website reads its marks from here but its numbers from the live tables, so the mark has to stay until the corrected table is released. `scripts/unmarked_changes.py` names each number without one, and the survey check runs it. After that release, a test of the website fails until the two files are empty again.
- **The federal file lost the number**, because another place's sits on its row. Add a line in `upstream_errata.csv` with the mark `answers_lost`. The scorecards then don't count it as left out.
- **The survey's own form filled in "not available"**, because another office gives the number. The EAC's 2024 report lists these cases (page 270, "Other Pre-Fills"). Add a line in `upstream_errata.csv` with the mark `filled_in`. The scorecards then count the question as one that doesn't apply. When a state has both a statewide `filled_in` line and a line naming a separate office (such as Maine's `UOCAVA-ME` row, `places=23`), `filled_in_answers.sql` excludes the named office from the statewide line so its own "not available" answers still count.
- **The number is right**, or is settled some other way. Add a line with the reason to `sources/survey_answers.csv`.

## Privacy

Some public files list single voters. `read.py` refuses any file or query with a column such as a birth date, a voter ID or a last name. If a refused column turns out not to be about a voter, such as a flag for voter ID laws, list it under `"not_personal"` and leave it out of `"columns"`. The same setting opens a public survey that has a column such as a birth year, once the owner of this repository has agreed to use that file. The column is left out of `"columns"`, so it is never read. To keep it, list every value it may hold, as in `"only_values": {"voter_id": ["none", "strict_photo"]}`. Any other value stops the build. For data services that hold voter rows, the contract must say what to group by, so the publisher's server sends only totals. `"where"` keeps only some of its rows.

## Test

```sh
uv run pytest
uv run docspec --limits limits.json test-functions --catalog functions
```

Every pull request runs both, and builds the answer tables from the public sources.

## Answer tables

| Path | What it holds |
| --- | --- |
| `answers/sources.json` | Each source file: where to find it, and the type of every column the SQL reads |
| `answers/tables/` | One SQL file per table. Its first lines say what the table is for |
| `answers/contracts/` | One contract per table to publish: its columns, what each one means, the key that sorts it, and the rules its rows must meet. Two more hold the rules for many tables at once. `answers.ddk.json` lists them all |
| `answers/checked_answers.csv` | The reason for each row that a rule names and that is right, or that is known to be wrong |
| `answers/assets/` | Reference lists that no publisher has as a file |

`answers.py` reads the sources that `ddk run` built and, for the rest, today's published files. Many sources are not public, so without `--allow-missing` the build stops and names them. On a computer that has them, name their folder with `--data FOLDER`. A table that `ddk run` built is always used before an older file.

Write a rule once. One about a column that many tables share goes in that column's file in `shared/`. One that compares tables, or counts the same way in many of them, goes in `numbers_by_state` or `values_by_place`.

A source with `made_by` in `sources.json` is still a finished file that older Python made. `made_by` names the script, which you can read or run in [eavs_clc at commit 652605c](https://github.com/mikewolfd/eavs_clc/tree/652605c73ae9f08d34584ef36ab6b68e43ac17a0), the last one to hold them all. `not recorded` means that no code for the file was ever saved. To replace one, add the source to `sources/` and delete its `made_by`.

To add or change a table:

1. Put new source files in `sources.json`. A column is a type (`year`, `state`, `county`, `number`, `text`, `label`, `flag`, `yes_no`, `date`), or a type with the names it goes by in the file.
2. Write `tables/NAME.sql`. Read sources and other tables by name.
3. For a table to publish, write `contracts/NAME.json` and list it in `answers.ddk.json`.
4. Compare the result with the last one: `uv run ddk compare OLD NEW`.

When every table is built, `answers.py` runs the rules and stops, naming each row that looks wrong. Correct the number, or give the reason in `checked_answers.csv`. With `--allow-missing` it names the rows and doesn't stop, since a missing file leaves numbers empty. It names all of them, so compare the list with the one from before your change: a new row is a real gap. Without it, each rule names at most 20.

The rules find what a comparison with the last release can't, since the mistake was there from the start:

| Rule | What it finds |
| --- | --- |
| `row_count` | A table that is empty, has lost many rows, or, for a list of places, has the wrong number of them |
| `COLUMN:known` | A word that is not on the list for its column |
| `COLUMN:fits_counts` | A rate that is not what the counts beside it give |
| `fits_dim_...`, `state_fits`, `every_state`, `seats_unchanged`, `connecticut_towns` | A code, state or district that doesn't match the lists of places |
| `averages_in_range` | An average outside its lowest and highest number |
| `adds_up_jurisdictions`, `fits_mart_4` | A number that differs from the table it comes from |
| `date_in_its_year`, `years_fit_list` | A date outside the row's year, or a first or last year that isn't in the row's list |
| `every_state_and_year` | A state with no row in a year |
| `every_county` | A county missing from a state that has others |
| `places_still_there` | A town or district that has lost its row since the last election |
| `same_newest_year` | A table that stops an election before the others |
| `numbers_still_there` | A column that a state filled in the last two elections, and is empty now |
| `same_in_every_table` | A number that two tables give differently for the same place and year |
| `state_total_fits` | A state's total that is 8 times too high or too low for its other years, or is 0 where the state gave no answer |
| `not_far_above_before` | A number far above the column's largest one in earlier elections |
| `place_fits_its_past` | A place whose voters, ballots or poll workers are far from their usual number |
| `mail_rejections_fit` | A county that rejected 3 in 10 mail ballots or more |
| `removals_fit` | A county that removed half its voters or more |

A rule that fits many tables is written once. For it, `answers.py` turns the columns of every table with years into rows of two more tables, which are not published: `numbers_by_state` adds up each column by state, and `values_by_place` holds the columns that two tables share. Their contracts hold the rules. Most of them cover a new table without any more work.

In `checked_answers.csv`, `table`, `years`, `state_abbr` and `item` can each hold a list with spaces, or `all`. `item` is the column or the place. Name only what the rule found: the build also stops at a part of a line that no row needs. Say "Not corrected yet" where the published number is still wrong.

Keep the short list on the left of a join, since DocSpec holds that side in memory. When a join compares some columns with `IS NOT DISTINCT FROM`, use it for all of them, or the join is slow.

## Publish

The [Data & Democracy catalog](https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json) and [vote.civictechdc.org](https://vote.civictechdc.org) read what this publishes:

```bash
uv run python publish.py                # rehearse: publish, then go back, with nothing online changed
npm --prefix site run test:release      # test the website with the rehearsed release
uv run python publish.py --publish      # make it live
uv run python publish.py --replace FILE.parquet   # also correct a table made elsewhere
uv run python publish.py --restore ID   # make an earlier release live again
```

Each release is the live catalog with the tables in `out/answers` put in their place, and with the survey's `timeseries`, `eavs_geo_bridge`, `survey_changed_values` and `survey_changed_words` when `ddk run` left them in `out/data`. Tables made elsewhere are carried over with their files, and `wording.json` gives them plain names. For every table, `wording.json` also holds the warnings that visitors read and the publishers it was made from, and `publishers.json` holds each publisher's address and license. Our own work on the tables that we compile, those built here or made from several sources, is under CC BY 4.0 (`own` in `publishers.json`). Each source's own terms still apply to its data. `columns.json` describes the columns whose contract says nothing about them. A column that neither the publisher nor our own code explains stays without a description. The website shows this text from the catalog and has none of its own, so a new table needs an entry. `retired` in `catalog.json` lists the tables that we stopped publishing, and why. A new release leaves them out, but their files stay online. A changed file gets a new address, so earlier releases keep working. Before the switch, every file is checked against its contract and read back. The switch stops if someone else published in the meantime.

`plain_words.json` turns descriptions that were written for analysts into plain words. It lists each old text with the new one, so a description that you change in a contract is published as you wrote it. Under `columns` are the columns that need a text of their own, because they share an old text that means something else elsewhere.

`questions.json` holds the questions that the catalog answers, and where to start on each. Each release puts these words in place of those carried over, and names the tables under a question by their own titles. A new question needs an entry.

A release stops, in a rehearsal too, in five cases:

- **The tables aren't from a finished build of this version.** When every table is built from every source and passes the rules, `answers.py` leaves `out/answers/finished.json` beside them, with their checksums and one of the code that made them. Copy it along when you move the tables.
- **A rule names a wrong row.** The rules run again on the files about to be published.
- **A survey table is new and its rules haven't passed.** `ddk run` for the `survey_` tables, as in `.github/workflows/survey.yml`, makes the survey tables and checks them. A release takes only the ones that the last complete run made with today's rules and lists.
- **Any value differs from the live table.** Two builds of the same sources give the same numbers, so a difference is a correction or a mistake. The stop names each column, state and year with changed values, and says which of them lost a state, went blank or moved an average by over 20%. Tables made elsewhere get only those last checks. If the change is meant, give its reason in `expected_changes.json`, in the form that `ddk compare --accept` reads: `{"TABLE": {"base": "SHA-256 of the live file", "file": "SHA-256 of the new one", "accept": [{"rule": "IMPACT-DATA-CHANGED", "column": "...", "group": {"State_Abbr": "GA", "Year": 2008}, "reason": "..."}]}}`. The message gives both checksums. Leave out `group` to cover every state and year. Reasons count only for those two files. After another build, read the changes again before you write its checksum, and clear the reasons after publishing.
- **No link reaches a table.** The graph that connects our catalogs leaves such a table out without a word. Add a link to `linked` in `catalog.json`.

The rehearsal leaves the whole release in `out/rehearsal`. The website's own checks read the release that is live, so a table can be right and still break a page once it is released. `test:release` runs those checks with the rehearsed files before anyone sees them. Only when they pass does `--publish` go ahead, and only with exactly that release: it gives the release the time of the rehearsal, so the same files and texts get the same number. If anything differs, or another release went live in between, it stops and you rehearse again. `--restore` needs no rehearsal. With `DAD_REHEARSAL_DIR=../out/rehearsal`, `npm run dev` and `npm run build:static` in `site/` show the pages too. `--publish` and `--restore` need the storage keys named at the top of `publish.py`. `catalog.json` holds the addresses.

## Website

The site at <https://vote.civictechdc.org> is in `site/` (React with TypeScript) and reads the published catalog. It runs in two ways, with the same code and the same numbers:

- **With a server:** in `site/`, `bun install`, `npm run build`, `npm start`, then open <http://localhost:3000>.
- **As plain files:** `npm run build:static` writes every page to `site/dist/site`, and `npm run serve:static` shows it on <http://localhost:4173>.

The live site is the second kind. [vote_dad](https://github.com/civictechdc/vote_dad) builds it from this repository every day. Browser tests are in `site/e2e/`. The scripts in `site/scripts/` update the ZIP code search and the list of districts in each county.

The design it was built from is in `site/design/`.

## Tools

Each has its own README, settings and tests.

- `tools/wait_time_poller/` saves the live waiting times that counties post on Election Day. It is not running yet.
- `tools/voter_panel_partner_kit/` lets a group that holds voter files count how many voters each county added and removed, without sharing anything about a voter.
- `tools/nc_mail_arrival/` counts when North Carolina mail ballots arrived by county and race, hiding any group small enough to identify a voter.
- `tools/survey_error_evidence/` builds a spreadsheet tracing whether wrong numbers in the federal election survey came from joining scripts, single-year files, or the offices that filed them.
- `tools/r2_silver_intake/` turns raw files in the private election archive into checked Parquet tables, audits them for privacy and data problems, reconciles the archive manifest, and publishes verified releases.

## Known wrong survey numbers

`answers/assets/corrections.csv` lists survey numbers that conflict with other records. To mark one, add a line there. The tables and the website read the same file. `jurisdictions` keeps the listed numbers as filed and marks them, so read the table that fits what you are adding up:

- `town_offices` for one office
- `county_rows` for a county
- `state_rows` for a state

They differ because two towns' swapped numbers are wrong for each town but still add up for the county.

A total is empty when offices with over a tenth of the county's or state's voters gave no answer. A Wisconsin city that crosses a county line counts in the county where most of its people live, which `sources/split_cities.sql` works out from the Census.

`answers/assets/table_corrections.csv` fixes values in other tables, such as a voting law, each with a source. A line names the table, the rows, the wrong value and the right one, and the build stops when no row needs it any more. The website has its own `site/src/data/table_corrections.csv`, only for tables that aren't built here.

One rule covers what no list could: zero ballots from a place with 30 or more registered voters is an unanswered question, so `jurisdictions` leaves it empty.

## Where Maine's townships are

Maine reports absentee ballots for hundreds of townships that no survey row names. `answers/assets/maine_places.csv` gives the county of each one. It comes from the state's own map of [towns and townships](https://services1.arcgis.com/RbMX0mRVOFNTdLzd/arcgis/rest/services/Maine_Town_and_Townships_Boundary_Polygons/FeatureServer/0) (`METWP24P`), read on 2026-12-23, plus six names from the U.S. Geological Survey's place names (`GNIS`).

## License

The code is copyright 2026 Civic Tech DC, under the [GNU Affero General Public License, version 3](LICENSE) only. You may use and change it. If you share a changed version, or run one as a website or service, you must offer its users your code under the same license. Parts that began in [eavs_clc](https://github.com/civictechdc/eavs_clc) also keep their [MIT notice](LICENSES/eavs_clc-MIT.txt).

This is about the code. The tables we made are [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): reuse them with credit to Civic Tech DC. Each source's own terms still apply to its data.
