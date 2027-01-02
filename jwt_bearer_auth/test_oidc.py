# Copyright (c) 2026, Avunu LLC and Contributors
# See license.txt

from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import frappe
import requests
from frappe.utils import random_string
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from jwt_bearer_auth import oidc
from jwt_bearer_auth.auth import callback, get_user, handle_redirects, jwt_logout, login, on_logout
from jwt_bearer_auth.test_auth import JWTAuthTestCase, _jwks, _new_key, _settings, _token

ISSUER = "https://id.example.com"
CLIENT_ID = "frappe-site"
DOCUMENT = {
	"issuer": ISSUER,
	"authorization_endpoint": f"{ISSUER}/authorize",
	"token_endpoint": f"{ISSUER}/token",
	"userinfo_endpoint": f"{ISSUER}/userinfo",
	"jwks_uri": f"{ISSUER}/keys",
	"end_session_endpoint": f"{ISSUER}/end-session",
	"token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
}


def _answer(data: Any, status: int = 200) -> MagicMock:
	response = MagicMock(ok=status < 400, status_code=status)
	response.json.return_value = data
	if status >= 400:
		response.raise_for_status.side_effect = requests.HTTPError(str(status))
	return response


class OIDCTestCase(JWTAuthTestCase):
	"""A stand-in provider, and one browser with its cookies."""

	def _get_password(self, fieldname: str, **_kwargs: Any) -> str | None:
		return self.auth.settings.get(fieldname)

	def _forget_provider(self) -> None:
		oidc.get_cache().delete_value(
			[
				f"jwt_auth_discovery:{ISSUER}",
				f"jwt_auth_jwks:{ISSUER}/keys",
				f"jwt_auth_jwks_fetched:{ISSUER}/keys",
			]
		)

	def _get(self, url: str, **_kwargs: Any) -> MagicMock:
		return _answer(
			{
				f"{ISSUER}/.well-known/openid-configuration": self.document,
				f"{ISSUER}/keys": _jwks(self.key),
				f"{ISSUER}/userinfo": self.userinfo,
			}[url]
		)

	def _post(self, url: str, **_kwargs: Any) -> MagicMock:
		claims = {
			"aud": CLIENT_ID,
			"email": self.email,
			"email_verified": True,
			"iss": ISSUER,
			"nonce": self.nonce,
			"sub": "person-1",
		} | self.claims
		token = _token(self.signing_key, **claims)
		return _answer({"access_token": "access", "id_token": token})

	def setUp(self) -> None:
		super().setUp()
		self.document: dict[str, Any] = dict(DOCUMENT)
		self.userinfo: dict[str, Any] = {}
		self.claims: dict[str, Any] = {}
		self.signing_key = self.key
		self.nonce = ""
		self.cookies: dict[str, str] = {}
		self.email = f"oidc{random_string(8).lower()}@example.com"
		self.auth.settings = _settings(
			sign_in_mode="OpenID Connect",
			issuer=ISSUER,
			client_id=CLIENT_ID,
			client_secret=None,
			allow_missing_email_verified=0,
			enable_login=1,
			logout_url=None,
		)
		self.requests_get.side_effect = self._get
		token_endpoint = patch("jwt_bearer_auth.oidc.requests.post", side_effect=self._post)
		self.requests_post = token_endpoint.start()
		self.addCleanup(token_endpoint.stop)
		# Only what the test itself says: a single's values on the test site must not leak in.
		secret = patch.object(type(self.auth.settings), "get_password", self._get_password)
		secret.start()
		self.addCleanup(secret.stop)
		saved_cookie_manager = getattr(frappe.local, "cookie_manager", None)
		self.addCleanup(setattr, frappe.local, "cookie_manager", saved_cookie_manager)
		saved_response = frappe.local.response
		self.addCleanup(setattr, frappe.local, "response", saved_response)
		saved_ip = getattr(frappe.local, "request_ip", None)
		self.addCleanup(setattr, frappe.local, "request_ip", saved_ip)
		# An address of its own, so the rate limits of other tests do not count.
		frappe.local.request_ip = f"test-{random_string(8)}"
		self._forget_provider()
		self.addCleanup(self._forget_provider)
		self.as_guest()
		self.visit("/login")

	def visit(self, path: str, scheme: str = "https") -> Request:
		"""Start a request of this browser."""
		builder = EnvironBuilder(path=path, base_url=f"{scheme}://site.example.com")
		for name, value in self.cookies.items():
			builder.headers.add("Cookie", f"{name}={value}")
		request = Request(builder.get_environ())
		frappe.local.request = request
		frappe.local.response = frappe._dict()
		from frappe.auth import CookieManager

		frappe.local.cookie_manager = CookieManager()
		return request

	def leave(self, redirect_to: str | None = None) -> dict[str, str]:
		"""Open the sign-in and return what the provider is told."""
		self.visit("/login")
		url = oidc.start_sign_in(self.auth.settings, redirect_to)
		for name, cookie in frappe.local.cookie_manager.cookies.items():
			self.cookies[name] = cookie["value"]
		query = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
		self.nonce = query["nonce"]
		return query

	def come_back(self, state: str) -> None:
		self.visit(oidc.CALLBACK_PATH)
		callback(code="the-code", state=state)

	def add_user(self, **values: Any) -> str:
		user = frappe.get_doc(
			{"doctype": "User", "email": self.email, "first_name": "Jo", "user_type": "Website User"} | values
		).insert(ignore_permissions=True)
		return str(user.name)

	def assert_refused(self, status: int = 400) -> None:
		self.login_manager.login_as.assert_not_called()
		self.assertEqual(frappe.local.response["type"], "page")
		self.assertEqual(frappe.local.response["http_status_code"], status)


class TestLeaving(OIDCTestCase):
	def test_login_page_sends_a_guest_to_the_provider(self) -> None:
		request = self.visit("/login?redirect-to=/orders")
		response = MagicMock(status_code=200, headers={})

		handle_redirects(response, request)

		self.assertEqual(response.status_code, 302)
		url = urlsplit(response.headers["Location"])
		self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", f"{ISSUER}/authorize")
		query = parse_qs(url.query)
		self.assertEqual(query["client_id"], [CLIENT_ID])
		self.assertEqual(query["response_type"], ["code"])
		self.assertEqual(query["code_challenge_method"], ["S256"])
		self.assertTrue(query["redirect_uri"][0].endswith(oidc.CALLBACK_PATH))
		cookie = frappe.local.cookie_manager.cookies["__Host-jwt_auth_sign_in"]
		self.assertTrue(cookie["httponly"])
		self.assertTrue(cookie["secure"])

	def test_login_page_stays_when_the_provider_is_down(self) -> None:
		self.requests_get.side_effect = requests.ConnectionError("down")
		request = self.visit("/login")
		response = MagicMock(status_code=200, headers={})

		handle_redirects(response, request)

		self.assertEqual(response.status_code, 200)
		self.assertNotIn("Location", response.headers)

	def test_sign_in_button(self) -> None:
		login("/orders")
		self.assertEqual(frappe.local.response["type"], "redirect")
		self.assertTrue(frappe.local.response["location"].startswith(f"{ISSUER}/authorize?"))

	def test_sign_in_button_when_the_provider_is_down(self) -> None:
		self.requests_get.side_effect = requests.ConnectionError("down")
		login()
		self.assert_refused(503)

	def test_endpoints_are_closed_in_proxy_mode(self) -> None:
		self.auth.settings.sign_in_mode = "Proxy"
		with self.assertRaises(frappe.DoesNotExistError):
			login()
		with self.assertRaises(frappe.DoesNotExistError):
			callback(code="a", state="b")

	def test_authorization_endpoint_with_a_query(self) -> None:
		self.document["authorization_endpoint"] = f"{ISSUER}/authorize?tenant=a"
		self.assertEqual(self.leave()["tenant"], "a")

	def test_plain_http_uses_a_cookie_browsers_accept_there(self) -> None:
		self.visit("/login", scheme="http")
		oidc.start_sign_in(self.auth.settings, None)
		self.assertEqual(list(frappe.local.cookie_manager.cookies), ["jwt_auth_sign_in"])


class TestComingBack(OIDCTestCase):
	def test_signs_in_and_returns_to_the_page(self) -> None:
		user = self.add_user()
		query = self.leave("/orders?page=2")

		self.come_back(query["state"])

		self.login_manager.login_as.assert_called_once_with(user)
		self.assertEqual(frappe.local.response["type"], "redirect")
		self.assertEqual(frappe.local.response["location"], "https://site.example.com/orders?page=2")
		self.assertTrue(frappe.local.flags.commit)
		sent = self.requests_post.call_args.kwargs["data"]
		self.assertEqual(oidc._sha256(sent["code_verifier"]), query["code_challenge"])
		self.assertEqual(sent["redirect_uri"], query["redirect_uri"])
		self.assertNotIn("client_secret", sent)

	def test_never_returns_to_another_site(self) -> None:
		self.add_user()
		for target in ("https://evil.example/x", "//evil.example/x", "javascript:alert(1)"):
			self.come_back(self.leave(target)["state"])
			self.assertEqual(urlsplit(frappe.local.response["location"]).netloc, "site.example.com")

	def test_state_works_once(self) -> None:
		self.add_user()
		state = self.leave()["state"]
		self.come_back(state)
		self.login_manager.login_as.reset_mock()
		self.come_back(state)
		self.assert_refused()

	def test_state_of_another_browser_is_refused(self) -> None:
		self.add_user()
		state = self.leave()["state"]
		for cookies in ({}, {"__Host-jwt_auth_sign_in": "another-browser"}):
			self.cookies = cookies
			self.come_back(state)
			self.assert_refused()
		self.requests_post.assert_not_called()

	def test_two_tabs_can_both_finish(self) -> None:
		self.add_user()
		first = self.leave("/a")["state"]
		nonce = self.nonce
		second = self.leave("/b")["state"]
		self.come_back(second)
		self.nonce = nonce
		self.come_back(first)
		self.assertEqual(self.login_manager.login_as.call_count, 2)

	def test_invalid_tokens_are_refused(self) -> None:
		self.add_user()
		cases: dict[str, dict[str, Any]] = {
			"another audience": {"aud": "another-app"},
			"another issuer": {"iss": "https://evil.example"},
			"another sign-in": {"nonce": "another"},
			"no nonce": {"nonce": None},
			"another party": {"azp": "another-app"},
			"expired": {"exp": 1},
			"no subject": {"sub": None},
			"unverified email": {"email_verified": False},
			"unverified email as text": {"email_verified": "false"},
			"no word about the email": {"email_verified": None},
			"no email": {"email": None},
		}
		for name, claims in cases.items():
			with self.subTest(name):
				state = self.leave()["state"]
				self.claims = claims
				self.userinfo = {"sub": "person-1"}
				self.come_back(state)
				self.assert_refused()

	def test_token_signed_by_somebody_else_is_refused(self) -> None:
		self.add_user()
		self.signing_key = _new_key()
		self.come_back(self.leave()["state"])
		self.assert_refused()

	def test_missing_email_verified_can_be_trusted(self) -> None:
		user = self.add_user()
		self.auth.settings.allow_missing_email_verified = 1
		self.claims = {"email_verified": None}
		self.come_back(self.leave()["state"])
		self.login_manager.login_as.assert_called_once_with(user)

	def test_trusting_a_missing_word_does_not_trust_a_no(self) -> None:
		self.add_user()
		self.auth.settings.allow_missing_email_verified = 1
		self.claims = {"email_verified": False}
		self.come_back(self.leave()["state"])
		self.assert_refused()

	def test_email_from_userinfo(self) -> None:
		user = self.add_user()
		self.claims = {"email": None, "email_verified": None}
		self.userinfo = {"sub": "person-1", "email": self.email, "email_verified": "true"}
		self.come_back(self.leave()["state"])
		self.login_manager.login_as.assert_called_once_with(user)

	def test_userinfo_about_somebody_else_is_refused(self) -> None:
		self.add_user()
		self.claims = {"email": None}
		self.userinfo = {"sub": "person-2", "email": self.email, "email_verified": True}
		self.come_back(self.leave()["state"])
		self.assert_refused()

	def test_client_secret_goes_where_the_provider_wants_it(self) -> None:
		self.add_user()
		self.auth.settings.client_secret = "s3cret"
		self.come_back(self.leave()["state"])
		self.assertEqual(self.requests_post.call_args.kwargs["data"]["client_secret"], "s3cret")
		self.assertIsNone(self.requests_post.call_args.kwargs["auth"])

		self._forget_provider()
		del self.document["token_endpoint_auth_methods_supported"]
		self.come_back(self.leave()["state"])
		self.assertNotIn("client_secret", self.requests_post.call_args.kwargs["data"])
		self.assertEqual(self.requests_post.call_args.kwargs["auth"], (CLIENT_ID, "s3cret"))

	def test_refused_code(self) -> None:
		self.requests_post.side_effect = None
		self.requests_post.return_value = _answer({"error": "invalid_grant"}, 400)
		self.come_back(self.leave()["state"])
		self.assert_refused()

	def test_unreachable_token_endpoint(self) -> None:
		self.requests_post.side_effect = requests.ConnectionError("down")
		self.come_back(self.leave()["state"])
		self.assert_refused(502)

	def test_cancelled_at_the_provider(self) -> None:
		callback(error="access_denied", state="x")
		self.assert_refused()

	def test_unknown_person_without_registration(self) -> None:
		self.come_back(self.leave()["state"])
		self.assert_refused(403)
		self.assertFalse(get_user(self.email))

	def test_new_person_completes_the_profile_and_then_continues(self) -> None:
		self.auth.settings.enable_user_reg = 1
		self.come_back(self.leave("/orders")["state"])

		user = str(get_user(self.email))
		self.login_manager.login_as.assert_called_once_with(user)
		self.assertEqual(frappe.session.data["jwt_auth_redirect"], f"/update-profile/{user}/edit")
		cache_key = f"jwt_original_location_{user}"
		self.assertEqual(oidc.get_cache().get_value(cache_key), "https://site.example.com/orders")
		oidc.get_cache().delete_value(cache_key)

	def test_new_person_whose_name_the_provider_knows(self) -> None:
		self.auth.settings.enable_user_reg = 1
		self.claims = {"given_name": "Ana", "family_name": "Diaz"}
		self.come_back(self.leave("/orders")["state"])

		user = frappe.get_doc("User", str(get_user(self.email)))
		self.assertEqual((user.get("first_name"), user.get("last_name")), ("Ana", "Diaz"))
		self.assertEqual(user.get("user_type"), "Website User")
		self.assertNotIn("jwt_auth_redirect", frappe.session.data)

	def test_contact_keeps_its_name_and_gets_the_user(self) -> None:
		"""The provider's name must not replace the one the site knows."""
		contact = frappe.get_doc({"doctype": "Contact", "first_name": "Maria", "last_name": "Lopez"})
		contact.append("email_ids", {"email_id": self.email, "is_primary": 1})
		contact.insert(ignore_permissions=True)
		self.auth.settings.enable_user_reg = 1
		self.claims = {"given_name": "m.lopez", "name": "m.lopez"}

		self.come_back(self.leave()["state"])

		contact.reload()
		self.assertEqual((contact.get("first_name"), contact.get("last_name")), ("Maria", "Lopez"))
		self.assertEqual(contact.get("user"), get_user(self.email))

	def test_second_address_of_a_contact_reaches_the_same_user(self) -> None:
		user = self.add_user(email=f"main{random_string(8).lower()}@example.com")
		contact = frappe.get_doc({"doctype": "Contact", "first_name": "Jo", "user": user})
		contact.append("email_ids", {"email_id": self.email, "is_primary": 1})
		contact.insert(ignore_permissions=True)

		self.come_back(self.leave()["state"])

		self.login_manager.login_as.assert_called_once_with(user)

	def test_a_token_in_a_request_is_ignored(self) -> None:
		self.add_user()
		frappe.local.request = MagicMock(
			cookies={self.auth.settings.jwt_header: _token(self.key, aud=CLIENT_ID)}, headers={}
		)
		self.assertFalse(self.auth.can_auth())


class TestProvider(OIDCTestCase):
	def test_document_and_keys_are_cached(self) -> None:
		self.add_user()
		self.come_back(self.leave()["state"])
		self.come_back(self.leave()["state"])
		self.assertEqual(self.login_manager.login_as.call_count, 2)
		self.assertEqual(self.requests_get.call_count, 2)

	def test_new_keys_are_picked_up(self) -> None:
		self.add_user()
		self.come_back(self.leave()["state"])
		self.key = self.signing_key = _new_key()

		# Not at once, or anyone could make the site fetch them over and over.
		self.login_manager.login_as.reset_mock()
		self.come_back(self.leave()["state"])
		self.assert_refused()

		oidc.get_cache().delete_value(f"jwt_auth_jwks_fetched:{ISSUER}/keys")
		self.come_back(self.leave()["state"])
		self.login_manager.login_as.assert_called_once()

	def test_unusable_documents(self) -> None:
		for broken in ({"issuer": "https://evil.example"}, {"token_endpoint": None}):
			self.document = DOCUMENT | broken
			with self.assertRaises(oidc.ProviderError):
				oidc.discover(ISSUER)

	def test_answers_that_are_not_json_objects(self) -> None:
		self.requests_get.side_effect = None
		not_json = _answer(None)
		not_json.json.side_effect = ValueError("no")
		for answer in (not_json, _answer([]), _answer({}, 500)):
			self.requests_get.return_value = answer
			with self.assertRaises(oidc.ProviderError):
				oidc.discover(ISSUER)

	def test_encryption_keys_are_not_for_signatures(self) -> None:
		jwks = _jwks(self.key)
		jwks["keys"][0]["use"] = "enc"
		self.assertIsNone(oidc._verify(_token(self.key, aud=CLIENT_ID), jwks, CLIENT_ID))


class TestSigningOut(OIDCTestCase):
	def test_ends_the_providers_session_and_returns_home(self) -> None:
		url = jwt_logout()["redirect_url"]
		self.assertTrue(url.startswith(f"{ISSUER}/end-session?"))
		home = parse_qs(urlsplit(url).query)["post_logout_redirect_uri"][0]
		self.assertEqual(urlsplit(home).path, "/")

	def test_configured_address_is_used_as_it_is(self) -> None:
		self.auth.settings.logout_url = "https://id.example.com/bye?client=1"
		self.assertEqual(jwt_logout()["redirect_url"], "https://id.example.com/bye?client=1")

	def test_only_a_page_is_redirected(self) -> None:
		for mode, status in (("navigate", 302), ("cors", 200)):
			request = MagicMock(path="/api/method/logout", headers={"Sec-Fetch-Mode": mode})
			on_logout()
			response = MagicMock(status_code=200, headers={})
			handle_redirects(response, request)
			self.assertEqual(response.status_code, status)
			self.assertNotIn("jwt_logout_redirect", frappe.flags)

	def test_provider_without_an_address(self) -> None:
		del self.document["end_session_endpoint"]
		on_logout()
		self.assertNotIn("jwt_logout_redirect", frappe.flags)
		self.assertEqual(jwt_logout()["redirect_url"], "/login")

	def test_provider_that_is_down(self) -> None:
		self.requests_get.side_effect = requests.ConnectionError("down")
		on_logout()
		self.assertNotIn("jwt_logout_redirect", frappe.flags)


class TestSettings(OIDCTestCase):
	def _validate(self, **values: Any) -> None:
		settings = self.auth.settings
		settings.update(values)
		settings.validate()

	def test_openid_connect_needs_only_its_own_fields(self) -> None:
		self._validate(jwt_header=None, jwks_url=None, jwt_private_secret=None, login_url=None)
		for fieldname in ("issuer", "client_id"):
			with self.assertRaises(frappe.MandatoryError):
				self._validate(**{"issuer": ISSUER, "client_id": CLIENT_ID} | {fieldname: None})

	def test_proxy_needs_its_own_fields(self) -> None:
		self.auth.settings.logout_url = "https://idp.example.com/logout"
		self._validate(sign_in_mode="Proxy", issuer=None, client_id=None)
		with self.assertRaises(frappe.MandatoryError):
			self._validate(jwks_url=None)

	def test_turned_off_needs_nothing(self) -> None:
		self._validate(enabled=0, issuer=None, client_id=None)

	def test_issuer_is_checked_when_saving(self) -> None:
		with self.assertRaises(frappe.ValidationError):
			self._validate(issuer="http://id.example.com")
		self.requests_get.side_effect = requests.ConnectionError("down")
		with self.assertRaises(frappe.ValidationError):
			self._validate(issuer=ISSUER)
