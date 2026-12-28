"""기존 호스트 세션에 연결된 피드백 전용 토큰."""
import os
import re
import time

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.responses import JSONResponse

router = APIRouter()


def configuration():
    secret = os.getenv("FEEDBACK_INTEGRATION_SECRET_BOILEROPS", "")
    project = os.getenv("FEEDBACK_PROJECT_KEY", "boiler-ops-agent")
    issuer = os.getenv("FEEDBACK_TOKEN_ISSUER", "boiler-ops-agent")
    audience = os.getenv("FEEDBACK_TOKEN_AUDIENCE", "feedback-hub")
    if len(secret.encode()) < 32 or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", project) or not issuer or not audience:
        raise HTTPException(503, "Feedback integration is not configured")
    return secret, project, issuer, audience


def jwt_library():
    try:
        import jwt
    except ImportError:
        raise HTTPException(503, "Feedback token dependency is unavailable") from None
    return jwt


def feedback_principal(scope, security):
    values = [value for name, value in scope["headers"] if name.lower() == b"authorization"]
    if len(values) != 1 or not values[0].startswith(b"Bearer ") or len(values[0]) > 8192:
        raise HTTPException(401, "Feedback token required")
    secret, project, issuer, audience = configuration()
    jwt = jwt_library()
    try:
        token = values[0][7:].decode("ascii")
        claims = jwt.decode(token, secret, algorithms=["HS256"], issuer=issuer, audience=audience,
                            options={"require": ["iss", "aud", "sub", "iat", "exp", "project_key", "sid"]})
        if (type(claims["iat"]) is not int or type(claims["exp"]) is not int
                or not 0 < claims["exp"] - claims["iat"] <= 300 or claims["project_key"] != project
                or not isinstance(claims["sid"], str) or not re.fullmatch(r"[a-f0-9]{64}", claims["sid"])):
            raise ValueError("Invalid claims")
    except (jwt.PyJWTError, ValueError, UnicodeError):
        raise HTTPException(401, "Invalid feedback token") from None
    session = security.sessions.get(claims["sid"])
    if session is None or session.expires_at <= time.time() or session.principal.user_id != claims["sub"]:
        raise HTTPException(401, "Host session expired")
    return session.principal


@router.get("/api/feedback-token")
async def feedback_token(request: Request):
    security = request.app.state.security
    sid = security.session_key(request.scope)
    session = security.sessions.get(sid)
    now = int(time.time())
    if session is None or int(session.expires_at) <= now:
        raise HTTPException(401, "Host session expired")
    secret, project, issuer, audience = configuration()
    jwt = jwt_library()
    expiry = min(now + 300, int(session.expires_at))
    try:
        token = jwt.encode({"iss": issuer, "aud": audience, "sub": request.state.principal.user_id,
                            "iat": now, "exp": expiry, "project_key": project, "sid": sid}, secret, algorithm="HS256")
    except jwt.PyJWTError:
        raise HTTPException(503, "Feedback integration is not configured") from None
    return JSONResponse({"token": token, "project_key": project, "expires_at": expiry},
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@router.get("/api/feedback-session")
async def feedback_session():
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
