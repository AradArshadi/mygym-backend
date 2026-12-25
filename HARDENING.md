# Backend verification and hardening

The immediate milestone is a reliable foundation for Iran-first gym memberships
and paid single-entry visits. The gateway provider remains open. Online payment
is required before paid pilot sales; this verification gate does not implement
payments, deployment or settlements.

## Phase 0.2 checkpoint — 8 December 2026

Local verification resumed from backend `34ab6d02cccfafceb6f55c992df2dc459a37f7d1`.
The backend, React and iOS directories have separate repositories. React and
iOS remained at `c21f14b8` and `ad2b79d9`. The repository and CI notes
in the historical sections below predate this checkpoint.

- The v1 schema now requires `weekly_target` on goal PATCH and no longer
  emits `PatchedWorkoutGoalInput`. Workout duration uses the PostgreSQL
  integer bound explicitly, so the artifact is identical under SQLite and
  PostgreSQL. Strict generation and byte comparison passed on both. Customer,
  business, administration and diagnostics exports validated with 38, 24, 10
  and 16 operations respectively.
- Existing booking and review routes now reject malformed IDs, ratings and
  datetimes without server errors and preserve duplicate `409` responses.
  The existing Phase 1 tests were retained and their schema assertions now
  follow the v1 inline response shapes. The public gym detail schema specifies
  exactly 24 popular-time buckets.
- Python 3.12 with the checked-in hash-locked dependencies passed 138 SQLite
  tests (9 PostgreSQL-only skips), 147 tests on disposable PostgreSQL 16.16,
  and a separate run of all 9 PostgreSQL concurrency tests. Both migration
  drift checks and Django's production configuration check passed. The
  dependency audit found no known vulnerabilities after matching CI's
  pip 26.3. No new migrations. Hosted CI uses PostgreSQL 18 and needs a fresh
  run against the reviewed commit.

### JCC-001 pre-freeze tooling

Package `0.1.0-rc.2`, manifest SHA-256
`fa430102b11770f1b66d1d26921f5eb4261ee180ff54ee377a72ae98f0a23793`.
All package checksums matched. The supplied validator ran all A1–A11 and
X01–X09 fixtures, with 34 operations covered and 2,077 passing assertions.
The external non-JSON response case remains outside component validation.
`openapi-spec-validator` 0.9.0 independently accepted the complete OAS
3.1 document. Fixture assertions are static and do not establish service behavior.

- **TypeScript** — `openapi-typescript` 7.10.1 with
  `--default-non-nullable false` compiled under strict TypeScript. Probes
  confirmed string IDs and decimals, nullable and omitted inputs, literal
  result variants, conditional and idempotency headers, ETags, replay flags,
  and typed 409/412 error bodies. The generator's default configuration
  incorrectly made optional workout fields with defaults required.
- **Swift and Kotlin** — OpenAPI Generator 7.18.0 rejected the document in
  strict generation. Diagnostic generation isolated a second problem. Both
  emitted workout types without required client ID and timestamps, and
  represented nullable IDs as generic JSON values or `Any`. Swift
  type-checking against the iOS 27.1 SDK also rejected an invalid regex escape
  in the generated asset model. A Kotlin compiler probe rejected the
  unresolved generated `AnyOfLessThanGreaterThan` import in `ResultInput0`.
  The full Gradle attempt timed out. The candidate itself was unchanged.
- Existing React and Swift continue to use v1 cookies and CSRF. Swift's
  weekly-goal mutation supplies `weekly_target`. Its dynamic v1 JSON model
  and React's v1 numeric IDs provide no evidence for v2 string-ID support.

### Isolated Preview checkpoint

After authorization, use an access-protected Preview with a disposable
PostgreSQL database, synthetic identities, distinct secrets and a temporary
probe on the same Python routing stack. Record commit, runtime and region.
Exercise the supplied 1,000-set workout, 500-prescription plan and detail
specimens, then test UTF-8/escaping variants around the candidate 2 MiB
boundary. Record exact serialized byte counts, status, content type,
response headers, request IDs, response size and elapsed time. Distinguish
platform ingress rejection from application rejection. Verify configured
runtime and database timeout headroom under isolated concurrent requests.
Later authorized v2 runtime tests must verify no partial write, exact
replay, and pagination/compact detail under those measured limits. Remove
the probe with the Preview. Leave size-sensitive limits open until reviewed.

Next checkpoint requires a reviewed backend commit and green hosted CI,
isolated Preview approval, acceptable native mapping evidence, acknowledgement
of this exact rc.2 by both workstreams, and explicit freeze and T1 approval.

### Final Gate 0 closure evidence

- The configured GitHub origin is `AradArshadi/backend`. Its
  `rc/gate-0` branch was verified at
  `01e78c572279010afbcbda31c446becf67c38555` with the regenerated v1
  artifact included. The hosted backend workflow targets PostgreSQL 18.
- Temporary Swift Codable and Kotlin sealed DTO adapters compiled and
  serialized the same JCC workout fixture. Swift also type-checked against
  iOS 27.1 targeting iOS 17. Both round trips validated against the
  unchanged OpenAPI 3.1 schema and preserved the required identity and
  timestamp fields, maximum signed-bigint string ID, decimal scale,
  explicit null load, and all three result types. Transport probes
  checked conditional and idempotency headers, ETags, replay markers
  and typed 409/412 error fields. Strict TypeScript probes passed again.
- The dropped fields, invalid Swift regex escape and unresolved Kotlin
  type came from OpenAPI Generator 7.18.0 diagnostic output. The Kotlin
  adapter compiled with the installed compiler and Gson, outside the
  timed-out Gradle build. No contract discrepancy was found in the
  exercised mappings. These probes are isolated tooling evidence for
  the tested shapes, prior to client integration.
- Preview is blocked. The linked Vercel project lists database variables
  shared across Production and Preview. No separate database and
  credentials were verified, so ingress, response, timeout, routing,
  HTTPS, database and security limits remain unmeasured.

### T2 local schema checkpoint

- T1 base: `55cac5a471f1543462edfd47ce6e1db1597437f0`. All six catalogue
  routes matched the candidate in authenticated runtime probes. The v1
  DRF schema intentionally covers the existing v1 surface. It does not
  discover the Django v2 views.
- `openapi/mygym-v2-local.yaml` projects the six T1 and eleven T2
  operations from JCC-001 rc.2 using the mounted routes. The candidate's
  internal wire version remains rc.1. The profile includes preferences
  GET only, as timezone editing belongs to T4.
- The candidate's weighted prescription input references the fixed
  three-place `DecimalOutput` schema, while the general decimal-input
  rules allow one to three places. The implementation uses the candidate's
  fixed-scale request field without changing the source contract.
- T2 accepts only materialized commands with a generation, idempotency
  key and any required strong ETag. Durable local intent and dependency
  resolution remain client-side under FFCR-01. The 2 MiB application
  request limit and local database lock handling do not establish Vercel
  ingress, response or timeout limits.

## First implemented slice

Customer API and legacy cancellation now use one atomic service and revoke only
the access granted by the cancelled booking. Customer/owner cancellation URLs are
distinct. Legacy owner/control actions refuse closed-booking reopening and make
repeated confirmation a no-op. Existing booking-cancellation semantics remain;
financial refund rules are not implemented by this change.

Local verification on 30 October 2026: **104 backend tests passed**, including
16 new cancellation/state regression tests. Django checks passed and migration
drift detection reported no changes. Verification used an isolated in-memory
SQLite database. This does not establish MySQL concurrency or deployed behavior.
No live database migration, historic-data repair or deployment was performed.

## Repository boundaries

In the current workspace, `backend/` has its own Git repository. The sibling
`frontend/` and parent planning documents are outside that repository; neither
the workspace root nor `frontend/` currently has a Git repository. The canonical
React source is `frontend/src/`.

`.github/workflows/backend-checks.yml` is relative to the backend repository
root. A clean checkout of that repository must work independently of sibling
folders, so this workflow checks only Django. It does not verify the React app
or the combined customer-to-reception journey. Establish the frontend's source
control and CI boundary deliberately before adding a full-stack release job.

## What the backend gate checks

The workflow installs Python 3.12, MySQL client build dependencies and
`requirements.txt` on Ubuntu, then runs:

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --noinput
```

It uses test settings, a disposable SQLite filename and in-memory email. The
existing settings force Django's test runner to use an isolated in-memory SQLite
database when `USE_SQLITE_FOR_TESTS=True`. No deployment secrets or live database
credentials are required. The migration command reports missing migration files;
it does not apply migrations to the developer or production database.

This workflow is new and **has not yet been executed on GitHub**. It will run
after these files are committed and pushed to a GitHub repository with Actions
enabled. A green run should be recorded with its commit and run URL. Configuring
it as a required pull-request check is a separate repository setting.

The action versions and configuration were checked against the official
[checkout](https://github.com/actions/checkout) and
[setup-python](https://github.com/actions/setup-python) documentation. The job
uses read-only repository permissions and does not persist checkout credentials.

The gate does not establish production readiness, production-database locking
behavior, deployed end-to-end correctness or physical-device compatibility. It
does not enforce a warning-free OpenAPI schema; that baseline needs a separate
review first.

## Run the same checks locally

Run from the backend repository root in an activated Python 3.12 virtual
environment. Use the repository's existing virtual environment where appropriate.
On Ubuntu, installing `mysqlclient` from source requires `build-essential`,
`default-libmysqlclient-dev` and `pkg-config`, as installed in the workflow.

PowerShell:

```powershell
python -m pip install -r requirements.txt
$env:ENVIRONMENT = 'test'
$env:DEBUG = 'True'
$env:DB_ENGINE = 'sqlite'
$env:DB_NAME = 'validation.sqlite3'
$env:USE_SQLITE_FOR_TESTS = 'True'
$env:EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --noinput
```

POSIX shell:

```sh
python -m pip install -r requirements.txt
export ENVIRONMENT=test
export DEBUG=True
export DB_ENGINE=sqlite
export DB_NAME=validation.sqlite3
export USE_SQLITE_FOR_TESTS=True
export EMAIL_BACKEND=django.core.mail.backends.locmem.EmailBackend
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --noinput
```

The explicit environment values override a local `.env`, including a configured
MySQL database or an invalid inherited `DEBUG` value. Django's checks may open
the separate `validation.sqlite3` file; tests use their own in-memory database.
Use a separate shell for validation, or clear these variables before running the
application with its normal environment. Do not apply these test settings to a
deployed service.

For the sibling frontend, run these independently from `frontend/`:

```sh
npm ci
npm test
npm run build
```

These commands remain local frontend verification until its source-control and
CI arrangement is established. The build includes the existing UI contract and
TypeScript checks.

## Next hardening slices

1. **Cancellation and access consistency.** Cover customer, owner/admin and
   reachable legacy paths. Cancelled access must not remain usable, and cancelling
   one booking must preserve unrelated memberships. Verify retries and duplicate
   entry against the intended production database where locking differs from
   SQLite.
2. **Production configuration tests.** Fail closed on production debug mode and
   unsafe secrets/host configuration. Review HTTPS, secure cookies and trusted
   proxy settings together. The development `.env.example` explicitly disables
   several HTTPS switches and therefore overrides their production defaults when
   copied unchanged. Prepare an explicit staging configuration and run
   `python manage.py check --deploy` against it.
3. **Repeatable staging release.** Choose a primary hosting path. Define React
   root/SPA routing, Django `/api/`, persistent media storage, TLS and a controlled
   migration/release step. The current Docker entrypoint and Procfile run
   migrations and static collection on startup; the frontend build is separate.
   Add non-sensitive liveness/readiness checks and rehearse the real cross-role
   flow without exposing private details in health responses.
4. **Recovery and error visibility.** Rehearse restoring both the database and
   media into a separate environment, recording the backup, restore result and
   recovery steps. Existing backup instructions are not evidence of a successful
   restore. Verify error reporting, request correlation and a support route.
5. **Abuse controls across deployment workers.** Review authentication,
   registration, uploads, booking and QR endpoints. The current login throttle
   uses Django's default process-local cache; multi-worker deployment needs a
   deliberate shared-cache or proxy-level strategy. Redis is an option, not a
   prerequisite for beginning hardening.

Keep the present monolith. MySQL support and transactional services already
exist; introducing microservices or replacing the database is not required for
this milestone. Dependency pinning and repeatable upgrade checks should follow
the initial gate; `requirements.txt` currently contains version ranges.

Build the later payment foundation around explicit currencies, immutable order
and commission snapshots, separate payment/fulfillment state, idempotent
verification and recorded refunds/settlements. Provider-specific integration and
live charging remain later release gates, after the merchant arrangement and
gateway are selected.

## T3 workout execution and activity verification (2026-12-25)

The local working tree on `dev/t3-workout-engine` at `2b2ac4c` contains eight
opt-in T3 routes for workout execution, manual sport activity, history,
previous performance and legacy notes. V2 writes persist the canonical event
and its v1 projection in one transaction. Explicit v1 REST and HTML workout
creates have an opt-in transactional bridge. Workout-log admin writes are
disabled when the bridge is enabled. Existing v1 readers remain authoritative.

| Verification | Result |
| --- | --- |
| SQLite regression | 159 passed, 20 PostgreSQL-only tests skipped. |
| Disposable PostgreSQL regression | All 179 passed, including independent-connection workout and manual activity races, projection rollback and restartable reconciliation with checksum replay. |
| PostgreSQL migration rehearsal | Clean apply, fitness rollback from 0003 to 0002, reapply and migration drift check passed on a fresh disposable database. |
| JCC-001 rc.2 package | All 34 checksums matched. Static validation ran 2,077 assertions with zero failures. The proposed OpenAPI 3.1 document and local v2 profile passed document schema validation. |
| API artifacts | Strict v1 generation matched the tracked artifact after explicitly preserving v1 route tags. Local v2 generation matched the tracked profile of 25 implemented operations. |

The PostgreSQL CI database uses the `t3_` prefix required by the reconciliation
command's disposable-database guard. The first local run using a generic
database name failed that guard. The corrected configuration passed the full suite.

The reconciliation command runs with writers paused against a disposable
loopback PostgreSQL test database, returns a source checksum and restart
checkpoint, and checks already-linked rows before continuing. Unknown provenance
remains `UNCLASSIFIED`. Verified demo workout rows are excluded by owner namespace,
source and fixture note. Canonical cutover remains gated.

### T3 local acceptance closure

- Authenticated, CSRF-checked writes through both legacy REST mounts, the HTML
  form and both v2 creates produced five source rows, five canonical events
  and five links with exact owner and time. A 601-second manual event
  projected to 10 legacy minutes.
- Admin add, change, individual delete and bulk delete were blocked with dual
  write enabled. Demo seed and reset created and removed exactly two demo
  workout rows and preserved a manual row carrying the same note. Cleanup now
  uses the same source marker as reconciliation. Direct deletion of a linked
  workout was blocked. Whole-account deletion removed all five logs, their
  activities and links. Fitness migration 0004 uses Django RESTRICT to permit
  the coordinated cascade. Attendance completion and the diagnostic command
  have no WorkoutLog write path. The recovery script produces isolated fixtures.
- A PostgreSQL snapshot populated at fitness 0002 migrated to the current
  schema with every original field intact. Six synthetic historical logs
  covered three accounts, manual, session, imported and demo provenance,
  a zero-minute row, long notes and timestamps at the autumn DST transition.
  A subsequent bridged write brought the source set to seven rows. Reconciliation
  with batch size two retained six unique links and excluded the verified demo
  fixture. The first pass added three links. Full replay created zero and
  preserved checkpoints, SHA-256 digests, source fields and canonical fields.

| Synthetic account | Legacy rows / minutes | Canonical recorded rows / minutes | Eligible exercise | Attendance only | Unclassified |
| --- | --- | --- | --- | --- | --- |
| First | 3 / 90 | 3 / 90 | 1 / 45 | 1 / 15 | 1 / 30 |
| Second | 3 / 32 | 3 / 32 | 1 / 12 | 0 / 0 | 2 / 20 |
| Demo | 1 / 35 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |

All eight operation definitions matched JCC-001 rc.2 at their exact methods
and paths. HTTP tests covered create, list and detail for workout executions
and activities, previous performance, and legacy notes, checking response
schemas and required headers. All 11 focused PostgreSQL tests passed, followed
by all 182 tests in the full PostgreSQL regression. The two writer tests also
passed on SQLite, and migration drift was clean.

Local acceptance is complete and T4 development can begin. Hosted CI,
production reconciliation and ingress measurement remain release gates.


### Legacy fitness paths to reconcile before cutover

| Path | Current behavior |
| --- | --- |
| `api/views.py`, `api/serializers.py`, both REST URL mounts | User-scoped list and create. The serializer assigns MANUAL. |
| `fitness/views.py` and `fitness/forms.py` | HTML manual write, recent workouts and history. |
| `fitness/admin.py` | The dual-write flag blocks add, change, delete and bulk deletion. |
| `analytics/demo_seed.py` and reachable demo tools | Creates and deletes demo workout rows by fixture provenance. |
| `WorkoutLog.user` | Whole-account deletion cascades to logs, canonical events and links. |
| `fitness/services.py`, `api/customer_views.py`, compatibility `api/react_views.py` | Workout and minute aggregates, calendar, goal/streak inputs and profile data. |
| `fitness/management/commands/debug_workout_activity.py` and recovery scripts | Diagnostic reads and isolated synthetic fixture writes. |
| `bookings/services.py` | Completing attendance keeps its own records and does not create WorkoutLog rows. |

Keep v1 reads authoritative while closing these paths. Before any legacy backfill, either pause writers in the isolated rehearsal or implement the transactional bridge for surviving production writers, including admin and demo behavior. Backfill by source PK with exact link and checksum reconciliation. Never infer fitness activity from attendance.

## T4 statistics and personal scheduling (2026-12-25)

Local implementation is on `dev/t4-statistics-scheduling` at the T3 closure
baseline `859261c`. Both T3 commits are present and all 34 rc.2 package
checksums matched. The v2 profile now exports 31 operations. T4 adds
statistics, reporting-timezone PATCH, and schedule list, create, detail and
PATCH. The existing workout upload can complete a scheduled occurrence.

- Statistics uses one read-only repeatable-read PostgreSQL snapshot and
  counts eligible canonical activity once. It uses actual local start dates,
  keeps sport and selected range independent of the global ISO week and
  streak, excludes future starts, and retains exact seconds and separate
  legacy provenance counts. The existing v1 goal remains the source of the
  target. Fitness migration 0005 blocks invalid historical targets for
  reviewed repair. It leaves values intact.
- A personal occurrence pins a published plan version and day. Database
  constraints enforce retained UUID identity, one active occurrence per
  version/day/date, and one effective execution per completed occurrence.
  Schedule writes and workout completion reuse the account generation and
  idempotency transaction. Completion records both the historical occurrence
  link and the effective execution pointer. MISSED is computed in the
  original timezone on list, with a stable detail ETag at midnight.
- `T4_STATISTICS_ENABLED`, `T4_SCHEDULING_ENABLED` and
  `T4_PREFERENCES_ENABLED` default off and inherit non-production gates.

| Verification | Result |
| --- | --- |
| Disposable PostgreSQL regression | All 189 passed, including independent connections racing a skip against completion. |
| SQLite regression | 167 passed and 22 PostgreSQL-only tests skipped. |
| T4 HTTP cases | Response schemas and required headers checked for all six new operations. Covered account isolation, stale revisions and generation, same-key replay and expired-receipt recovery, reschedule and completion, duplicate occurrence rejection, signed pagination, DST gaps and folds, midnight MISSED and stable detail ETags, fall-back across midnight, goal/streak, future starts, and canonical counting versus legacy projections. |
| Migration rehearsal | On disposable PostgreSQL at fitness 0004, a synthetic target of 15 blocked 0005 and was preserved. After an explicit fixture repair to 3, 0005 applied, rolled back to 0004 and reapplied with the historical log and target intact. Migration drift was clean. |
| Contracts | Strict v1 generation and the local v2 export both matched tracked files byte for byte. All 31 local operations matched rc.2. Standalone openapi-spec-validator 0.9.0 accepted v1, the rc.2 document and the v2 profile. |

For a populated environment, disable T4 flags for operational rollback so
acknowledged schedules and execution links are preserved. Hosted CI and client
Home, pending-outbox and refresh behavior remain integration checks. Production
goal and canonical reconciliation review and ingress verification remain release
gates. Correction-driven restore and replacement are T5 scope.
