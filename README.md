# dad_data

Election data tables built from contracts, SQL and settings.

Tables that use only the federal election survey (EAVS) are built in [eavs_clc](https://github.com/mikewolfd/eavs_clc). Tables that use any other source belong here.

## How a table is made

1. A **contract** in `sources/` describes one source: where its files are, how to open them, and each column's meaning and SQL. It is an [ODCS](https://github.com/bitol-io/open-data-contract-standard) file, so the documentation is the thing that runs.
2. `read.py` downloads the files and reads them as text. It changes no values.
3. [DocSpec](https://github.com/Formspec-Labs/docspec-rs) runs the SQL and writes one Parquet file per table.
4. The rules in the contract, such as a required column, a unique key or a rate between 0 and 1, are checked on every build. A table that breaks one is removed and the build stops.
5. [Data Design Kit](https://github.com/mikewolfd/data-design-kit) checks the contracts and writes the catalog.

The answer tables, such as mail ballots, still get their SQL from a fixed version of eavs_clc. That folder moves here once every table in it matches the published one.

## Run it

You need [uv](https://docs.astral.sh/uv/) and Rust.

```sh
cargo install --locked --git https://github.com/Formspec-Labs/docspec-rs --rev da0b6ff docspec
uv run python build.py --answers mart_2_mail_rejection_lost_votes
```

Tables go to `out/`. Downloads are kept in `work/` and reused. Add `--refresh` to download them again.

## Add a source

Copy a file in `sources/` and change it. Most sources need no code.

- **Columns that many tables share**, such as the county code, are described once in `shared/`. Link to them.
- **A column with no SQL** is read from the raw column of the same name. Raw names are lowercase with underscores, and `%` becomes `percent`.
- **`number`, `whole`, `yes` and `county_key`** are shared calculations in `functions/`. Look there and in `docspec/functions` in eavs_clc before writing SQL that repeats.
- **County names** become Census codes with `"county": {"state": "PA", "name": "COLUMN"}`. A name that matches no county stops the build.
- **A new kind of file** needs one function in `read.py`.

## Privacy

Some public files list single voters. `read.py` refuses any file or query with a column such as a birth date, a voter ID or a last name. For data services that hold voter rows, the contract must say what to group by, so the publisher's server sends only totals.

## Test

```sh
uv run pytest
docspec --limits limits.json test-functions --catalog functions
```
