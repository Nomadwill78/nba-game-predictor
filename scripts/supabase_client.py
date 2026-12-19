"""Tiny Supabase REST (PostgREST) helper for the NBA predictor jobs.

Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment.
If either is missing (or httpx is not installed), get_client() logs a
clear warning and returns None, so callers can no-op and the existing
pipeline keeps working before secrets are configured.

The service-role key bypasses Row Level Security. It must only ever be
used server-side (GitHub Actions secrets) -- never in browser code.
"""

import os

try:
    import httpx
except ImportError:  # pragma: no cover - exercised only without httpx
    httpx = None


class SupabaseClient:
    def __init__(self, base_url, service_role_key, timeout=30):
        self.base_url = base_url.rstrip("/")
        self.headers = {
            "apikey": service_role_key,
            "Authorization": f"Bearer {service_role_key}",
            "Content-Type": "application/json",
        }
        self.timeout = timeout

    def _url(self, table):
        return f"{self.base_url}/rest/v1/{table}"

    def get(self, table, params=None):
        """GET rows from a table; returns the decoded JSON list."""
        resp = httpx.get(
            self._url(table), params=params, headers=self.headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def post(self, table, payload, params=None, prefer=None):
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        resp = httpx.post(
            self._url(table), params=params, headers=headers, json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp

    def patch(self, table, params, payload):
        resp = httpx.patch(
            self._url(table), params=params, headers=self.headers,
            json=payload, timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp

    def insert_ignore_duplicates(self, table, rows, on_conflict):
        """Insert rows, silently skipping any that conflict on `on_conflict`.

        Used for prediction logging so re-running the pre-tipoff pipeline
        never overwrites an already-logged prediction.
        """
        if not rows:
            return None
        return self.post(
            table,
            rows,
            params={"on_conflict": on_conflict},
            prefer="resolution=ignore-duplicates",
        )


def get_client():
    """Return a SupabaseClient, or None (with a warning) if unconfigured."""
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if httpx is None:
        print("WARNING: httpx is not installed; skipping Supabase logging.")
        return None
    if not url or not key:
        print(
            "WARNING: SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not set; "
            "skipping Supabase logging. See SETUP.md."
        )
        return None
    return SupabaseClient(url, key)
