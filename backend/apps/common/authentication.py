"""Independent Supabase JWT verification using asymmetric JWKS and fail-closed checks."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any

import jwt
from django.conf import settings
from django.core.exceptions import ValidationError
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.request import Request

from apps.common.redis_client import RedisUnavailableError, hash_identifier, is_session_revoked

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SupabasePrincipal:
    """
    Verified authenticated request principal.
    Intentionally excludes raw phone numbers, passwords, tokens, and editable user_metadata.
    """

    auth_user_id: uuid.UUID
    session_reference: str | None
    role: str
    token_exp: int | None
    jwt_phone_hmac: bytes | None = None

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_anonymous(self) -> bool:
        return False

    def __str__(self) -> str:
        return f"principal:{self.auth_user_id}"


def _default_fetch_jwks(jwks_url: str, timeout: float = 3.0) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(jwks_url)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise AuthenticationFailed("Invalid JWKS endpoint URL.")
    req = urllib.request.Request(  # noqa: S310
        jwks_url,
        headers={"Accept": "application/json", "User-Agent": "privacy-messaging-backend/1.0"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        if resp.status != 200:
            raise AuthenticationFailed("Signing key endpoint returned unexpected status.")
        payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise AuthenticationFailed("Invalid JWKS payload structure.")
        return payload


class SupabaseJwtVerifier:
    """Thread-safe verifier with JWKS caching, unknown-kid cooldown, and rotation refresh."""

    _UNKNOWN_KID_CACHE_MAX_SIZE = 256

    def __init__(self, *, jwks_fetcher: Any = None) -> None:
        self._jwks_fetcher = jwks_fetcher or _default_fetch_jwks
        self._lock = threading.Lock()
        self._cache_url: str = ""
        self._cached_keys: dict[str, Any] = {}
        self._fetched_at: float = 0.0
        self._last_unknown_kid_refresh_at: float | None = None
        self._negative_kid_cache: dict[str, float] = {}

    def reset_cache(self) -> None:
        with self._lock:
            self._cache_url = ""
            self._cached_keys = {}
            self._fetched_at = 0.0
            self._last_unknown_kid_refresh_at = None
            self._negative_kid_cache.clear()

    def _refresh_jwks(self, jwks_url: str) -> dict[str, Any]:
        if not jwks_url:
            raise AuthenticationFailed("Authentication verification endpoint is not configured.")
        try:
            jwks_data = self._jwks_fetcher(jwks_url)
        except AuthenticationFailed:
            raise
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            ValueError,
            OSError,
        ) as exc:
            logger.error("JWKS retrieval failed (%s).", type(exc).__name__)
            raise AuthenticationFailed("Unable to verify token signing key.") from exc

        key_map: dict[str, Any] = {}
        for jwk_dict in jwks_data.get("keys", []):
            if not isinstance(jwk_dict, dict):
                continue
            kid = jwk_dict.get("kid")
            if not isinstance(kid, str) or not kid.strip():
                continue
            try:
                key_map[kid] = jwt.PyJWK.from_dict(jwk_dict).key
            except (jwt.PyJWKError, KeyError, TypeError, ValueError):
                continue

        if not key_map:
            raise AuthenticationFailed("No usable signing keys returned by JWKS.")
        self._cache_url = jwks_url
        self._cached_keys = key_map
        self._fetched_at = time.monotonic()
        for active_kid in key_map:
            self._negative_kid_cache.pop(active_kid, None)
        return key_map

    def _get_signing_key(self, kid: str) -> Any:
        jwks_url = getattr(settings, "SUPABASE_JWKS_URL", "")
        ttl = int(getattr(settings, "AUTH_JWKS_CACHE_TTL_SECONDS", 600))
        cooldown = int(getattr(settings, "AUTH_JWKS_UNKNOWN_KID_COOLDOWN_SECONDS", 15))
        now = time.monotonic()

        with self._lock:
            cache_valid = (
                self._cache_url == jwks_url
                and bool(self._cached_keys)
                and (now - self._fetched_at) < ttl
            )
            if not cache_valid:
                self._refresh_jwks(jwks_url)

            signing_key = self._cached_keys.get(kid)
            if signing_key is None:
                neg_expires = self._negative_kid_cache.get(kid)
                if neg_expires is not None and now < neg_expires:
                    raise AuthenticationFailed("Unknown token signing key identifier.")

                in_cooldown = (
                    self._last_unknown_kid_refresh_at is not None
                    and now >= self._last_unknown_kid_refresh_at
                    and (now - self._last_unknown_kid_refresh_at) < cooldown
                )
                if in_cooldown:
                    raise AuthenticationFailed("Unknown token signing key identifier.")

                # Key rotation: unknown kid triggers at most one JWKS refresh per cooldown window.
                self._last_unknown_kid_refresh_at = now
                self._refresh_jwks(jwks_url)
                signing_key = self._cached_keys.get(kid)
                if signing_key is None:
                    if len(self._negative_kid_cache) >= self._UNKNOWN_KID_CACHE_MAX_SIZE:
                        self._negative_kid_cache.pop(next(iter(self._negative_kid_cache)))
                    self._negative_kid_cache[kid] = time.monotonic() + cooldown

        if signing_key is None:
            raise AuthenticationFailed("Unknown token signing key identifier.")
        return signing_key

    def verify_access_token(self, token: str) -> SupabasePrincipal:
        """Cryptographically validate Supabase JWT and extract minimal safe principal."""
        if not token or not token.strip():
            raise AuthenticationFailed("Missing bearer token.")

        allowed_algs = list(getattr(settings, "SUPABASE_JWT_ALGORITHMS", ["ES256", "RS256"]))
        expected_issuer = getattr(settings, "SUPABASE_JWT_ISSUER", "")
        expected_audience = getattr(settings, "SUPABASE_JWT_AUDIENCE", "authenticated")
        if not expected_issuer:
            raise AuthenticationFailed("JWT issuer validation is not configured.")

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthenticationFailed("Malformed authentication token header.") from exc

        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in allowed_algs or alg.lower() == "none":
            raise AuthenticationFailed("Unsupported JWT signing algorithm.")

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise AuthenticationFailed("Missing signing key identifier.")

        signing_key = self._get_signing_key(kid)

        try:
            claims = jwt.decode(
                token,
                key=signing_key,
                algorithms=allowed_algs,
                audience=expected_audience,
                issuer=expected_issuer,
                leeway=10,
                options={
                    "require": ["exp", "sub", "iss", "aud"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationFailed("Authentication token has expired.") from exc
        except jwt.InvalidIssuerError as exc:
            raise AuthenticationFailed("Invalid token issuer.") from exc
        except jwt.InvalidAudienceError as exc:
            raise AuthenticationFailed("Invalid token audience.") from exc
        except jwt.ImmatureSignatureError as exc:
            raise AuthenticationFailed("Token is not valid yet.") from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationFailed("Authentication token verification failed.") from exc

        role = claims.get("role")
        if role != "authenticated":
            raise AuthenticationFailed("Insufficient token role.")

        raw_sub = claims.get("sub")
        if not isinstance(raw_sub, str) or not raw_sub.strip():
            raise AuthenticationFailed("Token subject missing.")

        try:
            auth_user_id = uuid.UUID(raw_sub)
        except ValueError as exc:
            raise AuthenticationFailed("Invalid token subject format.") from exc

        raw_session_id = claims.get("session_id")
        session_ref = (
            hash_identifier(str(raw_session_id))
            if isinstance(raw_session_id, str) and raw_session_id.strip()
            else None
        )

        try:
            if is_session_revoked(session_ref):
                raise AuthenticationFailed("Session has been revoked.")
        except RedisUnavailableError as exc:
            raise AuthenticationFailed("Session state validation unavailable.") from exc

        jwt_phone_hmac: bytes | None = None
        raw_phone = claims.get("phone")
        if isinstance(raw_phone, str) and raw_phone.strip():
            from apps.accounts.services import compute_phone_hmac

            # Supabase GoTrue stores verified E.164 numbers in JWT `phone` claims
            # without the leading '+' (e.g. "919876543210").
            candidate_phone = raw_phone.strip()
            if candidate_phone.isdigit():
                candidate_phone = f"+{candidate_phone}"

            hmac_secret = getattr(settings, "PHONE_HMAC_SECRET", b"")
            if hmac_secret:
                try:
                    jwt_phone_hmac = compute_phone_hmac(candidate_phone)
                except ValidationError as exc:
                    raise AuthenticationFailed("Invalid token phone claim.") from exc

        return SupabasePrincipal(
            auth_user_id=auth_user_id,
            session_reference=session_ref,
            role=str(role),
            token_exp=int(claims["exp"]) if "exp" in claims else None,
            jwt_phone_hmac=jwt_phone_hmac,
        )


default_jwt_verifier = SupabaseJwtVerifier()


class SupabaseJWTAuthentication(BaseAuthentication):
    """DRF authentication class enforcing verified Supabase Bearer JWTs."""

    keyword = "Bearer"

    def __init__(self, verifier: SupabaseJwtVerifier | None = None) -> None:
        self._verifier = verifier or default_jwt_verifier

    def authenticate(self, request: Request) -> tuple[SupabasePrincipal, dict[str, str]] | None:
        auth_header = get_authorization_header(request).split()
        if not auth_header:
            return None

        if len(auth_header) != 2 or auth_header[0].decode("utf-8", errors="ignore") != self.keyword:
            raise AuthenticationFailed("Invalid Authorization header format.")

        raw_token = auth_header[1].decode("utf-8", errors="ignore")
        principal = self._verifier.verify_access_token(raw_token)
        return principal, {"session_reference": principal.session_reference or ""}

    def authenticate_header(self, request: Request) -> str:
        return self.keyword
