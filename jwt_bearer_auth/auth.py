# Copyright (c) 2026, Avunu LLC and contributors
# For license information, please see license.txt

from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils.oauth import redirect_post_login
from frappe.utils.redis_wrapper import setup_cache
from werkzeug import Request, Response

if TYPE_CHECKING:
	from frappe.contacts.doctype.contact.contact import Contact

from jwt_bearer_auth import oidc
from jwt_bearer_auth.jwt_auth.doctype.jwt_auth_settings.jwt_auth_settings import (
	JWTAuthSettings,
)

STANDARD_USERS = ("Administrator", "Guest")
# Generous, because everybody at one office or event can share an address.
SIGN_INS_PER_ADDRESS = 300
SIGN_IN_WINDOW_SECONDS = 5 * 60

logger = frappe.logger("jwt_auth")


def get_user(email: str) -> str | None:
	"""The ID of the user with this address: the address itself on Frappe 16, any ID on 17.

	Administrator and Guest are left out: they have an address too, and a token must not reach them.
	"""
	return frappe.db.get_value("User", {"email": email, "name": ("not in", STANDARD_USERS)})


def is_website_user(user: str) -> bool:
	"""Whether a Contact's address may log this user in.

	Many roles can edit a Contact's addresses, so a Contact is no proof of who may use the desk. A user
	with desk access is logged in by their own address only.
	"""
	return frappe.db.get_value("User", user, "user_type") == "Website User"


class JWTAuth:
	path: str | None
	http_status_code: int | None
	settings: JWTAuthSettings
	claims: dict[str, Any]
	user_email: str | None
	token: str | None
	redirect_to: str | None
	return_to: str | None

	def __init__(self, path: str | None = None, http_status_code: int | None = None) -> None:
		self.path = path
		self.http_status_code = http_status_code
		self.settings = frappe.get_cached_doc("JWT Auth Settings")  # type: ignore
		self.claims = {}
		self.user_email = None
		self.token = None
		self.redirect_to = None
		# The page to come back to after completing the profile; the requested one unless set.
		self.return_to = None

	def log_in(self, claims: dict[str, Any], return_to: str | None) -> str | None:
		"""Log in whoever these verified claims name, and return their user ID."""
		self.claims = claims
		self.return_to = return_to or "/"
		return self.auth()

	def auth(self) -> str | None:
		"""Log in the user the claims name, registering one if that is on, and return their ID."""
		self.user_email = self.claims.get("email") or None
		if not self.user_email:
			return None

		user = get_user(self.user_email)
		if not user:
			if contact_user := self.get_contact_user(self.user_email):
				if not is_website_user(contact_user):
					logger.warning(
						f"not logging in {contact_user} through a Contact: only a website user can be"
					)
					return None
				user = contact_user
			elif frappe.db.exists("User", {"email": self.user_email}):
				logger.warning("not logging in Administrator or Guest")
				return None
			elif self.settings.enable_user_reg:
				user = self.register_user_once(self.user_email)
			else:
				return None

		frappe.local.login_manager.login_as(user)
		if self.redirect_to:
			self.ask_for_profile(user)
		return user

	def get_contact_user(self, email: str) -> str | None:
		"""The user linked to the first Contact with this address."""
		Contact = frappe.qb.DocType("Contact")
		ContactEmail = frappe.qb.DocType("Contact Email")
		contacts: list[dict[str, Any]] = (
			frappe.qb.from_(Contact)
			.select("user")
			.join(ContactEmail)
			.on(Contact.name == ContactEmail.parent)
			.where(ContactEmail.email_id == email)
		).run(as_dict=True)
		return str(contacts[0]["user"]) if contacts and contacts[0].get("user") else None

	def ask_for_profile(self, user: str) -> None:
		"""Send a new user to complete their profile, and remember where they were going."""
		if not getattr(frappe, "session", None) or getattr(frappe.session, "data", None) is None:
			return
		frappe.session.data["jwt_auth_redirect"] = self.redirect_to
		oidc.get_cache().set_value(
			f"jwt_original_location_{user}", self.return_to or frappe.local.request.path
		)

	def validate_auth(self) -> None:
		if self.can_auth():
			self.auth()

	def can_auth(self) -> bool:
		if self.redirect_to:
			return False
		if (
			hasattr(frappe.local, "session")
			and frappe.local.session
			and frappe.local.session.user
			and frappe.local.session.user != "Guest"
		):
			return False
		# With OpenID Connect, a token is accepted in the callback only, never from a request.
		if not self.settings.enabled or self.settings.uses_oidc:
			return False
		if frappe.flags.get("jwt_logout_redirect", False):
			return False
		self.token = self.get_token(frappe.local.request)
		if not self.token:
			return False
		return self.is_valid_token(self.token)

	def update(self, path: str | None, http_status_code: int | None) -> None:
		self.path = path
		self.http_status_code = http_status_code

	def get_login_url(self, redirect_to: str | None = None) -> str:
		login_url: str = self.settings.login_url or ""
		if self.settings.redirect_param:
			redirect: str = redirect_to if redirect_to else self.path or ""
			# Frappe's redirect-to already starts with "/"; strip it so the target isn't "//...".
			path: str = "%2F" + quote(string=redirect.lstrip("/"), safe="")
			if "?" in login_url:
				login_url += f"&{self.settings.redirect_param}={path}"
			else:
				login_url += f"?{self.settings.redirect_param}={path}"
		return login_url

	def get_logout_url(self) -> str | None:
		"""Where the provider ends its session, or None when it has no such address."""
		if self.settings.uses_oidc:
			return self.settings.logout_url or oidc.get_end_session_url(self.settings)
		logout_url: str | None = self.settings.logout_url
		if logout_url and self.settings.redirect_param:
			# Back to the home page: a guest who returned to the logout request itself would be refused.
			home: str = quote(f"{frappe.utils.get_url().rstrip('/')}/", safe="")
			separator: str = "&" if "?" in logout_url else "?"
			logout_url += f"{separator}{self.settings.redirect_param}={home}"
		return logout_url

	def get_token(self, request: Request) -> str | None:
		name = self.settings.jwt_header
		if not name:
			return None
		return request.cookies.get(name) or request.headers.get(name) or None

	def is_valid_token(self, token: str) -> bool:
		# The secret is the audience the token must be issued for. Without one, any token the identity
		# provider signed for any application would pass, so a missing secret rejects every token.
		audience: str | None = self.settings.get_password("jwt_private_secret", raise_exception=False)
		if not audience:
			logger.warning("JWT Auth Settings has no JWT Private Secret; rejecting the token")
			return False
		try:
			claims = oidc.verify_token(token, self.settings.jwks_url or "", audience)
		except oidc.ProviderError as e:
			logger.warning(str(e))
			return False
		if claims is None:
			return False
		self.claims = claims
		return True

	def register_user_once(self, user_email: str) -> str:
		"""Register the user, or find the one another request of the same page registered meanwhile.

		A browser sends several requests at once, and each of them carries a new person's token.
		"""
		try:
			return self.register_user(user_email)
		except frappe.DuplicateEntryError, frappe.UniqueValidationError, frappe.QueryDeadlockError:
			# A new transaction, because this one cannot see what the other request has committed.
			frappe.db.rollback()
			frappe.clear_messages()
			return self.register_user(user_email)

	def register_user(self, user_email: str) -> str:
		"""Create the user for this address, unless there is one, and return its ID."""
		# Check if user already exists to prevent duplicate entry errors
		if existing_user := get_user(user_email):
			return existing_user

		given_name = str(self.claims.get("given_name") or "")
		family_name = str(self.claims.get("family_name") or "")
		contact: str | None = frappe.db.get_value(
			"Contact Email",
			{"email_id": user_email},
			"parent",
		)

		if contact:
			contact_doc = cast("Contact", frappe.get_doc("Contact", contact))
			first_name = contact_doc.first_name or given_name  # Store before user creation
			user = frappe.get_doc(
				{
					"doctype": "User",
					"company_name": contact_doc.company_name,
					"email": user_email,
					"first_name": first_name or "[Change Me]",
					"full_name": contact_doc.full_name,
					"gender": contact_doc.gender,
					"last_name": contact_doc.last_name or family_name,
					"middle_name": contact_doc.middle_name,
					"mobile_no": contact_doc.mobile_no,
					"phone": contact_doc.phone,
					"send_welcome_email": 0,
					"user_type": "Website User",
					"username": user_email,
				}
			)
			user.insert(ignore_permissions=True)

			# Reload contact to get latest version after user.insert() triggers hooks
			contact_doc.reload()
			contact_doc.user = str(user.name)
			contact_doc.save(ignore_permissions=True)

			if not first_name:
				self.redirect_to = f"/update-profile/{user.name}/edit"
		else:
			user = frappe.get_doc(
				{
					"doctype": "User",
					"email": user_email,
					"first_name": given_name or "[Change Me]",
					"last_name": family_name,
					"send_welcome_email": 0,
					"user_type": "Website User",
				}
			)
			user.insert(ignore_permissions=True)

			if not given_name:
				self.redirect_to = f"/update-profile/{user.name}/edit"

		# Registration runs inside the auth hook, usually on a GET, which Frappe rolls back at the end of
		# the request. Ask for the commit instead of committing mid-request.
		frappe.local.flags.commit = True
		return str(user.name)


class SessionJWTAuth:
	def __init__(self, path: str | None = None, http_status_code: int | None = None) -> None:
		if not hasattr(frappe.local, "jwt_auth"):
			frappe.local.jwt_auth = JWTAuth(path, http_status_code)
		elif path or http_status_code:
			frappe.local.jwt_auth.update(path, http_status_code)

	def __getattr__(self, name: str) -> Any:
		return getattr(frappe.local.jwt_auth, name)


def get_sign_in_url(auth: SessionJWTAuth, redirect_to: str | None) -> str | None:
	"""The provider's address, or None to leave Frappe's login page up while it cannot be reached."""
	if not auth.settings.uses_oidc:
		return auth.get_login_url(redirect_to)
	try:
		return oidc.start_sign_in(auth.settings, redirect_to)
	except oidc.ProviderError as e:
		logger.error(str(e))
		return None


def handle_redirects(response: Response | None, request: Request) -> None:
	if not response or not hasattr(frappe, "session") or not frappe.session:
		return

	if frappe.session.get("user") == "Guest" and frappe.flags.get("jwt_logout_redirect"):
		logout_url = cast(str, frappe.flags.pop("jwt_logout_redirect"))
		# A script cannot follow a redirect to another site: its logout would end in a network error.
		in_background = request.headers.get("Sec-Fetch-Mode", "navigate") != "navigate"
		if not (in_background and SessionJWTAuth().settings.uses_oidc):
			response.status_code = 302
			response.headers["Location"] = logout_url
		return

	if not hasattr(frappe.session, "data") or frappe.session.data is None:
		return

	redirect_to: str | None = frappe.session.data.pop("jwt_auth_redirect", False)

	# Werkzeug request paths start with "/". Only guests are sent away: a logged-in user on /login
	# is already handled by Frappe's own login page.
	if getattr(request, "path", None) == "/login" and frappe.session.get("user") == "Guest":
		auth = SessionJWTAuth()
		if auth.settings.enabled and auth.settings.enable_login:
			redirect_param = "redirect-to"
			params = getattr(request, "args", {})
			redirect_to = get_sign_in_url(auth, params.get(redirect_param, None))

	if not redirect_to and request.path == "/me":
		cache = None
		if frappe.cache is not None:
			cache = frappe.cache()
		if not cache:
			cache = setup_cache()
		cache_key: str = f"jwt_original_location_{frappe.session.user}"
		redirect_to = cache.get_value(cache_key)
		cache.delete_value(cache_key)
	if redirect_to:
		response.status_code = 302
		response.headers["Location"] = redirect_to

	return


def refuse_sign_in(message: str, status: int, action: str = "/login", label: str | None = None) -> None:
	frappe.respond_as_web_page(
		_("Could not sign you in"),
		message,
		success=False,
		http_status_code=status,
		primary_action=action,
		primary_label=label or _("Try again"),
	)


def get_oidc_auth() -> SessionJWTAuth:
	auth = SessionJWTAuth()
	if not auth.settings.enabled or not auth.settings.uses_oidc:
		raise frappe.DoesNotExistError
	return auth


# Open to guests, who are signing in: it only redirects to the configured provider. Rate limited.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: guest-whitelisted-method
@rate_limit(limit=SIGN_INS_PER_ADDRESS, seconds=SIGN_IN_WINDOW_SECONDS)
def login(redirect_to: str | None = None) -> None:
	"""Go to the OpenID Connect provider, for a sign-in button where /login is Frappe's own."""
	url = get_sign_in_url(get_oidc_auth(), redirect_to)
	if not url:
		refuse_sign_in(_("The sign-in service cannot be reached. Please try again shortly."), 503)
		return
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = url


# Open to guests, who are signing in: nothing is trusted until oidc.finish_sign_in has checked the state,
# this browser's cookie and the signed ID token. Rate limited.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: guest-whitelisted-method
@rate_limit(limit=SIGN_INS_PER_ADDRESS, seconds=SIGN_IN_WINDOW_SECONDS)
def callback(code: str | None = None, state: str | None = None, error: str | None = None) -> None:
	"""Where the OpenID Connect provider sends the browser back to."""
	auth = get_oidc_auth()
	if error or not code or not state:
		logger.error(f"the provider sent no code: {error!r}")
		refuse_sign_in(_("The sign-in was cancelled or could not be completed."), 400)
		return
	try:
		sign_in = oidc.finish_sign_in(auth.settings, code, state)
	except oidc.ProviderError as e:
		logger.error(str(e))
		refuse_sign_in(_("The sign-in service cannot be reached. Please try again shortly."), 502)
		return
	except oidc.SignInError as e:
		logger.error(str(e))
		refuse_sign_in(_("The sign-in has expired or could not be completed."), 400)
		return

	if not frappe.local.jwt_auth.log_in(sign_in.claims, sign_in.redirect_to):
		refuse_sign_in(
			_("There is no account for {0} on this site.").format(
				frappe.utils.escape_html(str(sign_in.claims["email"]))
			),
			403,
			action=auth.get_logout_url() or "/",
			label=_("Sign out"),
		)
		return
	# Frappe rolls a GET back at the end of the request.
	frappe.local.flags.commit = True
	redirect_post_login(
		desk_user=frappe.local.response.get("message") == "Logged In",
		redirect_to=sign_in.redirect_to,
	)


@frappe.whitelist()
def jwt_logout() -> dict[str, str]:
	auth: SessionJWTAuth = SessionJWTAuth()
	frappe.local.login_manager.logout()
	# The desk calls this in the background and follows the address itself. A redirect of the call would
	# be followed in the background too, where another site's answer is out of reach.
	frappe.flags.pop("jwt_logout_redirect", None)
	return {"redirect_url": (auth.settings.enabled and auth.get_logout_url()) or "/login"}


@frappe.whitelist()
def on_logout() -> None:
	auth: SessionJWTAuth = SessionJWTAuth()
	if auth.settings.enabled and (url := auth.get_logout_url()):
		frappe.flags["jwt_logout_redirect"] = url


@frappe.whitelist()
def web_logout() -> None:
	auth: SessionJWTAuth = SessionJWTAuth()
	frappe.local.login_manager.logout()
	location: str = (auth.settings.enabled and auth.get_logout_url()) or "/login"
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = location


def validate_auth() -> None:
	SessionJWTAuth().validate_auth()
