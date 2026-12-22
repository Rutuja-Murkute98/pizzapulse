# Manager walkthrough

Use a fresh synthetic fixture and an approved manager. Check that the selected dates have data. Use different browser profiles for different managers. Hide credentials and account details. When using demo mode, leave its label visible. Rehearse the answer and confirm store scope before recording.

## Nine questions and an alert

| Role | Ask | Show |
|---|---|---|
| Store manager | What were my sales yesterday? | Revenue definition |
| Store manager | Show me daily revenue for last week. | Chart and CSV |
| Store manager | Which pizza sizes sell the most this month? | Breakdown |
| Store manager | What were the top five pizzas last month? | Ranked items |
| Store manager | Why are orders getting cancelled over the last 30 days? | Counts by recorded reason |
| Store manager | How does this week's revenue compare with last week? | Partial week warning |
| Area manager | Compare orders and revenue across my stores last month. | Scoped store comparison |
| Area manager | Which of my stores delivers fastest? Use last month. | Delivery minutes |
| Area manager | What is the cancellation rate by channel this month? | Channel comparison |

For an alert open **Schedules & alerts → Alert**. Name it Morning revenue check. Choose Revenue, yesterday, below, 10000, daily at 09:00 IST. Select **Add schedule** and show the next run. The scheduled check needs the worker running and only generates a threshold notification when the condition holds.

## 90-second recording

- **0–10 seconds** — “This is a synthetic pizza chain. I’m signed in as a manager with access to one store.”
- **10–35 seconds** — Ask the daily revenue question. “Each point is one business day. I can check the rows and download them for the morning meeting.” Expand Show data and download CSV.
- **35–50 seconds** — Expand SQL and open history. “I can inspect the date range and revisit my question.”
- **50–70 seconds** — Switch to the area manager profile. Ask for last month’s orders and revenue across stores. “This manager can compare only the locations assigned to them.”
- **70–90 seconds** — Create the revenue alert. “The scheduler checks yesterday’s revenue and puts qualifying alerts in my inbox.” End on the saved schedule. Label any cut over a cold start or provider wait.
