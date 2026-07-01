"""
Planning Center API Client

Async HTTP client for the Planning Center People API (JSON API 1.0) with
Basic-auth (Personal Access Token), rate limiting, pagination, and clear
error surfacing.

Auth: Planning Center Personal Access Tokens authenticate via HTTP Basic auth,
using the Application ID as the username and the Secret as the password.
"""
import os
import time
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Planning Center API configuration
PLANNING_CENTER_CLIENT_ID = os.getenv("PLANNING_CENTER_CLIENT_ID")
PLANNING_CENTER_SECRET = os.getenv("PLANNING_CENTER_SECRET")
BASE_URL = "https://api.planningcenteronline.com/people/v2"

# Rate limiting (Planning Center allows 100 requests per minute)
RATE_LIMIT = 100
RATE_WINDOW_SECONDS = 60

# Default page size and a safety cap on how many records a single tool call
# will page through, so an unbounded "list all people" can't spiral.
DEFAULT_PER_PAGE = 100
DEFAULT_MAX_RECORDS = 500


class PlanningCenterError(Exception):
    """Raised when the Planning Center API returns an error.

    Carries the HTTP status and (when available) the parsed JSON:API error
    detail so that callers — and the MCP client during testing — see exactly
    what went wrong instead of an empty result.
    """

    def __init__(self, message: str, status_code: Optional[int] = None, detail: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class PlanningCenterClient:
    """Async HTTP client for the Planning Center People API."""

    def __init__(self) -> None:
        if not PLANNING_CENTER_CLIENT_ID or not PLANNING_CENTER_SECRET:
            # Fall back to placeholder credentials so the server still boots;
            # real calls will fail with a clear 401 that surfaces to the caller.
            self._authenticated = False
        else:
            self._authenticated = True

        self.client = httpx.AsyncClient(
            auth=(PLANNING_CENTER_CLIENT_ID or "demo", PLANNING_CENTER_SECRET or "demo"),
            timeout=30.0,
            headers={"Accept": "application/json"},
        )
        # Monotonic timestamps of recent requests, used for rate limiting.
        self._request_times: List[float] = []

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    def _check_rate_limit(self) -> None:
        """Enforce the 100-requests-per-minute client-side limit."""
        now = time.monotonic()
        self._request_times = [
            t for t in self._request_times if now - t < RATE_WINDOW_SECONDS
        ]
        if len(self._request_times) >= RATE_LIMIT:
            raise PlanningCenterError(
                "Client-side rate limit reached "
                f"({RATE_LIMIT} requests per {RATE_WINDOW_SECONDS}s). "
                "Wait a moment before retrying.",
                status_code=429,
            )
        self._request_times.append(now)

    async def get(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Make one authenticated GET request and return the parsed JSON:API document.

        Raises PlanningCenterError on any non-2xx response, including the parsed
        error detail from the API so failures are visible rather than silent.
        """
        self._check_rate_limit()

        url = f"{BASE_URL}/{endpoint.lstrip('/')}"
        try:
            response = await self.client.get(url, params=params or {})
        except httpx.HTTPError as exc:
            raise PlanningCenterError(f"Network error contacting Planning Center: {exc}") from exc

        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After", "unknown")
            raise PlanningCenterError(
                f"Planning Center rate limit hit (HTTP 429). Retry-After: {retry_after}s.",
                status_code=429,
            )

        if response.status_code >= 400:
            detail: Any
            try:
                body = response.json()
                # JSON:API errors come back as {"errors": [{"title", "detail", ...}]}
                detail = body.get("errors", body) if isinstance(body, dict) else body
            except ValueError:
                detail = response.text[:500]
            hint = ""
            if response.status_code in (401, 403) and not self._authenticated:
                hint = (
                    " (No PLANNING_CENTER_CLIENT_ID / PLANNING_CENTER_SECRET were set — "
                    "add them to your .env file.)"
                )
            raise PlanningCenterError(
                f"Planning Center API error {response.status_code} for GET {endpoint}.{hint}",
                status_code=response.status_code,
                detail=detail,
            )

        return response.json()

    async def paginate(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        max_records: int = DEFAULT_MAX_RECORDS,
        per_page: int = DEFAULT_PER_PAGE,
    ) -> Dict[str, Any]:
        """Follow JSON:API pagination and return a merged document.

        Returns {"data": [...], "included": [...], "meta": {...}} where `data`
        aggregates up to `max_records` records across pages and `included`
        aggregates any sideloaded resources. Pagination uses PCO's
        `meta.next.offset` cursor.
        """
        merged_params: Dict[str, Any] = dict(params or {})
        merged_params.setdefault("per_page", per_page)

        data: List[Any] = []
        included: List[Any] = []
        offset = 0
        last_meta: Dict[str, Any] = {}

        while len(data) < max_records:
            page_params = dict(merged_params)
            page_params["offset"] = offset
            doc = await self.get(endpoint, page_params)

            page_data = doc.get("data", [])
            if isinstance(page_data, list):
                data.extend(page_data)
            else:  # a single-resource endpoint returned an object
                data.append(page_data)

            page_included = doc.get("included")
            if isinstance(page_included, list):
                included.extend(page_included)

            last_meta = doc.get("meta", {}) or {}
            nxt = last_meta.get("next")
            if not isinstance(nxt, dict) or "offset" not in nxt:
                break
            offset = nxt["offset"]

        return {"data": data[:max_records], "included": included, "meta": last_meta}

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self.client.aclose()


# Global client instance
pc_client = PlanningCenterClient()
