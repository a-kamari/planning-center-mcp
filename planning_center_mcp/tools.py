"""
Planning Center MCP Tools

MCP tools for querying and filtering people data from the Planning Center
People API (JSON API 1.0).

Query conventions used here (per the Planning Center JSON API docs):
  * Exact match:        where[attribute]=value
  * Comparison/ranges:  where[attribute][gte|lte|gt|lt]=value
  * Sideloading:        include=relationship[,relationship...]
  * Pagination:         per_page + offset (handled by client.paginate)

Errors from the API (bad filter, invalid include, auth failure, rate limit)
are raised as PlanningCenterError so they surface to the MCP client instead of
being silently swallowed into an empty result.
"""
import logging
from datetime import date
from typing import Any, Dict, List, Optional

from dateutil.relativedelta import relativedelta
from fastmcp import FastMCP

from .client import pc_client, DEFAULT_MAX_RECORDS

logger = logging.getLogger(__name__)


def _index_included(included: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Build a {(type, id): resource} lookup from a JSON:API `included` array."""
    index: Dict[str, Dict[str, Any]] = {}
    for resource in included or []:
        key = f"{resource.get('type')}:{resource.get('id')}"
        index[key] = resource
    return index


def _related_person(check: Dict[str, Any], index: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Resolve the `person` relationship of a background check from included data."""
    rel = check.get("relationships", {}).get("person", {}).get("data")
    if not rel:
        return None
    return index.get(f"{rel.get('type')}:{rel.get('id')}")


def register_tools(mcp: FastMCP) -> None:
    """Register all MCP tools with the FastMCP server."""

    @mcp.tool()
    async def list_people_with_approved_background_checks(
        max_records: int = DEFAULT_MAX_RECORDS,
    ) -> List[Dict[str, Any]]:
        """
        List all people who have an approved background check.

        Args:
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of person resources that have an approved background check.
        """
        doc = await pc_client.paginate(
            "background_checks",
            {"where[status]": "approved", "include": "person"},
            max_records=max_records,
        )
        index = _index_included(doc.get("included", []))
        people = []
        seen = set()
        for check in doc.get("data", []):
            person = _related_person(check, index)
            if person and person["id"] not in seen:
                seen.add(person["id"])
                people.append(person)
        return people

    @mcp.tool()
    async def list_people_in_list(
        list_name: str, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        List all people who belong to a named People List.

        The People API has no "roles" concept; the closest analog is a List
        (a saved segment of people). This finds the first List whose name or
        description contains `list_name` (case-insensitive) and returns its
        people.

        Args:
            list_name: Text to match against list names/descriptions.
            max_records: Maximum number of people to page through (default 500).

        Returns:
            List of people belonging to the matched list, or an empty list if
            no list matches.
        """
        lists_doc = await pc_client.paginate("lists", {}, max_records=200)
        needle = list_name.lower()
        matches = []
        for lst in lists_doc.get("data", []):
            attrs = lst.get("attributes", {})
            name = (attrs.get("name") or "").lower()
            desc = (attrs.get("description") or "").lower()
            if needle in name or needle in desc:
                matches.append(lst)
        if not matches:
            return []
        # Prefer a non-empty list when several names match (list names are
        # often long auto-generated strings that share prefixes).
        match = max(matches, key=lambda lst: lst.get("attributes", {}).get("total_people") or 0)

        people_doc = await pc_client.paginate(
            f"lists/{match['id']}/people", {}, max_records=max_records
        )
        return people_doc.get("data", [])

    @mcp.tool()
    async def list_people_by_age_range(
        min_age: Optional[int] = None,
        max_age: Optional[int] = None,
        max_records: int = DEFAULT_MAX_RECORDS,
    ) -> List[Dict[str, Any]]:
        """
        List all people within an age range.

        The People API has no `age` attribute, so age is translated into a
        `birthdate` range and filtered server-side. People without a birthdate
        on file will not be returned when an age filter is applied.

        Args:
            min_age: Minimum age in years (optional).
            max_age: Maximum age in years (optional).
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people within the specified age range.
        """
        today = date.today()
        params: Dict[str, Any] = {}
        if min_age is not None:
            # At least `min_age`: born on or before today minus min_age years.
            params["where[birthdate][lte]"] = (today - relativedelta(years=min_age)).isoformat()
        if max_age is not None:
            # At most `max_age`: born after today minus (max_age + 1) years.
            earliest = today - relativedelta(years=max_age + 1) + relativedelta(days=1)
            params["where[birthdate][gte]"] = earliest.isoformat()

        doc = await pc_client.paginate("people", params, max_records=max_records)
        return doc.get("data", [])

    @mcp.tool()
    async def list_people_by_gender(
        gender: str, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        List all people with a specific gender.

        Args:
            gender: The gender to filter by (e.g., "Male", "Female"). Matching
                is case-insensitive on the API side.
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people with the specified gender.
        """
        doc = await pc_client.paginate(
            "people", {"where[gender]": gender}, max_records=max_records
        )
        return doc.get("data", [])

    @mcp.tool()
    async def list_people_with_household(
        max_records: int = DEFAULT_MAX_RECORDS,
    ) -> List[Dict[str, Any]]:
        """
        List all people who belong to at least one household.

        Households are sideloaded and membership is determined from the
        `households` relationship (filtered client-side), because the API does
        not support a "not null" filter on household membership.

        Args:
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people who are part of a household.
        """
        doc = await pc_client.paginate(
            "people", {"include": "households"}, max_records=max_records
        )
        people = []
        for person in doc.get("data", []):
            households = person.get("relationships", {}).get("households", {}).get("data")
            if households:
                people.append(person)
        return people

    @mcp.tool()
    async def list_people_in_family(
        family_name: str, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        List all people with a specific family (last) name.

        Args:
            family_name: The family/last name to search for.
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people with the specified last name.
        """
        doc = await pc_client.paginate(
            "people", {"where[last_name]": family_name}, max_records=max_records
        )
        return doc.get("data", [])

    @mcp.tool()
    async def list_people_with_membership(
        membership_type: str, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        List all people with a specific membership value.

        Args:
            membership_type: The membership value to search for (matches the
                Person `membership` attribute).
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people with the specified membership.
        """
        doc = await pc_client.paginate(
            "people", {"where[membership]": membership_type}, max_records=max_records
        )
        return doc.get("data", [])

    @mcp.tool()
    async def search_people(
        query: str, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        Search for people by name.

        Uses the People API `search_name` query, which matches against a
        person's name.

        Args:
            query: Search query string (a name or partial name).
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people matching the search query.
        """
        doc = await pc_client.paginate(
            "people", {"where[search_name]": query}, max_records=max_records
        )
        return doc.get("data", [])

    @mcp.tool()
    async def get_person_details(person_id: str) -> Dict[str, Any]:
        """
        Get detailed information about a specific person.

        Sideloads the person's households, emails, phone numbers, and addresses
        (the valid Person includes).

        Args:
            person_id: The ID of the person to retrieve.

        Returns:
            A dict with the person resource under `data` and sideloaded
            resources under `included`.
        """
        response = await pc_client.get(
            f"people/{person_id}",
            {"include": "households,emails,phone_numbers,addresses"},
        )
        return {
            "data": response.get("data", {}),
            "included": response.get("included", []),
        }

    @mcp.tool()
    async def list_background_checks(
        status: Optional[str] = None,
        completed_after: Optional[str] = None,
        completed_before: Optional[str] = None,
        include_person_details: bool = True,
        max_records: int = DEFAULT_MAX_RECORDS,
    ) -> List[Dict[str, Any]]:
        """
        List background checks with flexible filtering.

        Args:
            status: Filter by status (e.g., "approved", "pending", "denied", "expired").
            completed_after: ISO 8601 date (YYYY-MM-DD); checks completed on/after this date.
            completed_before: ISO 8601 date (YYYY-MM-DD); checks completed on/before this date.
            include_person_details: Whether to sideload the related person (default True).
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of background checks. When include_person_details is True, each
            check is augmented with a `person_details` key resolved from the
            sideloaded person data.

        Examples:
            - All approved checks: status="approved"
            - Checks in a date range: completed_after="2024-01-01", completed_before="2024-12-31"
        """
        params: Dict[str, Any] = {}
        if status:
            params["where[status]"] = status
        # Both bounds use distinct operator keys, so a true range is possible.
        if completed_after:
            params["where[completed_at][gte]"] = completed_after
        if completed_before:
            params["where[completed_at][lte]"] = completed_before
        if include_person_details:
            params["include"] = "person"

        doc = await pc_client.paginate("background_checks", params, max_records=max_records)
        checks = doc.get("data", [])

        if include_person_details:
            index = _index_included(doc.get("included", []))
            for check in checks:
                check["person_details"] = _related_person(check, index)

        return checks

    @mcp.tool()
    async def list_people(
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        status: Optional[str] = None,
        created_since: Optional[str] = None,
        updated_since: Optional[str] = None,
        order: Optional[str] = None,
        max_records: int = DEFAULT_MAX_RECORDS,
    ) -> List[Dict[str, Any]]:
        """
        List people with flexible optional filters (a general-purpose query).

        Args:
            first_name: Filter by first name (exact, case-insensitive).
            last_name: Filter by last name (exact, case-insensitive).
            status: Filter by status, e.g. "active" or "inactive".
            created_since: ISO 8601 date (YYYY-MM-DD); people created on/after this date.
            updated_since: ISO 8601 date (YYYY-MM-DD); people updated on/after this date.
            order: Sort order, e.g. "last_name" or "-updated_at" (prefix "-" for descending).
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people matching the filters.
        """
        params: Dict[str, Any] = {}
        if first_name:
            params["where[first_name]"] = first_name
        if last_name:
            params["where[last_name]"] = last_name
        if status:
            params["where[status]"] = status
        if created_since:
            params["where[created_at][gte]"] = created_since
        if updated_since:
            params["where[updated_at][gte]"] = updated_since
        if order:
            params["order"] = order
        doc = await pc_client.paginate("people", params, max_records=max_records)
        return doc.get("data", [])

    @mcp.tool()
    async def list_households(
        name: Optional[str] = None, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        List households, optionally filtered by name.

        Args:
            name: Optional household name to filter by (exact, case-insensitive).
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of household resources.
        """
        params: Dict[str, Any] = {}
        if name:
            params["where[name]"] = name
        doc = await pc_client.paginate("households", params, max_records=max_records)
        return doc.get("data", [])

    @mcp.tool()
    async def get_household_members(
        household_id: str, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        List the people who belong to a specific household.

        Args:
            household_id: The ID of the household.
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of people in the household.
        """
        doc = await pc_client.paginate(
            f"households/{household_id}/people", {}, max_records=max_records
        )
        return doc.get("data", [])

    @mcp.tool()
    async def list_campuses() -> List[Dict[str, Any]]:
        """
        List all campuses in the organization.

        Returns:
            List of campus resources.
        """
        doc = await pc_client.get("campuses", {})
        return doc.get("data", [])

    @mcp.tool()
    async def list_forms(
        active_only: bool = False, max_records: int = DEFAULT_MAX_RECORDS
    ) -> List[Dict[str, Any]]:
        """
        List forms.

        Args:
            active_only: If True, return only active (non-archived) forms.
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of form resources.
        """
        params: Dict[str, Any] = {}
        if active_only:
            params["where[active]"] = "true"
        doc = await pc_client.paginate("forms", params, max_records=max_records)
        return doc.get("data", [])

    @mcp.tool()
    async def list_people_lists(max_records: int = DEFAULT_MAX_RECORDS) -> List[Dict[str, Any]]:
        """
        List the People Lists (saved segments) in the organization.

        Useful for discovering list names to pass to list_people_in_list.

        Args:
            max_records: Maximum number of records to page through (default 500).

        Returns:
            List of {id, name, total_people} summaries.
        """
        doc = await pc_client.paginate("lists", {}, max_records=max_records)
        summaries = []
        for lst in doc.get("data", []):
            attrs = lst.get("attributes", {})
            summaries.append(
                {
                    "id": lst.get("id"),
                    "name": attrs.get("name"),
                    "total_people": attrs.get("total_people"),
                }
            )
        return summaries

    @mcp.tool()
    async def get_person_contact_info(person_id: str) -> Dict[str, Any]:
        """
        Get a person's emails, phone numbers, and addresses.

        Args:
            person_id: The ID of the person.

        Returns:
            A dict with `emails`, `phone_numbers`, and `addresses` lists.
        """
        emails = (await pc_client.get(f"people/{person_id}/emails", {})).get("data", [])
        phones = (await pc_client.get(f"people/{person_id}/phone_numbers", {})).get("data", [])
        addresses = (await pc_client.get(f"people/{person_id}/addresses", {})).get("data", [])
        return {"emails": emails, "phone_numbers": phones, "addresses": addresses}

    @mcp.tool()
    async def find_person_by_email(email: str) -> Dict[str, Any]:
        """
        Find a person by their email address.

        Args:
            email: The exact email address to look up.

        Returns:
            The matching person resource, or an empty dict if none is found.
        """
        doc = await pc_client.get("emails", {"where[address]": email, "include": "person"})
        emails = doc.get("data", [])
        if not emails:
            return {}
        rel = emails[0].get("relationships", {}).get("person", {}).get("data")
        if not rel:
            return {}
        # /emails does not reliably sideload the person, so resolve it explicitly
        # (falling back to any included resource if present).
        index = _index_included(doc.get("included", []))
        person = index.get(f"{rel.get('type')}:{rel.get('id')}")
        if person:
            return person
        person_response = await pc_client.get(f"people/{rel['id']}")
        return person_response.get("data", {})
