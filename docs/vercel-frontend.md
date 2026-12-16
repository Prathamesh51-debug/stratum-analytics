# Vercel frontend, Render backend, Neon storage

Keep the GitHub repository private. Configure the Vercel project root directory
as `frontend`, framework Vite, install command `npm ci`, build command
`npm run build`, and output directory `dist`. Use the existing Hobby account;
no paid add-ons are needed for the static frontend.

Set the Vercel project environment variable `EDA_BACKEND_URL` to the live Render
HTTPS origin, without a trailing slash, path, query string, or credentials.
Apply it to production; add separate environments only when their backends are
deliberately configured. The checked-in routing configuration expands this
server-side variable and forwards `/api/*` to the backend. Disable external
rewrite caching so personalized responses and account cookies are not cached.

Set `EDA_ALLOWED_ORIGINS` on Render to the exact Vercel production origin, for
example `https://your-project.vercel.app`. The backend keeps its same-origin
check and additionally permits only those explicitly configured HTTPS origins.
Comma-separated exact origins support deliberate custom-domain additions;
wildcards, credentials, paths, and insecure URLs are rejected at startup.
Preview domains do not automatically gain access to production workspace data.

The frontend continues using relative `/api` URLs. Host-only secure HttpOnly
session cookies therefore belong to the Vercel frontend origin, with SameSite
Lax retained. No cross-site cookie exception or wildcard CORS policy is needed.
The backend URL is not a database credential. Never copy `EDA_WORKSPACE_DSN`,
`EDA_PASSWORD`, or `OPENAI_API_KEY` to Vercel or a `VITE_*` variable.

Deploy the backend first, then configure and deploy the frontend. Verify HTTPS
health, signed-out denial, login, CSV upload, preview, report generation/export,
and deletion through the Vercel URL. Restart Render and verify that Neon restores
the synthetic test workspace. Render cold starts and cloud workspace limits
still apply; the Vercel page being live alone does not verify the backend.
