# Statistics operations

## Runtime and ownership

Use Python **3.13.7**, `uv sync --frozen`, and `uv run tb-stats …`. The lockfile
pins transitive dependencies. Node 22 and `npm ci` install Wrangler for uploading
static assets; no JavaScript or TypeScript executes on requests.

All production calculation code is in `stats_pipeline/` and `tools/`. The latter
retains the existing telemetry SQL and metric calculations. `generate_json.py`
is a compatibility entry point; the complete pipeline uses `tb-stats collect`.
Do not run the old `amo-ops`/`athenatools` jobs alongside the new pipeline.

Legacy feature, add-on, platform and locale queries retain the production
version cohort through 140 in `legacy_telemetry_versions`. The 153 release is
still included in ADI/uptake and Glean MAU. Adding 153 to the legacy feature
denominator changes percentages without adding matching feature observations
in the current data; that requires a separate metric
migration, not an automatic release-list bump.

GitHub runs `process.yml` at **04:00 UTC**, processing the previous UTC day.
Weekly metrics retain their Sunday date anchors. `sumo.yml` also runs at 04:00,
independently, so an upstream SUMO failure does not prevent other publication.
SUMO retains its historical Pacific day boundary: at 04:00 UTC the preceding
Pacific day is still in progress, so it imports only through the last complete
Pacific day. It also requires the upstream refresh watermark to cover that day.
Collection jobs share a queue per namespace (`stats-collect-prod` or
`stats-collect-shadow`), serializing writes to each snapshot pointer. Website
publication uses separate `stats-publish-production` and `stats-publish-staging`
queues. Each uses `queue: max` with cancellation disabled, retaining up to 100
waiting jobs rather than replacing a pending job. A deployment acquires its
queue before restoring data, so it selects the latest validated snapshot.
GitHub scheduling is best effort; missing days are recovered from saved data.
The 32-day bound applies to daily Athena log processing;
the inexpensive SUMO CSV import fills all missing days in one invocation.

The scheduled workflow lives on `master`. Production static files come from
`prod`; staging comes from `stage`. Code pushes to those branches deploy the
chosen branch using the latest validated production data. Staging can read
production snapshots but cannot write production data or ATN handoffs.

## State layout

Bucket: `s3://thunderbird-stats-768512802988` (us-west-2), private, encrypted,
versioned, and TLS-only. Generated data does not produce Git commits.

| Key | Purpose |
| --- | --- |
| `prod/current.json` | Conditional pointer to the current validated snapshot |
| `prod/snapshots/<run>/manifest.json` | Immutable checksums, dates, revision and checkpoints |
| `prod/snapshots/<run>/files/*.json` | Complete website datasets, including historical files |
| `prod/sources/<run>/<day>.json` | Exact source log listing for provenance |
| `prod/atn/artifacts/<day>/<run>/*` | Immutable ATN inputs |
| `prod/atn/ready/<day>.json` | Validated ATN handoff, after snapshot commit |
| `prod/published/{production,staging}.json` | Last verified deployment per hostname |
| `shadow/*` | Isolated collection/validation state; no ATN publication |
| `scratch/<run>/*` | Isolated raw logs; deleted after use, two-day lifecycle fallback |
| `query-results/*` | Athena output; 30-day lifecycle |

Snapshots and handoff artifacts have no expiration policy. Each collection
component restores the current snapshot into a clean temporary directory and
commits its valid results independently. Failed observations retain their prior
values; other days and datasets can advance. A failed snapshot upload or
validation cannot advance `current.json`, and a conflicting writer cannot
replace a pointer it did not read. An interrupted deployment can retry the same snapshot
without repeating Athena. Query scratch uses unique tables in `stats_pipeline`,
never the legacy tables or the legacy scratch bucket.

New days require all 24 hourly log partitions, nonempty sources, and no objects
modified within the past 15 minutes. Every run checks source fingerprints for
the most recent seven days. A change reprocesses that date and recalculates
affected MAU coverage factors, preserving raw Glean counts. Failed dates are
saved in `checkpoints.daily.pending` and retried even after leaving that window.
When the daily limit is reached, recent dates have priority and older retries
rotate by last-attempt time so repeatedly failing dates cannot starve the rest.
Other older corrections require an explicit backfill.

Daily logs, MAU, add-ons, scalar telemetry, platforms, locales and SUMO have
separate collection jobs. MAU runs after daily processing and uses the latest
valid ADI observations even when part of that job failed. Daily ATN handoffs do
not wait for the weekly collectors. Within a component, failed dates/scalars
do not discard successful ones. Each job uploads `collection-report.json` and
fails explicitly if an observation failed; publication may still deploy the
valid partial snapshot. Daily publication runs as soon as the daily collector
finishes; a second publication picks up the weekly and MAU results. Ordinary
GitHub failed-run notifications remain the notice mechanism; this is not
independent freshness monitoring.

Discarded ATN row counts appear in both the component checkpoint and the
collection report. Invalid AUS aggregate dates/counts reject that ADI date
instead of silently reducing its total; other dates continue processing.

Only dependent work is held back: an ADI date requires both ATN version/app
aggregates and AUS counts; a MAU factor requires its weekday ADI window; an ATN
import requires all five verified files; indexing and per-date totals require
that date's committed import. Unrelated failures do not gate these operations.

## Manual collection and backfills

Use `gh workflow run process.yml --ref master -f namespace=shadow` to validate a
run without publication. For explicit dates:

```bash
gh workflow run process.yml --ref master \
  -f namespace=shadow -f start=2026-10-04 -f through=2026-10-10
```

After reviewing the result, use `namespace=prod` to process and publish. Do not
dispatch production collection from another branch. The `stats-processing`
GitHub environment permits only `master` and owns the processing OIDC role.
Break longer catch-ups into bounded ranges; the CLI accepts `--max-days` for
operator runs when a larger deliberate backfill is appropriate.
An explicit `--start` backfill re-queries all five ATN dimensions and creates a
new handoff revision even when source fingerprints are unchanged. The local
consumer still respects its configured first-day ownership boundary. Failed
forced dates retain that intent so scheduled runs retry the full correction
until both ATN artifacts and the ADI calculation succeed.

For local operator commands, authenticate to AWS and set:

```bash
export STATS_BUCKET=thunderbird-stats-768512802988
export STATS_PREFIX=shadow
uv run tb-stats collect --start 2026-10-10 --through 2026-10-10 \
  --refresh-week 2026-10-04 --data .state
```

`--refresh-week` reruns a complete Sunday weekly point for comparison. Historical
MAU raw values are not replaced. `GLEAN_API_KEY` is required when a missing MAU
point is due. Neither AWS access keys nor Cloudflare operator keys belong in
the repository or GitHub workflows.

For a credential check, add `-f verify_access=true` to a manual processing run.
It also reads a legacy telemetry partition in `us-east-1` and validates the
Glean API response, without changing either source.

Initialize a namespace **only once**, using a reviewed copy of the full control
server dataset, including its historical JSON files:

```bash
uv run tb-stats validate --data /path/to/production-json
uv run tb-stats seed --data /path/to/production-json --run-id baseline-YYYYMMDD
```

Seed refuses to replace existing state. Never use stale checkout data as the
production seed.

## Static deployments and caching

Cloudflare Workers Static Assets serves the complete static directory. The
configuration intentionally has no Worker source, application bindings, routes,
or DNS operations. The hosting resources are `thunderbird-stats` and
`thunderbird-stats-stage`.

Every path receives `Cache-Control: public, max-age=3600`, matching Apache.
After upload, the workflow purges exactly one hostname, verifies its deployment
marker and data hashes, then records the published snapshot. Failure to purge
or verify fails the deployment. Purging the zone or unrelated hosts is never
part of this workflow. Browser caches retain their one-hour lifetime.

Restore a specific snapshot to retry a deployment or prepare a rollback:

```bash
uv run tb-stats restore --snapshot RUN_ID --data .state --manifest .snapshot.json
uv run tb-stats build --website docs --data .state --output dist \
  --manifest .snapshot.json --revision "$(git rev-parse HEAD)"
npx --no-install wrangler deploy --config deploy/wrangler.production.jsonc
uv run tb-stats finish-deploy --environment production --output dist \
  --manifest .snapshot.json --revision "$(git rev-parse HEAD)"
```

Start with an empty `dist` directory. These commands require the publishing
role/token and separate purge token. The `financials.json` and `oauth.json`
files come from the selected website branch; generated and historical metric
files come from the chosen snapshot. A site rollback does not reset processing
checkpoints or silently send historical ATN imports.

## ATN handoff

The stats pipeline publishes five daily aggregation files and a checksummed
ready manifest in `prod/atn/`. The `addons-server` production stack consumes
the handoff, imports its database rows, indexes them and calculates ATN rollups.
See the [ATN stats import runbook](https://github.com/thunderbird/addons-server/blob/master/infra/pulumi/README.md#addon-statistics)
for schedules, checkpoints and recovery. Dashboard publication uses the
validated website snapshot and proceeds independently of the ATN importer.

The historical 64-bit column migration remains in
`deploy/atn-global-counts.sql`. It was applied when the stats pipeline launched.

## Provisioning and credentials

`deploy/provision_aws.py` provisions storage, workgroups and roles.
`deploy/provision_cloudflare.py` creates account-owned, per-Worker Editor tokens
and the separate zone-scoped Cache Purge token. `deploy/configure_github.py`
stores environment secrets and branch restrictions. These operator commands
never run in Actions and keep tokens out of output.

Production and staging publishing tokens were tested against an unrelated
Worker; access must be denied. DNS/custom-domain attachment is a separate
operator step. The purge token is zone-scoped; the application restricts the
request to the target hostname.

Staging shares the existing production stats exception from Cloudflare bot
challenges. Without it, automated JSON requests to the newly proxied staging
hostname receive an HTML challenge. No exception was added for other hosts.

`STATS_SCHEDULE_ENABLED` and `STATS_DEPLOY_ENABLED` are explicit cutover switches.
Both are enabled after the October 11 cutover. Disable scheduling before
restoring legacy producers. GitHub's normal failed-workflow notifications
report failures. A public repository schedule may be disabled after inactivity;
include that check in operational monitoring.

## SUMO source and history

SUMO imports public daily question CSVs from
[`thunderbird/aaq-scraper`](https://github.com/thunderbird/aaq-scraper). That
project owns API access and collection. Stats needs no SUMO credentials,
browser, allowlisted runner, or additional GitHub secret.

Each import resolves `main` once and fetches every file at that immutable Git
revision. UTC creation timestamps are grouped into `America/Los_Angeles` days,
including daylight-saving transitions, to preserve the old API query's day
boundary. Both adjacent UTC files are required for each Pacific day. Question
IDs must be unique; product, timestamps, CSV structure, and the source refresh
watermark are validated before any counts are saved. A valid header-only CSV
can represent zero questions; a missing file or failed request cannot.

Existing published dates are never recalculated. This preserves the history
through **2026-04-02**, including questions later deleted from SUMO. New dates
count all Thunderbird questions, including those marked as spam, matching the
old unfiltered API query. Historical re-scrapes can differ because of deletions.
The source revision, watermark, timezone, and input file hashes are recorded in
the S3 snapshot's `checkpoints.sumo.source` metadata.

To fill missing dates and publish production, run:

```bash
gh workflow run sumo.yml --ref master
```

The workflow validates the complete dataset, saves an immutable S3 snapshot,
publishes the static site, and purges only `stats.thunderbird.net`. Staging uses
the same validated data on its next deployment. Source failures preserve the
affected counts and fail the independent job explicitly. A failed UTC CSV
holds back only the Pacific days that depend on it; complete independent days
still advance. A delayed refresh watermark similarly permits earlier complete
days to advance. Neither case replaces a missing observation with zero.

## Rollback

Before cutover, retain control's original crontab and complete dataset backup,
ATN's original crontab, and each hostname's original Cloudflare DNS record.
To roll back processing, disable the Actions schedule and coordinate pausing
the `addons-server` import before restoring the legacy schedules. Wait for
active imports to finish. Restore DNS only if reverting hosting too.
Leave old web hosts/data available until daily and weekly cycles are verified.

For a later rollback, first restore the latest validated S3 JSON snapshot to
the legacy data directories; the initial backup ends on the cutover date.
Detach the selected Worker's custom domain before restoring that hostname's
original CNAME. Keep the compatible 64-bit ATN count column; do not narrow it.
