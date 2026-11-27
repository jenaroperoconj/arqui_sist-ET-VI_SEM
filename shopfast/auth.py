"""HS256 bearer tokens for a trusted ShopFast issuer and one API audience."""
import base64
import hashlib
import hmac
import json
import re
import time


class InvalidToken(ValueError):
    pass


def _encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class Tokens:
    def __init__(self, secret, issuer, audience):
        self.key = secret.encode("utf-8")
        self.issuer = issuer
        self.audience = audience

    @property
    def configured(self):
        return len(self.key) >= 32

    def issue_demo(self, subject, lifetime=900):
        if not self.configured:
            raise RuntimeError("Token signing key is missing or too short")
        now = int(time.time())
        claims = {"sub": subject, "iat": now, "exp": now + lifetime,
                  "iss": self.issuer, "aud": self.audience}
        header = _encode(b'{"alg":"HS256","typ":"JWT"}')
        payload = _encode(json.dumps(claims, separators=(",", ":")).encode())
        message = header + "." + payload
        return message + "." + _encode(hmac.digest(self.key, message.encode(), hashlib.sha256))

    def verify(self, authorization):
        try:
            scheme, token = authorization.split()
            if not self.configured or scheme.lower() != "bearer" or len(token) > 4096:
                raise ValueError
            head, payload, signature = token.split(".")
            header = json.loads(_decode(head))
            if not isinstance(header, dict) or header.get("alg") != "HS256" or "crit" in header:
                raise ValueError
            expected = _encode(hmac.digest(self.key, (head + "." + payload).encode("ascii"), hashlib.sha256))
            if not hmac.compare_digest(expected, signature):
                raise ValueError
            claims = json.loads(_decode(payload))
            now = time.time()
            if not isinstance(claims, dict) or claims.get("iss") != self.issuer:
                raise ValueError
            audience = claims.get("aud")
            if audience != self.audience and not (isinstance(audience, list) and self.audience in audience):
                raise ValueError
            if type(claims.get("exp")) is not int or claims["exp"] <= now:
                raise ValueError
            if "nbf" in claims and (type(claims["nbf"]) is not int or claims["nbf"] > now):
                raise ValueError
            if not isinstance(claims.get("sub"), str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", claims["sub"]):
                raise ValueError
            if not isinstance(claims.get("scope", ""), str):
                raise ValueError
            return claims
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError) as exc:
            raise InvalidToken("Invalid or expired credentials") from exc
