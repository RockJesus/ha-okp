"""refresh_coolkit_by_rt: what a rejected renewal is allowed to conclude.

The refresh endpoint was measured directly (throwaway hex tokens): a missing
``authorization`` header is answered ``400 "authorization" is required``, while
a well-formed but unknown token is answered ``401 cannot found access token
info``. Both arrive with HTTP 200, error in the body.

That distinction is the whole point of these tests. The renewal used to try a
"no header" candidate last, so its 400 overwrote the real 401 and a session
that had been revoked upstream looked like an integration that forgot a header
- it stayed misreported for days, with every entity ``unknown`` and no reauth
prompt. A 401 must now mean "the session is gone", and nothing may lose that.
"""
from __future__ import annotations

import asyncio

import pytest

from custom_components.okp_cloud.api import OkpApi, OkpApiError, OkpAuthError

RT = "a" * 48
AT = "b" * 48

MISSING_HEADER = {"error": 400, "msg": '"authorization" is required'}
UNKNOWN_TOKEN = {"error": 401, "msg": "cannot found access token info"}


class _Resp:
    def __init__(self, body: dict) -> None:
        self._body = body

    async def json(self, content_type: str | None = None) -> dict:  # noqa: ARG002
        return self._body


class _Post:
    def __init__(self, session: "_Session") -> None:
        self._session = session

    async def __aenter__(self) -> _Resp:
        return _Resp(self._session.answer(self._session.calls[-1]))

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Session:
    """Answers each refresh attempt by inspecting its Authorization header."""

    def __init__(self, answers: dict[str | None, dict]) -> None:
        self.answers = answers
        self.calls: list[dict | None] = []

    def answer(self, headers: dict | None) -> dict:
        auth = (headers or {}).get("authorization")
        if auth is None:
            return MISSING_HEADER
        token = auth.removeprefix("Bearer ")
        for known, body in self.answers.items():
            if known == token:
                return body
        return UNKNOWN_TOKEN

    def post(self, url, json=None, headers=None, timeout=None):  # noqa: A002
        self.calls.append(headers)
        return _Post(self)


def _api(session: _Session, rt: str = RT, at: str | None = AT) -> OkpApi:
    api = OkpApi(session)  # type: ignore[arg-type]
    api.coolkit_rt = rt
    api.coolkit_at = at
    return api


def test_no_candidate_omits_the_authorization_header():
    session = _Session({})
    api = _api(session)
    with pytest.raises(OkpApiError):
        asyncio.run(api.refresh_coolkit_by_rt())
    assert all(
        (h or {}).get("authorization") for h in session.calls
    ), "a header-less probe can only add a misleading 400"


def test_every_token_unknown_marks_the_session_revoked_but_keeps_the_rt():
    session = _Session({})
    api = _api(session)
    with pytest.raises(OkpApiError) as excinfo:
        asyncio.run(api.refresh_coolkit_by_rt())
    assert api.session_revoked is True
    # Never discard the only credential that does not need the phone app.
    assert api.coolkit_rt == RT
    assert api.coolkit_rt_rejected_at == 0
    message = str(excinfo.value)
    assert "401" in message and "cannot found access token info" in message
    assert "authorization\" is required" not in message
    assert api.session_end_reason == "session_superseded"


def test_rt_only_rejection_counts_as_revoked():
    """Only the rt stored: the endpoint's own credential answered 401.

    A refresh route authenticates the client with the refresh token itself, so
    a 401 there is the endpoint saying it does not know this session. Erring
    towards "revoked" is deliberate: the cost is one reauth prompt, while the
    opposite error left every entity ``unknown`` for days.
    """
    session = _Session({})
    api = _api(session, at=None)
    with pytest.raises(OkpApiError):
        asyncio.run(api.refresh_coolkit_by_rt())
    assert api.session_revoked is True  # all *stored* candidates were 401
    assert len(api.last_refresh_attempts) == 1


def test_access_token_candidate_can_still_renew():
    session = _Session({AT: {"error": None, "data": {"at": "c" * 48, "rt": RT}}})
    api = _api(session)
    assert asyncio.run(api.refresh_coolkit_by_rt()) is True
    assert api.coolkit_at == "c" * 48
    assert api.session_revoked is False
    assert api.last_refresh_attempts == [
        "refresh token -> 401: cannot found access token info",
        "access token -> ok",
    ]


def test_success_clears_a_previous_revocation_flag():
    session = _Session({RT: {"error": None, "data": {"at": "d" * 48, "rt": RT}}})
    api = _api(session)
    api.session_revoked = True
    assert asyncio.run(api.refresh_coolkit_by_rt()) is True
    assert api.session_revoked is False


def test_rate_limit_style_verdict_is_not_swallowed_by_later_candidates():
    """402 from the rt is a verdict about the token: stop and clear it."""
    session = _Session({RT: {"error": 402, "msg": "token expired"}})
    api = _api(session)
    with pytest.raises(OkpApiError):
        asyncio.run(api.refresh_coolkit_by_rt())
    assert api.coolkit_rt is None
    assert api.coolkit_rt_reject_count == 1
    assert len(session.calls) == 1
    assert api.session_end_reason == "refresh_token_rejected"


def test_revoked_session_surfaces_as_an_auth_error_not_a_plain_api_error():
    """ensure_coolkit_token must let the coordinator's auth branch see this.

    A renewal failure used to be re-raised as ``OkpApiError`` while a refresh
    token was still held - deliberately, so it would not fall back to the
    app-dependent login route. But the coordinator only counts failures and
    asks HA to start the reauth flow in its ``OkpAuthError`` branch, so every
    cycle failed there, typed as "not auth", and the prompt never appeared.
    """
    session = _Session({})
    api = _api(session)
    api.at_rejected = True  # force a renewal instead of an early return
    with pytest.raises(OkpAuthError):
        asyncio.run(api.ensure_coolkit_token())
    assert api.session_revoked is True
    assert api.coolkit_rt == RT


def test_transient_renewal_failure_stays_a_plain_api_error():
    """A 400 is about the request, not the session - do not spend the session."""
    session = _Session({})
    api = _api(session)
    api.coolkit_at = None
    api.at_rejected = True
    # 400 for every candidate: neither token was ever judged.
    def post(url, json=None, headers=None, timeout=None):  # noqa: A002
        session.calls.append({"authorization": "Bearer " + "c" * 48})
        return _Post(session)

    session.answer = lambda headers: {"error": 400, "msg": "bad request"}
    session.post = post
    with pytest.raises(OkpApiError) as excinfo:
        asyncio.run(api.ensure_coolkit_token())
    assert not isinstance(excinfo.value, OkpAuthError)
    assert api.session_revoked is False
