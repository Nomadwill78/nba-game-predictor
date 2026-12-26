# Capture timer (free Cloudflare Worker)

GitHub's built-in schedule often starts jobs late: on Dec 26, 2026 the 2 AM
Central nightly job started at 8:39 AM, and on Dec 25 the 11:17 AM fetcher
started 27 minutes late. The closing price has to be saved in the last few
minutes before tip-off, so this small Worker runs on Cloudflare's clock and
asks GitHub to start the "Capture closing odds" workflow every 10 minutes from
about 11 AM to midnight Eastern. GitHub's own schedule stays on as a backup.

Cost: free. The Workers Free plan allows 100,000 requests a day and 5 timers
(cron triggers) per account; this uses 1 timer and about 78 runs a day.

## Your steps (about 10 minutes, no terminal needed)

1. **Make a GitHub token.** On GitHub: your picture > Settings > Developer
   settings > Personal access tokens > Fine-grained tokens > Generate new token.
   - Name: `nba capture timer`
   - Expiration: 1 year (set a reminder to renew it)
   - Repository access: Only select repositories > `nba-game-predictor`
   - Permissions > Repository permissions > Actions: **Read and write**
   - Generate, then copy the token (it is shown once).
2. **Open a free Cloudflare account** at cloudflare.com if you don't have one.
3. **Create the Worker.** In the Cloudflare dashboard: Workers & Pages >
   Create > Create Worker. Name it `nba-capture-timer`, then Deploy.
4. **Paste the code.** Click Edit code, replace everything with the contents of
   `worker.js` in this folder, then Deploy.
5. **Add the token as a secret.** Back on the Worker: Settings > Variables and
   Secrets > Add. Type: Secret. Name: `GITHUB_TOKEN`. Value: the token from
   step 1. Save.
6. **Add the timer.** Settings > Trigger events (or Triggers) > Add > Cron
   Triggers. Enter `*/10 0-4,16-23 * * *` and save. Cloudflare uses UTC, so this
   is about 11 AM to midnight Eastern.

## How to check it works

On GitHub, open the repository's Actions tab > "Capture closing odds". Within
10 minutes of 11 AM Eastern you should see runs marked `workflow_dispatch`
about every 10 minutes. If a run fails, Cloudflare's Worker > Logs shows the
reason (a wrong or expired token shows as "GitHub answered 401").

## To stop it

Delete the cron trigger, or the Worker, in Cloudflare. Revoke the token on
GitHub if you no longer need it.
