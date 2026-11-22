# ADR-0004: CSV/Parquet + DuckDB research lake; SQLite or Postgres later
Status: accepted
Decision: bars and ticks are stored as files (CSV now, Parquet next) and queried with DuckDB. No database server until a dashboard or multiple processes need one.
Why: zero ops on a Windows laptop.
