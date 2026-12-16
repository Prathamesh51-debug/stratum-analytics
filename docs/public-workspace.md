# Public home, accounts, and customer PostgreSQL connections

The public home page opens without sign-in or dataset access. Its interactive
sample is illustrative browser-only data and makes no model calls. Upload and
database actions require sign-in. New users can create username/password accounts;
this is not email verification or OAuth. Public registration can be disabled with
`EDA_ALLOW_SIGNUP=false`. An operator must initialize the administrator first.

Public registration always creates an analyst, never an administrator. The
service caps public registration at 50 total accounts by default (`EDA_MAX_ACCOUNTS`),
and five attempts per source address per hour. Duplicate names remain unique
inside an atomic account transaction. Passwords require at least 12 characters,
are salted/hashed, and sessions use secure HttpOnly cookies in production.
New accounts use their own workspace; non-admin dataset growth is limited to
8 MiB per account, within the service's shared capacity. The shared free service
can still fill up before every account reaches that allowance.

AI requests are bounded both per account and by the owner's site-wide ledger.
`EDA_SITE_DAILY_CHAT_LIMIT=100` and `EDA_SITE_DAILY_TOKEN_LIMIT=1000000` are default
site-wide limits. Multiple accounts do not multiply the site's API allowance.
These are usage limits, not exact dollar caps; retries and failed requests can
consume provider resources, and individual in-flight requests can overshoot a
token threshold. Provider billing limits remain useful.

## Database API

Authenticated analysts can supply their own PostgreSQL DSN in HTTPS request
bodies. Never put credentials in URL query strings. Use a database role with
SELECT privileges only, preferably on a dedicated reporting replica.

| Endpoint | Body |
|---|---|
| `POST /api/sql/connection/test` | `{"dsn":"<your connection string>"}` |
| `POST /api/sql/schema` | `{"source":"postgres","dsn":"<your connection string>"}` |
| `POST /api/sql/query` | `{"source":"postgres","dsn":"<your connection string>","query":"SELECT ...","materialize":true,"name":"Analysis result"}` |

The API uses a fresh read-only transaction for each request, with five-second
statement and connection limits, a 1,000-row result limit, a result-size limit,
and bounded concurrency. Query validation blocks writes, locking statements,
server-file functions, and cross-database functions. Analysts cannot fall back
to the administrator's server-configured reporting DSN.
Existing administrator-approved connector profiles obtain their credentials from
the operator's environment and can still reach approved private databases. Their
internal trusted flag is not accepted in any user-supplied API request.

User DSNs accept only public IP destinations, approved PostgreSQL ports
(5432, 6543, 25060), and a restricted URI parameter set. Every DNS answer must be
public; the actual connection pins a validated address while retaining hostname
verification. TLS uses the system certificate roots and verifies the hostname.
Internal addresses, cloud metadata endpoints, Unix sockets, arbitrary libpq
parameters, certificate-file paths, and DNS rebinding to a private host are blocked.
User-supplied database operations are limited to 20 connection attempts per
account per minute, including failed attempts, with a bounded in-memory limiter.

Credentials are held in component memory and sent only to the backend for each
explicit operation. They are not put in saved queries, browser storage, reports,
or model prompts. Leaving the workspace, signing out, refreshing the page, or
pressing Clear credentials removes the entered value. A materialized result is
an ordinary private dataset; asking Luna about it sends selected data summaries
to OpenAI as with an uploaded CSV.

TLS and pinned-hostname behavior follow the official libpq connection controls:
https://www.postgresql.org/docs/current/libpq-connect.html

## Red-team limits and operational choices

- Username accounts have no email ownership verification or email password recovery.
  For a larger public launch, use verified identity and invitation/abuse controls.
- Registration limits behind a reverse proxy can group multiple users under one
  source address. Do not trust arbitrary forwarded headers to bypass this limit.
- Public IP checks prevent private-network access, but a stricter operator-approved
  hostname allowlist is appropriate for enterprise deployments.
- DNS resolution uses the host resolver; statement timeouts do not bound DNS latency.
- PostgreSQL read-only transactions cannot prove an arbitrary database's custom
  functions are harmless. Use an actually restricted reporting role and trusted
  views, not an administrator or owner role.
- This version supports publicly reachable PostgreSQL, not MySQL, SQL Server,
  private VPC connections, SSH tunnels, or arbitrary scanned-document ingestion.
- The app does not keep database connections or passwords across sessions. Saved
  encrypted connectors and secret rotation are separate future work.
- Shared storage, CPU, owner API budget, and free-host cold starts still apply.
  This release is a bounded hosted demo, not a claim of unlimited multi-tenant scale.
