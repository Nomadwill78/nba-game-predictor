// Cloudflare Worker: a reliable timer for the closing-price capture.
//
// GitHub's own schedule often starts runs late (on Dec 26, 2026 the 2 AM
// Central nightly job started at 8:39 AM), which can miss the last price
// before tip-off. This Worker runs on Cloudflare's clock every 10 minutes from
// about 11 AM to midnight Eastern and asks GitHub to start the
// "Capture closing odds" workflow right away.
//
// Needs one secret, GITHUB_TOKEN: a fine-grained GitHub token limited to the
// nba-game-predictor repository with "Actions: Read and write" permission.
// The token stays in Cloudflare's encrypted settings, never in this code.
// Setup steps are in README.md next to this file.

const OWNER = "Nomadwill78";
const REPO = "nba-game-predictor";
const WORKFLOW = "capture-odds.yml";

export async function startCapture(env, fetchImpl = fetch) {
  if (!env.GITHUB_TOKEN) throw new Error("GITHUB_TOKEN secret is not set");
  const res = await fetchImpl(
    `https://api.github.com/repos/${OWNER}/${REPO}/actions/workflows/${WORKFLOW}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "nba-predictor-capture-timer",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ref: "main" }),
    },
  );
  // GitHub answers 204 No Content when the run is queued.
  if (res.status !== 204) {
    const text = await res.text();
    throw new Error(`GitHub answered ${res.status}: ${text.slice(0, 200)}`);
  }
  return res.status;
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(startCapture(env));
  },
};
