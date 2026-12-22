# Documentation
"""
GitHub API

The single low-level door to GitHub. Sends one GraphQL or REST request and returns its data.

GitHub's GraphQL API can answer HTTP 200 and still report errors inside the response body,
so every response is checked for an "errors" field as well as for HTTP failures. Either
case raises GitHubApiError with GitHub's own message. Nothing is retried or swallowed. A
request refused for the account's rate limit raises GitHubRateLimitError, so callers can
tell "ask again later" from a request that is wrong.

Higher-level modules (board.py, pull_requests.py) build the requests; this module only
carries them. REST is used only where GraphQL has no equivalent that fits, such as opening
pull requests.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict

# Regular imports
import requests
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.datatypes.errors import RateLimitError, ToolError


# ------------------------------------
# --- Constants
# ------------------------------------

# GitHub endpoints
GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL    = "https://api.github.com"

# The host of GitHub itself; any other host is a GitHub Enterprise server, whose API sits under /api
HOST_GITHUB = "github.com"

# Seconds to wait for GitHub before failing
REQUEST_TIMEOUT_SECONDS = 30

# How GitHub says an account has asked too much: a GraphQL error of this type, or one of these HTTP statuses with
# this phrase in the answer (its hourly limit and its limit on bursts both say it)
GRAPHQL_RATE_LIMIT = "RATE_LIMIT"
HTTP_RATE_LIMIT    = (403, 429)
RATE_LIMIT_PHRASE  = "rate limit"


# ------------------------------------
# --- Data structures
# ------------------------------------

# What a GitHub engine needs to reach GitHub
@dataclass(frozen=True)
class GithubSettings:
    """
    How the GitHub engines reach GitHub.

    --- Attributes ---
    github_token
        A personal access token of the account the platform acts as.
    board_owner
        The login that owns the board; empty where no board is involved.
    github_host
        The host: github.com, or a GitHub Enterprise server's.
    """

    github_token : str = field(repr=False)
    board_owner  : str = ""
    github_host  : str = "github.com"


# ------------------------------------
# --- Errors
# ------------------------------------

# Signal that GitHub rejected or failed a request
class GitHubApiError(ToolError):
    """Raised when a GitHub request fails at the HTTP or GraphQL level."""


# Signal that GitHub refused a request for the account's rate limit
class GitHubRateLimitError(GitHubApiError, RateLimitError):
    """Raised when GitHub refuses a request because the account has used up its requests for now."""


# ------------------------------------
# --- Functions
# ------------------------------------

# Pull the data out of a GraphQL response, raising on reported errors
def extract_graphql_data(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Return the "data" part of a GraphQL response, or raise if GitHub reported errors.

    --- Arguments ---
    payload
        Decoded JSON body of a GraphQL response. Untyped because it is raw API output.
    --- Returns ---
        The response's "data" object.
    --- Raises ---
    GitHubRateLimitError
        If GitHub refused the request for the account's rate limit.
    GitHubApiError
        If the response contains an "errors" field or has no data.
    """

    # Raise on reported errors, a rate limit as its own kind
    if "errors" in payload:
        messages = [error["message"] for error in payload["errors"]]
        is_limited = any(error.get("type") == GRAPHQL_RATE_LIMIT for error in payload["errors"])
        error_type = GitHubRateLimitError if is_limited else GitHubApiError
        raise error_type("GitHub GraphQL error: " + "; ".join(messages))

    # Raise on missing data
    if "data" not in payload or payload["data"] is None:
        raise GitHubApiError(f"GitHub GraphQL response has no data: {payload}")

    # Return data
    data = payload["data"]
    return data


# Build the error for a request GitHub answered with an HTTP failure
def build_http_error(status_code: int, text: str, *, request: str = "") -> GitHubApiError:
    """
    Return the error to raise for an HTTP failure: a rate limit error when GitHub says the account asked too much.

    --- Arguments ---
    status_code
        The HTTP status GitHub answered with.
    text
        The answer's text.
    request
        The request, such as "GET /user", for the message. Empty leaves it out.
    --- Returns ---
        The error, not yet raised.
    """

    # Tell a rate limit from any other failure
    is_limited = status_code in HTTP_RATE_LIMIT and RATE_LIMIT_PHRASE in text.lower()
    error_type = GitHubRateLimitError if is_limited else GitHubApiError
    where = f" for {request}" if request != "" else ""
    error = error_type(f"GitHub returned HTTP {status_code}{where}: {text}")

    # Return output
    return error


# Find where a GitHub host answers API requests
def get_api_urls(host: str = HOST_GITHUB) -> tuple[str, str]:
    """
    Return the REST and GraphQL addresses of a GitHub host: github.com's own, or a GitHub Enterprise server's.
    """
    if host == HOST_GITHUB:
        return REST_URL, GRAPHQL_URL
    return f"https://{host}/api/v3", f"https://{host}/api/graphql"


# Send one GraphQL request to GitHub
def run_graphql(query: str, variables: Dict[str, Any], token: str, *, host: str = HOST_GITHUB) -> Dict[str, Any]:
    """
    Send a GraphQL query or mutation to GitHub and return its data.

    --- Arguments ---
    query
        GraphQL query or mutation text.
    variables
        Values for the query's variables. Untyped because GraphQL variables vary per query.
    token
        GitHub token used to authenticate.
    --- Returns ---
        The response's "data" object.
    --- Raises ---
    GitHubApiError
        If the HTTP request fails or GitHub reports errors.
    """

    # Send request
    response = requests.post(
        url=get_api_urls(host=host)[1],
        json={"query": query, "variables": variables},
        headers={"Authorization": f"Bearer {token}"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )

    # Raise on HTTP failure
    if response.status_code != 200:
        raise build_http_error(response.status_code, response.text)

    # Extract data
    data = extract_graphql_data(payload=response.json())

    # Return output
    return data


# Send one REST request to GitHub
def run_rest(
    method: str,
    path: str,
    token: str,
    *,
    body: Dict[str, Any] | None = None,
    host: str = HOST_GITHUB,
) -> Any:  # noqa: ANN401 (GitHub's JSON, whose shape depends on the endpoint)
    """
    Send a REST request to GitHub and return its decoded JSON.

    --- Arguments ---
    method
        HTTP method, such as "GET" or "POST".
    path
        Path after the API root, such as "/repos/owner/name/pulls".
    token
        GitHub token used to authenticate.
    body
        JSON body to send, if any. Untyped because request bodies vary per endpoint.
    --- Returns ---
        The decoded JSON response, or None for an empty one. Untyped because it is raw API output.
    --- Raises ---
    GitHubApiError
        If GitHub answers with an HTTP error.
    """

    # Send request
    response = requests.request(
        method=method,
        url=get_api_urls(host=host)[0] + path,
        json=body,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )

    # Raise on HTTP failure
    if response.status_code >= 400:
        raise build_http_error(response.status_code, response.text, request=f"{method} {path}")

    # Return output
    data = response.json() if response.text.strip() != "" else None
    return data


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs offline on sample responses."""

    # A successful response returns its data
    payload_ok = {"data": {"viewer": {"login": "factory-bot"}}}
    data = extract_graphql_data(payload=payload_ok)
    assert data["viewer"]["login"] == "factory-bot"

    # A response with errors fails loudly with GitHub's message
    payload_error = {
        "data": None,
        "errors": [{"message": "Could not resolve to a ProjectV2 with the number 99."}],
    }
    try:
        extract_graphql_data(payload=payload_error)
        raise AssertionError("Expected an error response to raise")
    except GitHubApiError as error:
        assert "number 99" in str(error)

    # A refusal for the rate limit is its own error, from GraphQL and from HTTP, and still a GitHub error
    payload_limited = {"errors": [{"type": "RATE_LIMIT", "message": "API rate limit exceeded for user ID 1."}]}
    try:
        extract_graphql_data(payload=payload_limited)
        raise AssertionError("Expected a rate limit to raise")
    except GitHubRateLimitError as error:
        assert "rate limit exceeded" in str(error) and isinstance(error, RateLimitError)
    limited = build_http_error(403, "You have exceeded a secondary rate limit.", request="GET /user")
    assert isinstance(limited, GitHubRateLimitError) and "HTTP 403 for GET /user: You have" in str(limited)
    assert isinstance(build_http_error(429, "API rate limit exceeded"), GitHubRateLimitError)
    forbidden = build_http_error(403, "Resource not accessible by personal access token")
    assert not isinstance(forbidden, RateLimitError) and str(forbidden).startswith("GitHub returned HTTP 403: ")

    # GitHub Enterprise answers under /api on its own host
    assert get_api_urls() == (REST_URL, GRAPHQL_URL)
    assert get_api_urls(host="git.example.test") == ("https://git.example.test/api/v3",
                                                     "https://git.example.test/api/graphql")

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
