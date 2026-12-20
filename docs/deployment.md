# Deploying to the cloud

The page goes to **Firebase Hosting** (Google), the backend to **Render** and the database to **Supabase**, each
on its free plan.

```text
Browser ── page ──────────> Firebase Hosting (https://SITE_ID.web.app)
   └───── /api questions ─> Render (https://....onrender.com) ── session pooler ─> Supabase (Postgres)
```

Read this first:

- **The app has no login.** Anyone who finds the address can ask questions and use up your Gemini quota. Use a
  separate Gemini key in a Google project without billing, so that the worst case is a used-up free quota.
- **The database only just fits.** One load of the data takes about 460 MB of the 500 MB Supabase includes. That
  limit counts all free projects of your Supabase organization together, so use an organization without others.
- **The first question after a break is slow.** Render stops a free backend after 15 minutes without visitors and
  needs about a minute to start it again. Supabase pauses a free project after about a week without activity.

You need this repository with `uv sync` done, Node 22, and accounts at Supabase, Render and Google.

## 1. Choose the names and passwords

1. In the [Firebase console](https://console.firebase.google.com), create a project or choose one, and note its
   **project ID**. Google Analytics and the Firebase code for web apps are not needed.
   **A project may already show a website.** To leave it alone, give this app a site of its own. Its ID becomes the
   address and must be unused worldwide:

```bash
npx firebase-tools login
npx firebase-tools hosting:sites:create SITE_ID --project PROJECT_ID
```

   Write the same ID as `site` in `frontend/firebase.json`, now `airport-intelligence-app`. Deployments then go only
   to that site.
2. Make three passwords and store them in a password manager. They contain only letters and digits, so they are
   safe inside a database address:

```bash
openssl rand -hex 24   # database owner
openssl rand -hex 24   # airport_reader
openssl rand -hex 24   # airport_query
```

## 2. Database on Supabase

1. In the [Supabase dashboard](https://supabase.com/dashboard), create a project. Use the first password, and the
   region **Frankfurt**, the one set in `render.yaml`. If you prefer another, change `region` there too.
2. Turn the **Data API** off in the project's API settings. The app does not use it, and it would give the internet
   a second way to the database.
3. Press **Connect** and copy the host of the **Session pooler**. It looks like
   `aws-0-eu-central-1.pooler.supabase.com`. Do not use the direct connection, which needs IPv6, or the transaction
   pooler on port 6543, which does not keep the settings and locks this app relies on.
4. Load the data from your own computer. Render's free plan has no step for this. Replace the capitals; the
   project reference is in the address of the dashboard page:

```bash
cd deloitte_task   # the folder of the repository
read -rsp "Owner password: " OWNER; echo
read -rsp "airport_reader password: " AIRPORT_READER_PASSWORD; echo
read -rsp "airport_query password: " AIRPORT_QUERY_PASSWORD; echo
export AIRPORT_READER_PASSWORD AIRPORT_QUERY_PASSWORD
export DATABASE_URL="postgresql+psycopg://postgres.PROJECT_REF:$OWNER@POOLER_HOST:5432/postgres?sslmode=require"
uv run python -m scripts.setup
```

This creates the tables and the two read-only accounts, loads the data and publishes the SFO forecast. It ends with
`[setup] Complete`. Files already in `data/raw` are not downloaded again. Close the terminal afterwards: while
`DATABASE_URL` is set, every command in it works on the cloud database.

5. Check the size in the Supabase SQL editor. It should be about 460 MB:

```sql
select pg_size_pretty(sum(pg_database_size(datname))) from pg_database;
```

## 3. Backend on Render

`render.yaml` describes the service, so there is little to fill in.

1. In the [Render dashboard](https://dashboard.render.com), choose **New > Blueprint**, connect GitHub and pick this
   repository. Render finds `render.yaml` on `main`.
2. Render asks for these values. They are stored at Render, never in git:

| Variable | Value |
|---|---|
| `DATABASE_URL` | `postgresql+psycopg://postgres.PROJECT_REF:OWNER_PASSWORD@POOLER_HOST:5432/postgres?sslmode=require` |
| `DATABASE_READONLY_URL` | `postgresql+psycopg://airport_reader.PROJECT_REF:READER_PASSWORD@POOLER_HOST:5432/postgres?sslmode=require` |
| `DATABASE_QUERY_URL` | `postgresql+psycopg://airport_query.PROJECT_REF:QUERY_PASSWORD@POOLER_HOST:5432/postgres?sslmode=require` |
| `GEMINI_API_KEY` | The separate Gemini key |
| `FRONTEND_ORIGIN` | `https://SITE_ID.web.app,https://SITE_ID.firebaseapp.com` |

   The `+psycopg` and the `.PROJECT_REF` after each account name are required.
3. Choose **Apply** and wait for the build. Copy the address of the service from its page. Then check it:

```bash
curl https://YOUR-SERVICE.onrender.com/health   # {"status":"ok"}: the backend runs
curl https://YOUR-SERVICE.onrender.com/ready    # "database":true and a snapshot: it reaches Supabase and finds data
```

If you create the service by hand (**New > Web Service**) and not as a Blueprint, choose Docker, the Free plan,
Frankfurt and `/health` as health check path, and add two more variables from `render.yaml`:
`DATABASE_TIMEOUT_SECONDS` = `30` and `QUERY_TIMEOUT_SECONDS` = `20`.

From now on every push to `main` that changes the backend deploys it again.

## 4. Page on Firebase Hosting

The address of the backend becomes part of the page when it is built.

```bash
cd frontend
echo 'VITE_API_URL=https://YOUR-SERVICE.onrender.com' > .env.production.local   # not in git
npm ci
npm run build
npx firebase-tools deploy --only hosting --project PROJECT_ID
```

Open `https://SITE_ID.web.app` and try an example question, then a typed one. The address uses HTTPS, so the
microphone also works on phones, and the page can be installed as an app.

Remove `.env.production.local` before you build the page for Docker by hand. The Docker image itself ignores it.

## Changing something later

| Change | What to do |
|---|---|
| Backend code | Push to `main` |
| Page | `npm run build`, then the `deploy` command again |
| Database tables (new file in `migrations/`) | Run `uv run alembic upgrade head` with `DATABASE_URL` set as in step 2, **before** pushing the code |
| New data | Do not run `--refresh` on the free plan: the old data is kept, and two loads do not fit. Load a new Supabase project and change the three addresses at Render |

## If something does not work

| What you see | Likely cause |
|---|---|
| "The server could not be reached", and `/health` works | `FRONTEND_ORIGIN` does not contain the exact address of the page, or `VITE_API_URL` was missing when the page was built |
| The same for about a minute, then it works | Render was starting the backend again |
| `/health` works, `/ready` says `"database":false` | A wrong password, a missing `.PROJECT_REF`, the direct address instead of the pooler, or a paused Supabase project |
| `/ready` says `"snapshot":null` | Step 2.4 did not finish |
| Render says "Application exited early" or "No open ports detected", and its log shows `[setup]` | The service runs the data loading instead of the API. Clear **Docker Command** in the service's settings and deploy the newest commit |
| Example questions work, typed ones do not | `GEMINI_API_KEY` is missing or its quota is used up |
| "This table took too long to calculate" | `QUERY_TIMEOUT_SECONDS` = `20` is missing at Render, or the free database was busy. Try again, or ask for fewer airports |
| Supabase answers with error 402 | The organization is above its free quota |

## What was tested

On 20 December 2026:

- The data was loaded into a real free Supabase project in Frankfurt through the session pooler: about 2 minutes,
  464 MB.
- The backend ran on a computer with Render's free limits (512 MB, 0.1 CPU) against that project. It answered the six
  example questions in three rounds, in about 6 to 30 seconds each. The free database varies: the same table query
  took between 2 and 8 seconds. Right after loading it is slowest, while Postgres tidies up the new tables.
- The page was served by the Firebase emulator from another address than the backend.

- Live: the page at <https://airport-intelligence-app.web.app> and the backend at <https://deloitte-task.onrender.com>
  answered questions from a desktop and a phone-sized browser, in about 3 to 18 seconds.

Not tested: a real phone with a microphone.

Limits of the free plans, read on the same day:
[Render](https://render.com/docs/free), [Supabase size](https://supabase.com/docs/guides/platform/database-size),
[Supabase connections](https://supabase.com/docs/guides/database/connecting-to-postgres),
[Firebase prices](https://firebase.google.com/pricing).
