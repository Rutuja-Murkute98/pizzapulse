# Verify the deployment after publishing

Status at handoff — no public URL yet. Record the commit, date, region, plan, outcome and timings. Never attach secrets, login screenshots, raw prompts or database credentials.

1. [ ] Follow the [free setup guide](free-deployment.md). Deploy the reviewed commit from main using Render Python, Neon and the free providers. Run migrations including 010 and reapply restricted role grants before starting web or scheduler. Confirm the free plans, limits and absence of billing upgrades. Pause the scheduler for the cap test.
2. [ ] Copy the real HTTPS origin from Render → service → Overview. Open a new PowerShell window and run the checks below. HTTP should redirect to the same HTTPS host, HTTPS should have a valid certificate and Strict-Transport-Security, /live should return 200 and /health should return 200 with database ok. Investigate persistent 503 before continuing.

```powershell
$base = (Read-Host "Render HTTPS origin").TrimEnd('/')
curl.exe -sSI ($base.Replace('https://','http://') + '/health')
curl.exe -isS "$base/live"
curl.exe -isS "$base/health"
```

3. [ ] Leave the service idle for at least 20 minutes with no monitors, open streams or scheduled work. Confirm sleep in Render logs. Run the following twice. Record the cold and warm times, including any retry. Confirm the JSON body after wake. A startup page is not a successful health result.

```powershell
curl.exe -sS --max-time 120 -w ' HTTP %{http_code} time %{time_total}s' "$base/health"
```

4. [ ] In Neon SQL Editor run the query below before and after each access test. Use a quiet test window. An anonymous visitor must reach login. Send the unauthenticated API request below and expect 401. Create a pending synthetic manager via /signup. Sign-in must be denied. Repeat with a rejected account. Administrators can approve accounts but cannot ask store questions. None of these attempts should add a provider reservation.

```sql
SELECT provider, model, status, count(*) FROM app.llm_attempts
WHERE started > now() - interval '24 hours' GROUP BY 1,2,3 ORDER BY 1,2,3;
```

```powershell
Invoke-RestMethod -Method Post -Uri "$base/api/v1/ask" -ContentType application/json -Body '{"question":"How many orders yesterday?"}'
```

5. [ ] Approve one synthetic manager for a single store under /admin/approvals. Sign in separately. Inspect the session cookie for Secure, HttpOnly and SameSite=Lax. Ask for daily revenue last week. Verify the result against scoped data, chart, Show data, CSV, SQL and history. Try another store outside scope. Expect no data from that store. Sign out and confirm history is inaccessible. Repeat on a phone and with an approved multi-store account.
6. [ ] After a successful live question, confirm reservations exist. In Render → Environment set LLM_DAILY_REQUEST_CAP=1 and redeploy with LLM_POSTGRES_BUDGET=true. Sign back in. A new question should show a friendly usage-limit message without adding any reservations or exposing a traceback. Confirm the count survives restart. Restore the original cap and redeploy. Do not reset the ledger. Never exhaust an actual provider quota to run this test.
7. [ ] Create a daily alert. Start the native scheduler and run it twice after the alert is due. Verify one delivery for a qualifying event and a future next run. Restore normal scheduling. Verify persistent access rules and the last backup. Check optional Sentry for redacted errors only. Use [the rollback steps](free-deployment.md) for failed release checks.
