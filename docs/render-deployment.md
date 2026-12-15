# Free Render demo deployment

The repository is private. Connect Render to GitHub and grant access to
`Prathamesh51-debug/EDA-Agent` only. The deployed web service has a public URL;
the app requires an account to use its protected APIs.

## Deploy

1. In the Render dashboard, choose **New > Blueprint**.
2. Connect GitHub if needed and select the private `EDA-Agent` repository.
3. Select `main` and use the root `render.yaml` file.
4. Confirm the web service uses **Free**. There is no paid disk or database in
   this configuration. Create the Blueprint and wait for the build to finish.
5. Open the service's generated HTTPS URL. Sign in as `analyst`, using the
   generated `EDA_PASSWORD` from the service's Environment settings. Keep it
   private; it is not a value stored in the repository.
6. To enable AI responses later, add `OPENAI_API_KEY` in Render's Environment
   settings and redeploy. OpenAI usage is billed separately. Without a key,
   deterministic analytics and the other local tools remain available.

The Dockerfile builds React and serves it through FastAPI on port 8000. Render
terminates HTTPS, checks `/api/health`, and deploys subsequent pushes after
GitHub checks pass. Keep the single-worker configuration.

## Free-tier data limits

This is a disposable demonstration deployment, not durable production hosting.
Render's free filesystem is ephemeral: uploads, accounts, sessions, reports,
saved queries, jobs, and other local changes can disappear when the service
restarts, redeploys, or spins down. The bootstrap administrator is recreated
from the environment password. Download important outputs before leaving.
The local project and its local datasets are unaffected.

The current `EDA_POSTGRES_DSN` setting is a reporting/query connection. Setting
it does **not** move the app's files, account database, or saved workspace state
to PostgreSQL. Durable free hosting needs a separate implementation for external
database and object storage. A Render free PostgreSQL database expires after
30 days and is deliberately not provisioned by this Blueprint.

Free services have limited memory and sleep after inactivity. Use small demo
datasets, expect cold starts, and avoid heavy concurrent analyses. Do not enable
scheduled refreshes expecting an always-running service.

## Verify after deployment

- `/api/health` responds successfully over HTTPS.
- Sign-in works and protected APIs reject signed-out requests.
- Load synthetic sample data, preview it, run an analysis, and download an export.
- Sign out and back in. Check the browser console and Render logs for errors.
- Check that the service is still on **Free** and no paid resources were added.

Reference: [Render free-tier limits](https://render.com/docs/free) and
[Blueprint specification](https://render.com/docs/blueprint-spec).
