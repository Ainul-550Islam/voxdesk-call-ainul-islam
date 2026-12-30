"""F3: the public call page is public on purpose, and says so in three places.

The shareable page is the one surface in the dashboard that a stranger reaches.
Its failure mode is not an exception, it is a *redirect*: if the page borrows the
operator's API client, the first 401 sends the visitor to `/login`, and the link
they were given dead-ends on a form they have no account for. Nothing in a type
checker or a unit test catches that; a grep does.

So the assertions here are deliberately narrow and structural. They do not claim
the page renders, because nothing in this repository's test suite runs React.
What they do claim is that each of the four properties the feature depends on is
present in the shipped source:

1. the page talks to `/api/public/call-links/*` and never imports `@/lib/api`;
2. both anonymous requests opt out of credentials, so no operator cookie or token
   rides along on a public call;
3. the middleware grants the microphone for `/call/<key>` documents only, and
   matches that shape and no other — the pattern itself is executed here rather
   than described;
4. the public endpoints the page relies on still exist in the backend router.

The one piece of real behaviour is (3): the middleware's `PUBLIC_CALL_PATH`
literal is lifted out of the TypeScript and run against a table of paths. A
regex that also matched `/dashboard/call/x` would silently hand out microphone
permission to the console, which is the kind of mistake a reader skims past.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DASHBOARD = REPO / "dashboard-next"
PAGE = DASHBOARD / "app" / "call" / "[key]" / "page.tsx"
MIDDLEWARE = DASHBOARD / "middleware.ts"
ROUTES = REPO / "app" / "api" / "call_link_routes.py"


def test_the_public_call_page_is_present() -> None:
    assert PAGE.is_file(), f"missing {PAGE}"
    source = PAGE.read_text(encoding="utf-8")
    assert '"use client"' in source
    assert "VoxDeskWebClient" in source


def test_the_public_call_page_never_uses_the_operator_api_client() -> None:
    """`@/lib/api` attaches the operator token and redirects to /login on 401."""
    source = PAGE.read_text(encoding="utf-8")
    # The file's own header explains *why* it avoids that client, so a plain
    # substring check would flag the explanation. Look for the import itself.
    assert 'from "@/lib/api"' not in source
    assert 'import("@/lib/api")' not in source
    assert "redirect(" not in source
    assert '"/login"' not in source          # no navigation to the login form


def test_both_anonymous_requests_opt_out_of_credentials() -> None:
    source = PAGE.read_text(encoding="utf-8")
    assert 'credentials: "omit"' in source
    assert "/api/public/call-links/" in source
    assert "/session" in source
    # Exactly two network calls, and every one of them opts out of credentials.
    assert source.count("await fetch(") == 2
    assert source.count('credentials: "omit"') >= 2


def test_the_page_fetches_the_two_public_endpoints_the_backend_serves() -> None:
    backend = ROUTES.read_text(encoding="utf-8")
    assert '/api/public/call-links/{public_key}"' in backend
    assert '/api/public/call-links/{public_key}/session"' in backend
    page = PAGE.read_text(encoding="utf-8")
    assert "`/api/public/call-links/${encodeURIComponent(publicKey)}`" in page
    assert "`/api/public/call-links/${encodeURIComponent(publicKey)}/session`" in page


def test_the_middleware_grants_the_microphone_for_call_documents() -> None:
    source = MIDDLEWARE.read_text(encoding="utf-8")
    assert "Permissions-Policy" in source
    assert "microphone=(self)" in source
    assert "camera=()" in source and "geolocation=()" in source
    assert "X-Robots-Tag" in source                      # a working key must not be indexed
    assert "isPublicCallPath" in source


def _public_call_pattern() -> re.Pattern[str]:
    """Lift `PUBLIC_CALL_PATH = /…/` out of the middleware and compile it."""
    source = MIDDLEWARE.read_text(encoding="utf-8")
    match = re.search(r"const PUBLIC_CALL_PATH = /(.+)/;", source)
    assert match is not None, "PUBLIC_CALL_PATH literal not found in middleware.ts"
    return re.compile(match.group(1))


@pytest.mark.parametrize(
    "pathname, expected",
    [
        ("/call/vdcl_" + "a" * 43, True),
        ("/call/vdcl_abc-123_XYZ", True),
        ("/call/abc", True),
        ("/call/vdcl_abc/", True),
        ("/call/", False),
        ("/call", False),
        ("/call/a/b", False),
        ("/dashboard/call/vdcl_abc", False),
        ("/dashboard/web-calls", False),
        ("/api/public/call-links/vdcl_abc", False),
    ],
)
def test_only_call_document_paths_get_the_microphone(pathname: str, expected: bool) -> None:
    pattern = _public_call_pattern()
    assert (pattern.match(pathname) is not None) is expected


def test_the_middleware_still_mints_a_csp_nonce() -> None:
    """The layer added for F3 must not have displaced the nonce it was added to."""
    source = MIDDLEWARE.read_text(encoding="utf-8")
    assert "nonce-" in source
    assert "Content-Security-Policy" in source
    assert "strict-dynamic" in source
