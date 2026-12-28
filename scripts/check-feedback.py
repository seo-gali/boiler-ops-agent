"""격리된 실제 ASGI 피드백 인증 경계 검사."""
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
import time
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
spec = importlib.util.spec_from_file_location("existing_security_checks", root / "scripts/check-security.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
request = module.request
from backend.app.main import create_app
from backend.app.security import Security


async def run():
    key, secret = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    environment = {"APP_PUBLIC_ORIGIN": "https://boiler.example", "AUTH_SESSION_SECONDS": "3600",
        "AUTH_USERS_JSON": json.dumps([{"user_id": "operator", "role": "operator", "key_hash": hashlib.sha256(key.encode()).hexdigest()}])}
    checks = []
    with patch.dict(os.environ, environment, clear=True):
        app = create_app()
        app.state.security = Security()
        assert (await request(app, "/api/feedback-token"))[0] == 401
        checks.append("anonymous token request denied")
        status, headers, _ = await request(app, "/api/session", method="POST", origin=environment["APP_PUBLIC_ORIGIN"], body={"user_id": "operator", "access_key": key})
        assert status == 200
        cookie = headers[b"set-cookie"].decode().split(";", 1)[0]
        assert (await request(app, "/api/feedback-token", cookie=cookie))[0] == 503
        checks.append("unconfigured integration unavailable without exposing secrets")
        if "--configuration-only" in sys.argv:
            return {"passed": True, "checks": checks, "signed_jwt_verified": False}
        if importlib.util.find_spec("jwt") is None:
            return {"passed": False, "checks": checks, "blocked": "PyJWT 2.15.1 is not installed", "signed_jwt_verified": False}
        import jwt
        assert jwt.__version__ == "2.15.1"
        os.environ["FEEDBACK_INTEGRATION_SECRET_BOILEROPS"] = secret
        status, headers, raw = await request(app, "/api/feedback-token", cookie=cookie)
        assert status == 200 and headers[b"cache-control"] == b"no-store"
        token = json.loads(raw)["token"]
        claims = jwt.decode(token, secret, algorithms=["HS256"], issuer="boiler-ops-agent", audience="feedback-hub")
        assert claims["sub"] == "operator" and claims["project_key"] == "boiler-ops-agent"
        assert 0 < claims["exp"] - claims["iat"] <= 300
        checks.append("real HS256 signature and bounded required claims")
        bearer = ((b"authorization", ("Bearer " + token).encode()),)
        assert (await request(app, "/api/feedback-session", extra=bearer))[0] == 204
        for change in [{"exp": int(time.time()) - 1}, {"iss": "wrong"}, {"aud": "wrong"}, {"sub": "other"}, {"project_key": "other"}, {"sid": "0" * 64}, {"exp": claims["iat"] + 301}]:
            forged = jwt.encode({**claims, **change}, secret, algorithm="HS256")
            assert (await request(app, "/api/feedback-session", extra=((b"authorization", ("Bearer " + forged).encode()),)))[0] == 401
        parts = token.split(".")
        parts[2] = ("a" if parts[2][0] != "a" else "b") + parts[2][1:]
        assert (await request(app, "/api/feedback-session", extra=((b"authorization", ("Bearer " + ".".join(parts)).encode()),)))[0] == 401
        checks.append("invalid signature, expiry, issuer, audience, project and session rejected")
        assert (await request(app, "/api/session", method="DELETE", cookie=cookie, origin=environment["APP_PUBLIC_ORIGIN"]))[0] == 200
        assert (await request(app, "/api/feedback-session", extra=bearer))[0] == 401
        assert (await request(app, "/api/feedback-token", cookie=cookie))[0] == 401
        checks.append("logout rejects old feedback token and old host cookie")
        return {"passed": True, "checks": checks, "signed_jwt_verified": True}


if __name__ == "__main__":
    result = asyncio.run(run())
    print(json.dumps(result))
    sys.exit(0 if result["passed"] else 2)
