"""
Companies House API client.

Separate from the matching rules so that all network-facing behaviour lives in
one place. Four things matter here beyond making the request:

  1. The API key is read from the environment and never written anywhere.
  2. Responses are cached to disk, so re-running costs no API calls and the
     result is reproducible.
  3. Requests are throttled and retried, because the service rate-limits at
     600 requests per five minutes.
  4. A failed lookup is reported as a failure, never as an empty result. An
     infrastructure problem must not reach the reader as a finding about the
     data.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import requests

BASE_URL = "https://api.company-information.service.gov.uk"

# 600 requests per 5 minutes is 2 per second. 0.4s between calls is 150/minute,
# comfortably inside the limit.
MIN_SECONDS_BETWEEN_CALLS = 0.4
MAX_RETRIES = 4
ENV_VAR = "COMPANIES_HOUSE_API_KEY"


class MissingAPIKey(RuntimeError):
    """Raised for a missing or rejected key. A configuration error, not a data one."""


@dataclass
class Result:
    """A response plus whether the call actually succeeded.

    The distinction this type exists to preserve: `ok=True, payload=None` means
    the service answered and there is nothing there. `ok=False` means we do not
    know. Collapsing those two into an empty list is how an outage gets reported
    as an absence of companies.
    """
    ok: bool
    payload: dict | None = None
    error: str = ""

    @property
    def not_found(self) -> bool:
        return self.ok and self.payload is None


class CompaniesHouseClient:
    def __init__(self, cache_dir: Path, offline: bool = False, verbose: bool = True):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.offline = offline
        self.verbose = verbose
        self._last_call = 0.0
        self.calls_made = 0
        self.cache_hits = 0
        self.failures = 0

        self._api_key = os.environ.get(ENV_VAR, "").strip()
        if not self.offline and not self._api_key:
            raise MissingAPIKey(
                f"No API key found. Set {ENV_VAR}, or run with --offline to replay "
                f"cached responses.\n  export {ENV_VAR}='your-key-here'")

    # -- cache ------------------------------------------------------------

    def _cache_path(self, path: str, params: dict | None) -> Path:
        key = json.dumps({"path": path, "params": params or {}}, sort_keys=True)
        digest = hashlib.sha256(key.encode()).hexdigest()[:20]
        safe = path.strip("/").replace("/", "_")[:60]
        return self.cache_dir / f"{safe}__{digest}.json"

    def _throttle(self) -> None:
        elapsed = time.time() - self._last_call
        if elapsed < MIN_SECONDS_BETWEEN_CALLS:
            time.sleep(MIN_SECONDS_BETWEEN_CALLS - elapsed)
        self._last_call = time.time()

    # -- request ----------------------------------------------------------

    def get(self, path: str, params: dict | None = None) -> Result:
        cache_file = self._cache_path(path, params)
        if cache_file.exists():
            self.cache_hits += 1
            cached = json.loads(cache_file.read_text())
            if cached.get("__not_found__"):
                return Result(ok=True, payload=None)
            return Result(ok=True, payload=cached)

        if self.offline:
            # A cache miss offline is a gap in the recording, not a statement
            # that the company does not exist.
            self.failures += 1
            return Result(ok=False, error="offline: no cached response for this request")

        last_error = ""
        for attempt in range(MAX_RETRIES):
            self._throttle()
            try:
                # Basic auth: API key as username, empty password.
                response = requests.get(f"{BASE_URL}{path}", params=params,
                                        auth=(self._api_key, ""), timeout=30)
            except requests.RequestException as exc:
                last_error = f"network error: {exc.__class__.__name__}"
                wait = 2 ** attempt
                if self.verbose:
                    print(f"    {last_error}, retrying in {wait}s")
                time.sleep(wait)
                continue

            self.calls_made += 1

            if response.status_code == 200:
                payload = response.json()
                cache_file.write_text(json.dumps(payload, indent=2))
                return Result(ok=True, payload=payload)

            if response.status_code == 404:
                cache_file.write_text(json.dumps({"__not_found__": True}))
                return Result(ok=True, payload=None)

            if response.status_code == 401:
                raise MissingAPIKey(
                    f"Companies House rejected the key (401). Check {ENV_VAR} and that "
                    f"it is a Live key rather than a Test one.")

            if response.status_code == 429:
                wait = 2 ** (attempt + 2)
                last_error = "rate limited (429)"
                if self.verbose:
                    print(f"    {last_error}, waiting {wait}s")
                time.sleep(wait)
                continue

            if 500 <= response.status_code < 600:
                last_error = f"server error {response.status_code}"
                wait = 2 ** attempt
                if self.verbose:
                    print(f"    {last_error}, retrying in {wait}s")
                time.sleep(wait)
                continue

            last_error = f"unexpected status {response.status_code}"
            break

        self.failures += 1
        return Result(ok=False, error=last_error or "retries exhausted")

    # -- endpoints --------------------------------------------------------

    def search_companies(self, query: str, items_per_page: int = 20) -> Result:
        result = self.get("/search/companies", {"q": query, "items_per_page": items_per_page})
        if not result.ok:
            return result
        items = (result.payload or {}).get("items", []) or []
        return Result(ok=True, payload={"items": items})

    def company_profile(self, company_number: str) -> Result:
        return self.get(f"/company/{company_number}")
