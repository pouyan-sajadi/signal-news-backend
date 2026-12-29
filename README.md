# HeySignal backend

The FastAPI service runs on Render. It handles on-demand news reports and saved history, and serves the latest daily dashboard snapshot. The [React frontend](https://github.com/pouyan-sajadi/signal-news-frontend) calls this API. The [Pulse fetcher](https://github.com/pouyan-sajadi/tech_pulse_fetcher) publishes daily snapshots to Supabase.

## How Create a report works

[The report runner](app/core/process.py) coordinates the steps below. Its prompts use the requested focus, depth, and tone.

1. **Refine the query.** The model turns the input into news search terms. If the refiner finds no searchable subject, the job returns `invalid_topic` before contacting SerpAPI.
2. **Retrieve articles.** [News retrieval](app/core/utils.py) searches Google News through [SerpAPI](app/providers/serpapi_news.py). If the primary search succeeds with fewer than three readable articles, it tries Google’s News tab once. It deduplicates URLs, keeps only articles with extractable text, and caps the result at 15 articles. The search and extraction stages together have a 55-second budget.
3. **Profile and select sources.** [Source selection](app/core/source_selection.py) validates model output against [typed schemas](app/agents/schemas.py) and matches records to retrieved article IDs. The writer receives the original selected articles and URLs in retrieval order. The job stops if none of the selected IDs match.
4. **Synthesize and edit.** The model drafts a report from those articles, then edits it with the chosen tone. [Citation validation](app/core/citations.py) requires the draft to link to selected articles and the edit to preserve the same set of citation URLs.

A successful path makes five application-level requests through the [OpenAI-compatible gateway client](app/providers/llm_client.py). LangChain Core renders the profiler and selector [prompt templates](app/agents/prompts.py). The Python runner controls stage order and reports progress in five stages because query refinement and retrieval share the `search` stage.

## API and job lifecycle

| Method and path | Purpose |
| --- | --- |
| `POST /process_news` | Accepts `topic` and `user_preferences` and returns a `job_id` and private `share_key`. |
| `GET /report-jobs/{job_id}` | Polls the current stage, completed report, or failure code. |
| `WS /ws/status/{job_id}` | Sends progress to older clients. |
| `GET /api/history` and `POST /api/history` | List and save signed-in report history. |
| `DELETE /api/history/{job_id}` | Deletes a signed-in user’s saved report. |
| `GET /reports/{job_id}` | Reads a signed-in user’s saved report. |
| `POST /api/report-sharing/{report_id}/{action}` | Checks, publishes or revokes an unlisted snapshot. |
| `GET /s/{share_id}` | Serves a published snapshot with social preview metadata and noindex. |
| `GET /api/tech-pulse/latest` | Returns the newest Supabase snapshot as `created_at` and `pulse_data`. |

The job runner allows 15 minutes per report and retains its latest state for one hour after it ends. Polling can resume after a tab switch or a reload in the same tab. The [Render start command](Procfile) uses one worker because active jobs and temporary results live in process memory. A restart clears those jobs. Saved reports are stored separately.

Status responses use the stages `search`, `profiling`, `selection`, `synthesis`, and `editing`. A failure returns a code the frontend can turn into reader-facing copy, such as `invalid_topic`, `no_articles`, `timed_out`, or `unavailable`. An unknown or expired job ID returns HTTP 404. [API implementation](backend_app.py)

## Report sharing

**Share report** publishes an unlisted copy of a finished report’s title and Markdown. Anyone with the random URL can read it. A report starts private. Clients that poll with the private `X-Report-Key` receive a proof of the finished text. The proof lets a guest publish after the job expires, as long as they can still open the report in that browser session. Older signed-in reports can be published from the owner’s saved history. Older guest reports need to be generated again to obtain a proof.

Share records live in a separate table with access restricted to the backend. Turning a link off removes the public copy. Links stay active until turned off, so use **Turn off link** before clearing the originating guest session or removing the private report from history. External social apps can cache previews.

Apply [the shared reports migration](supabase/migrations/20261204000000_shared_reports.sql) in Supabase, then deploy the backend on Render before deploying the frontend. Set `REPORT_SHARE_SITE_URL` when testing a different public website origin. It defaults to `https://www.heysignal.app`. The optional server-only `REPORT_SHARE_SIGNING_KEY` defaults to the Supabase service-role key for proof signing. Keep the configured key stable so saved guest proofs continue to work after redeploys.

## Run locally

From the repo root, use Python 3.12 and a fresh virtual environment.

```sh
python3.12 -m venv env
source env/bin/activate
python -m pip install -r requirements.txt
```

Create a `.env` file in the repository root.

```dotenv
LLM_API_KEY=your-gateway-key
LLM_BASE_URL=https://your-provider.example/v1
LLM_MODEL=your-model-name
# LLM_REASONING_EFFORT=medium # Optional
SERPAPI_API_KEY=your-serpapi-key
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_ROLE_KEY=your-server-only-key
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
```

The gateway must support `/chat/completions`. Set `CORS_ORIGINS` to the frontend’s exact origin in production. Keep the Supabase service-role key on the server.

Set `LLM_REASONING_EFFORT` to a level supported by the selected model and gateway (for example, `low`, `medium`, or `high`). It controls reasoning effort for every model call in a report. Leave it unset or blank to use the provider's default. On Render, configure it under the backend service's **Environment** settings and save and deploy.

Provision the `tech_pulses` and `user_report_history` tables in your Supabase project before using the snapshot and history routes. The history endpoints forward the signed-in user’s bearer token to Supabase. Configure row-level security on `user_report_history` so each user can read, insert, and delete their own rows.

```sh
python -m uvicorn backend_app:app --host 127.0.0.1 --port 8000 --reload
```

## Tests and evaluations

Run these commands from the repository root. They use fixtures or simulated providers by default.

```sh
python -m unittest discover -s tests -v
python -m evals.news_search
python -m evals.bus_fare
```

[The news search evaluation](evals/news_search.py) compares the two SerpAPI discovery paths on the same topics. [The bus fare evaluation](evals/bus_fare.py) compares profiling and selection prompts against the same article set. Each evaluation accepts `--live` to use the configured provider and may incur API usage.
