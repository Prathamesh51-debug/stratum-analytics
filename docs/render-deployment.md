# Free Render demo deployment

The repository is private. Connect Render to GitHub and grant access to
`Prathamesh51-debug/stratum-analytics` only. The deployed web service has a public URL;
the app requires an account to use its protected APIs.

## Deploy

1. In the Render dashboard, choose **New > Blueprint**.
2. Connect GitHub if needed and select the private `stratum-analytics` repository.
3. Select `main` and use the root `render.yaml` file.
4. Supply `EDA_WORKSPACE_DSN` using the pooled connection string for the
   dedicated Neon `eda-agent` project and `eda_workspace` database. Keep
   `sslmode=require` in the URL. This is a backend secret, never a frontend value.
   Confirm the web service uses **Free**. There is no paid disk or Render
   database in this configuration. Create the Blueprint and wait for the build.
5. Open the service's generated HTTPS URL. Sign in as `analyst`, using the
   generated `EDA_PASSWORD` from the service's Environment settings. Keep it
   private; it is not a value stored in the repository.
6. To enable AI responses later, add `OPENAI_API_KEY` in Render's Environment
   settings, set `OPENAI_MODEL=gpt-6-luna`, and redeploy. OpenAI usage is billed separately. Without a key,
   deterministic analytics and the other local tools remain available.

The Dockerfile builds React and serves it through FastAPI on port 8000. Render
terminates HTTPS, checks `/api/health`, and deploys subsequent pushes after
GitHub checks pass. Keep the single-worker configuration.

## Neon workspace persistence and limits

Render's free filesystem remains ephemeral. Cloud mode restores the committed
workspace from Neon before opening account databases or serving requests. Files,
CSV originals/working copies, account/session databases, saved SQL, reports,
recipes, and business definitions are stored as bounded PostgreSQL file records.
Changed records and deletions commit atomically. SQLite copies use its backup API
to include committed WAL data. A successful mutating API response waits for this
commit. Jobs checkpoint before exposing their terminal results; scheduler changes
also checkpoint. Cooperative cancellation is persisted at the job boundary.

This is a small single-writer demo: **64 MiB and 2,000 files across all accounts**,
one service, one Uvicorn worker. Use small datasets. Database file snapshots add
write overhead and are not a relational application-schema migration or a bulk
warehouse. Large-scale deployments should use native PostgreSQL tables and
object storage. Provider plan limits and available memory still apply.

Top-level `.system/backups` and `.system/recovery` are local operator artifacts
and are excluded from cloud checkpoints; download backups separately. Browser
drafts remain on the browser/device. An uncommitted in-flight job may be marked
interrupted after a crash. A new deployment fences older writers; draining
instances can briefly serve older read results. This is not multi-replica
consistency. Do not point independent services at the same workspace name.

If a save or quota check fails, the instance rejects further API use with 503
and requires a restart. The restart restores the last committed state. After
recovery, delete unwanted datasets before retrying an operation that exceeded
the limit. Do not assume a failed operation committed.

Only a dedicated cache directory is accepted. An existing directory containing
unmarked local datasets causes startup to stop. No local uploads are silently
migrated to Neon. A marked cloud cache is replaced from the committed checkpoint
at startup. Local development without `EDA_WORKSPACE_DSN` keeps its current
filesystem behavior.

`EDA_POSTGRES_DSN` is a separate reporting/query connection. Do not put the
privileged workspace database credential in that setting or expose it through
the SQL workspace. `EDA_WORKSPACE_DSN` is exclusively for durable workspace
storage. The app creates `eda_workspace_state`, `eda_workspace_files`, and
`eda_workspace_directories` in the
dedicated database. Back up the Neon project separately; checkpoints are the
current state, not versioned disaster-recovery archives.

Free services have limited memory and sleep after inactivity. Use small demo
datasets, expect cold starts, and avoid heavy concurrent analyses. Do not enable
scheduled refreshes expecting an always-running service.

## Verify after deployment

- `/api/health` responds successfully over HTTPS.
- Sign-in works and protected APIs reject signed-out requests.
- Load synthetic sample data, preview it, run an analysis, and download an export.
- Sign out and back in. Restart the Render service and confirm the uploaded
  synthetic dataset, saved SQL and account still exist. Delete that dataset,
  restart again and confirm it does not return.
- Check the browser console and Render logs for errors.
- Check that the service is still on **Free** and no paid resources were added.

Reference: [Render free-tier limits](https://render.com/docs/free) and
[Blueprint specification](https://render.com/docs/blueprint-spec).
