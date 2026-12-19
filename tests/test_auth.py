"""Layer 5: OAuth code + PKCE, JWT validation, RBAC. No LLM."""
import time

import jwt
import pytest

import auth

REDIRECT = "http://127.0.0.1:8765/callback"


def _code(scope="helpdesk:ask", user="priya", challenge=None):
    verifier, ch = auth.new_pkce_pair()
    code = auth.authorize(user, f"{user}-pass", "helpdesk-cli", REDIRECT, scope, challenge or ch, "S256")
    return code, verifier


def test_pkce_flow_issues_valid_token():
    code, verifier = _code()
    p = auth.verify_token(auth.exchange_code(code, "helpdesk-cli", REDIRECT, verifier)["access_token"])
    assert (p.id, p.role) == ("E42", "employee")


def test_code_is_single_use():
    code, verifier = _code()
    auth.exchange_code(code, "helpdesk-cli", REDIRECT, verifier)
    with pytest.raises(auth.OAuthError):
        auth.exchange_code(code, "helpdesk-cli", REDIRECT, verifier)


def test_wrong_pkce_verifier_rejected():
    code, _ = _code()
    with pytest.raises(auth.OAuthError, match="PKCE"):
        auth.exchange_code(code, "helpdesk-cli", REDIRECT, "x" * 64)


def test_redirect_uri_must_match_exactly():
    with pytest.raises(auth.OAuthError):
        auth.authorize("priya", "priya-pass", "helpdesk-cli", REDIRECT + "/evil", "helpdesk:ask",
                       auth.new_pkce_pair()[1], "S256")


def test_wrong_password_rejected():
    with pytest.raises(auth.OAuthError):
        auth.authorize("priya", "nope", "helpdesk-cli", REDIRECT, "helpdesk:ask", auth.new_pkce_pair()[1], "S256")


def test_expired_token_rejected():
    tok = auth.issue_access_token("priya", {"helpdesk:ask"}, "helpdesk-cli", ttl_s=-5)["access_token"]
    with pytest.raises(auth.AuthError, match="expired"):
        auth.verify_token(tok)


def test_wrong_audience_and_alg_none_rejected():
    now = int(time.time())
    claims = {"iss": auth.ISSUER, "aud": "other-api", "sub": "E42", "iat": now, "exp": now + 60}
    with pytest.raises(auth.AuthError):
        auth.verify_token(jwt.encode(claims, auth.SECRET, algorithm="HS256"))
    claims["aud"] = auth.AUDIENCE
    unsigned = jwt.encode(claims, None, algorithm="none")
    with pytest.raises(auth.AuthError):
        auth.verify_token(unsigned)


def test_tampered_token_rejected():
    tok = auth.issue_access_token("priya", {"helpdesk:ask"}, "helpdesk-cli")["access_token"]
    head, body, sig = tok.split(".")
    with pytest.raises(auth.AuthError):
        auth.verify_token(f"{head}.{body}.{sig[:-2]}AA")


def _p(user, scopes):
    return auth.verify_token(auth.issue_access_token(user, scopes, "helpdesk-cli")["access_token"])


def test_rbac_doc_scopes():
    assert _p("priya", {"helpdesk:ask"}).doc_scopes == {"general"}
    assert _p("sam", {"helpdesk:ask"}).doc_scopes == {"general", "hr-confidential"}
    assert _p("casey", {"helpdesk:ask"}).allowed_tools == set()


def test_write_tool_needs_write_scope():
    assert "create_ticket" not in _p("priya", {"helpdesk:ask"}).allowed_tools
    assert "create_ticket" in _p("priya", {"helpdesk:ask", "tickets:write"}).allowed_tools
