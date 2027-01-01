# Copyright (c) 2026, Avunu LLC and contributors
# For license information, please see license.txt

"""The OpenID Connect side: the provider's discovery document and keys, and the authorization code flow
with PKCE. Who a verified token logs in is decided in `auth.py`, the same way for both sign-in modes."""

import base64
import hashlib
import hmac
import secrets
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from urllib.parse import urlencode, urlsplit

import frappe
import jwt
import requests
from frappe.www.login import sanitize_redirect

from jwt_bearer_auth.jwt_auth.doctype.jwt_auth_settings.jwt_auth_settings import (
	JWTAuthSettings,
)

if TYPE_CHECKING:
	from frappe.utils.redis_wrapper import RedisWrapper

CALLBACK_PATH = "/api/method/jwt_bearer_auth.auth.callback"
SCOPE = "openid email profile"

REQUEST_TIMEOUT_SECONDS = 10
DISCOVERY_TTL_SECONDS = 24 * 60 * 60
JWKS_TTL_SECONDS = 60 * 60
# A token nobody's key fits makes the app look for new keys, but not more often than this.
JWKS_REFRESH_SECONDS = 60
SIGN_IN_TTL_SECONDS = 10 * 60
CLOCK_LEEWAY_SECONDS = 60

# Public-key algorithms only: with an HMAC one, the provider's public key would pass for a shared secret.
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]

logger = frappe.logger("jwt_auth")


def get_cache() -> RedisWrapper:
	"""Frappe's cache, which is typed as missing until a site is initialised."""
	return cast("RedisWrapper", frappe.cache)


class ProviderError(Exception):
	"""The provider could not be reached, or answered with something unusable."""


class SignInError(Exception):
	"""This sign-in cannot be completed, through no fault of the provider's availability."""


class SignIn(NamedTuple):
	claims: dict[str, Any]
	redirect_to: str | None


# --- The provider -----------------------------------------------------------------------------------------


def _json_object(response: requests.Response, url: str) -> dict[str, Any]:
	try:
		data = response.json()
	except ValueError as e:
		raise ProviderError(f"{url} did not answer with JSON") from e
	if not isinstance(data, dict):
		raise ProviderError(f"{url} did not answer with a JSON object")
	return data


def _fetch(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
	try:
		response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
		response.raise_for_status()
	except requests.RequestException as e:
		raise ProviderError(f"could not load {url}: {e!r}") from e
	return _json_object(response, url)


def discover(issuer: str, fresh: bool = False) -> dict[str, Any]:
	"""The provider's discovery document, cached for a day."""
	cache_key = f"jwt_auth_discovery:{issuer}"
	if not fresh and (cached := get_cache().get_value(cache_key, expires=True)):
		return cached
	url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
	document = _fetch(url)
	for name in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
		if not document.get(name):
			raise ProviderError(f"{url} has no {name}")
	# Tokens are held to the document's issuer, so it has to be the one that was asked for.
	if document["issuer"].rstrip("/") != issuer.rstrip("/"):
		raise ProviderError(f"{url} belongs to another issuer: {document['issuer']}")
	get_cache().set_value(cache_key, document, expires_in_sec=DISCOVERY_TTL_SECONDS)
	return document


def _refresh_jwks(jwks_url: str) -> dict[str, Any]:
	jwks = _fetch(jwks_url)
	get_cache().set_value(f"jwt_auth_jwks:{jwks_url}", jwks, expires_in_sec=JWKS_TTL_SECONDS)
	get_cache().set_value(f"jwt_auth_jwks_fetched:{jwks_url}", 1, expires_in_sec=JWKS_REFRESH_SECONDS)
	return jwks


def _get_jwks(jwks_url: str) -> dict[str, Any]:
	"""The provider's key set, cached for an hour."""
	if cached := get_cache().get_value(f"jwt_auth_jwks:{jwks_url}", expires=True):
		return cached
	return _refresh_jwks(jwks_url)


def _verify(token: str, jwks: dict[str, Any], audience: str, **checks: Any) -> dict[str, Any] | None:
	try:
		keys = jwt.PyJWKSet.from_dict(jwks).keys
	except (jwt.PyJWTError, AttributeError, TypeError, ValueError) as e:
		raise ProviderError(f"unusable key set: {e!r}") from e
	for key in keys:
		if key.public_key_use not in (None, "sig"):
			continue
		try:
			return jwt.decode(token, key=key.key, audience=audience, algorithms=ALGORITHMS, **checks)
		except jwt.PyJWTError, ValueError, TypeError:
			continue
	return None


def verify_token(token: str, jwks_url: str, audience: str, **checks: Any) -> dict[str, Any] | None:
	"""The claims of a token that one of the provider's keys signed for this audience, or None."""
	claims = _verify(token, _get_jwks(jwks_url), audience, **checks)
	if claims is None and not get_cache().get_value(f"jwt_auth_jwks_fetched:{jwks_url}", expires=True):
		# The provider may have changed its keys since they were cached.
		claims = _verify(token, _refresh_jwks(jwks_url), audience, **checks)
	return claims


# --- Leaving for the provider -----------------------------------------------------------------------------


def _sha256(value: str) -> str:
	return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).rstrip(b"=").decode()


def _binder_cookie() -> str:
	# With the __Host- prefix, no other subdomain can set the cookie. Browsers allow it on HTTPS only.
	return "__Host-jwt_auth_sign_in" if frappe.local.request.scheme == "https" else "jwt_auth_sign_in"


def _with_query(url: str, query: str) -> str:
	return f"{url}{'&' if urlsplit(url).query else '?'}{query}"


def start_sign_in(settings: JWTAuthSettings, redirect_to: str | None) -> str:
	"""Prepare a sign-in for this browser and return the provider's address to send it to."""
	document = discover(settings.issuer or "")
	state = secrets.token_urlsafe(32)
	nonce = secrets.token_urlsafe(32)
	verifier = secrets.token_urlsafe(64)
	redirect_uri = frappe.utils.get_url(CALLBACK_PATH)

	# The state is kept on the server, where any browser could redeem it. This cookie ties it to the one
	# that started, so nobody can be made to finish somebody else's sign-in. One cookie serves all tabs.
	binder = frappe.local.request.cookies.get(_binder_cookie()) or secrets.token_urlsafe(32)
	frappe.local.cookie_manager.set_cookie(
		_binder_cookie(), binder, httponly=True, samesite="Lax", max_age=SIGN_IN_TTL_SECONDS
	)
	get_cache().set_value(
		f"jwt_auth_state:{state}",
		{
			"binder": _sha256(binder),
			"nonce": nonce,
			"redirect_to": sanitize_redirect(redirect_to),
			"redirect_uri": redirect_uri,
			"verifier": verifier,
		},
		expires_in_sec=SIGN_IN_TTL_SECONDS,
	)
	query = urlencode(
		{
			"client_id": settings.client_id,
			"code_challenge": _sha256(verifier),
			"code_challenge_method": "S256",
			"nonce": nonce,
			"redirect_uri": redirect_uri,
			"response_type": "code",
			"scope": SCOPE,
			"state": state,
		}
	)
	return _with_query(document["authorization_endpoint"], query)


# --- Coming back ------------------------------------------------------------------------------------------


def _take_state(state: str) -> dict[str, Any]:
	"""What was kept for this sign-in, once, and only for the browser that started it."""
	cache_key = f"jwt_auth_state:{state}"
	record = get_cache().get_value(cache_key, expires=True)
	binder = frappe.local.request.cookies.get(_binder_cookie())
	if not record or not binder or not hmac.compare_digest(record["binder"], _sha256(binder)):
		raise SignInError("unknown, used or expired state, or another browser's")
	get_cache().delete_value(cache_key)
	return record


def _exchange_code(
	settings: JWTAuthSettings, document: dict[str, Any], code: str, record: dict[str, Any]
) -> dict[str, Any]:
	data = {
		"client_id": settings.client_id or "",
		"code": code,
		"code_verifier": record["verifier"],
		"grant_type": "authorization_code",
		"redirect_uri": record["redirect_uri"],
	}
	basic_auth: tuple[str, str] | None = None
	if client_secret := settings.get_password("client_secret", raise_exception=False):
		# client_secret_basic is what a provider means when it says nothing.
		methods = document.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
		if "client_secret_post" in methods:
			data["client_secret"] = client_secret
		else:
			basic_auth = (settings.client_id or "", client_secret)
	url = document["token_endpoint"]
	try:
		response = requests.post(
			url,
			data=data,
			auth=basic_auth,
			headers={"Accept": "application/json"},
			timeout=REQUEST_TIMEOUT_SECONDS,
		)
	except requests.RequestException as e:
		raise ProviderError(f"could not reach {url}: {e!r}") from e
	tokens = _json_object(response, url)
	if not response.ok or tokens.get("error"):
		raise SignInError(
			f"{url} refused the code: {tokens.get('error')} {tokens.get('error_description') or ''}"
		)
	return tokens


def _verify_id_token(
	settings: JWTAuthSettings, document: dict[str, Any], id_token: str, nonce: str
) -> dict[str, Any]:
	client_id = settings.client_id or ""
	claims = verify_token(
		id_token,
		document["jwks_uri"],
		client_id,
		issuer=document["issuer"],
		leeway=CLOCK_LEEWAY_SECONDS,
		options={"require": ["aud", "exp", "iat", "iss", "sub"]},
	)
	if claims is None:
		raise SignInError("the ID token is not valid for this site")
	if not hmac.compare_digest(str(claims.get("nonce") or "").encode(), nonce.encode()):
		raise SignInError("the ID token belongs to another sign-in")
	if claims.get("azp", client_id) != client_id:
		raise SignInError("the ID token was issued to another application")
	return claims


def _add_userinfo(
	document: dict[str, Any], claims: dict[str, Any], access_token: str | None
) -> dict[str, Any]:
	"""Some providers leave the email out of the ID token and give it only here."""
	endpoint = document.get("userinfo_endpoint")
	if claims.get("email") or not endpoint or not access_token:
		return claims
	userinfo = _fetch(endpoint, headers={"Authorization": f"Bearer {access_token}"})
	if userinfo.get("sub") != claims["sub"]:
		raise SignInError("the userinfo answer is about somebody else")
	return userinfo | claims


def _check_email(settings: JWTAuthSettings, claims: dict[str, Any]) -> None:
	"""An email opens whatever account has it, so the provider has to have proved whose it is."""
	if not claims.get("email"):
		raise SignInError("the provider gave no email")
	# A few providers send the word instead of the boolean.
	verified = {"true": True, "false": False}.get(str(claims.get("email_verified")).lower())
	if verified is False or (verified is None and not settings.allow_missing_email_verified):
		raise SignInError("the provider does not say that the email is verified")


def finish_sign_in(settings: JWTAuthSettings, code: str, state: str) -> SignIn:
	"""Trade the code the provider sent the browser back with for verified claims."""
	record = _take_state(state)
	document = discover(settings.issuer or "")
	tokens = _exchange_code(settings, document, code, record)
	claims = _verify_id_token(settings, document, str(tokens.get("id_token") or ""), record["nonce"])
	claims = _add_userinfo(document, claims, tokens.get("access_token"))
	_check_email(settings, claims)
	return SignIn(claims, record["redirect_to"])


# --- Signing out ------------------------------------------------------------------------------------------


def get_end_session_url(settings: JWTAuthSettings) -> str | None:
	"""Where the provider ends its own session and sends the browser back to this site, if it can."""
	try:
		endpoint = discover(settings.issuer or "").get("end_session_endpoint")
	except ProviderError as e:
		logger.error(str(e))
		return None
	if not endpoint:
		return None
	home = f"{frappe.utils.get_url().rstrip('/')}/"
	query = urlencode({"client_id": settings.client_id, "post_logout_redirect_uri": home})
	return _with_query(endpoint, query)
