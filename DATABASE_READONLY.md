# ByteFlow database connector: safe local SQLite snapshot starter

Baseline a514535c3e3ed71654e31fbf58d214c2f85d9a77. Independent review patch.
No main, remote, real user database, credentials, or network changes.

```python
from byteflow.database_readonly import ReadonlySQLite
db = ReadonlySQLite("explicitly-selected-inventory.sqlite")
print(db.schema())
result = db.select("products", ["name", "price"], equals={"id": 4}, limit=10)
print(result.rows)
```

Use an offline, consistent, closed SQLite snapshot explicitly selected by the
operator. Do **not** use a live database with active WAL/journal or a file which
another process may modify. The read-only SQLite URI uses immutable mode for
snapshot reads without generating sidecars; it must not be used on mutable live
data. Files with active sidecars, symbolic/hard links, hidden or sensitive/profile
paths, unsupported extensions, non-SQLite headers or >512 MiB are refused.

The API supports ordinary tables, explicit projection of safe named columns,
and parameterized AND equality filters (including NULL); no SQL string API,
subqueries, joins, aggregates, views or virtual tables. BLOB columns and binary
values are refused. Sensitive-looking identifiers are filtered; this is not
content-based private-data classification. User-selected rows may still be
sensitive, so never automatically send them to a model or another party.

Security: SQLite mode=ro+query_only, trusted_schema disabled, authorizer denies
DML, DDL, functions, ATTACH, transactions and unapproved pragmas; only fixed
table_list/table_info introspection allowed. No arbitrary model authority.
Metadata limit 500 tables/200 columns per table, output 100 rows/20 columns,
8 equality filters, 4096 bytes per textual value and 64 KiB approximate row
payload; truncation marked. Two-second maximum query CPU progress budget.
No absolute guarantees against concurrent mutation, malicious SQLite parser
exploits or pre-existing sensitive values. Python SQLite 3.37+ needed for
table_list introspection; no external Python libraries.

## QA
11/11 focused real SQLite temporary-fixture tests passed. Each test verifies
original DB SHA256 unchanged and no sidecar created. Coverage includes
parameterized injection string, sensitive/ordinary schema, blocked view,
unknown/multi-statement input, authorizer-denied write/schema changes, ATTACH,
PRAGMA, load_extension and arbitrary function, read timeout using deterministic
clock crossing real progress handler, row/value/total payload limits, binary
refusal and symlink/sidecar/profile exclusions.

## Later work
Explicit PostgreSQL/MySQL connectors need operator-selected servers and database,
least-privileged read-only accounts, TLS/certificate validation, secret storage
outside model prompts, per-query statement timeout and output bounds. No remote
database discovery, network tests or credentials are part of this change.
A future typed model query-plan layer must only propose parameters and require
operator-authorized execution; no model-written raw SQL.
