# Copyright (c) 2024, Avunu LLC and contributors
# For license information, please see license.txt

from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.model.document import Document

OPENID_CONNECT = "OpenID Connect"
PROXY_FIELDS = ("jwt_header", "jwks_url", "jwt_private_secret", "login_url", "logout_url")
OPENID_CONNECT_FIELDS = ("issuer", "client_id")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class JWTAuthSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		allow_missing_email_verified: DF.Check
		client_id: DF.Data | None
		client_secret: DF.Password | None
		enable_login: DF.Check
		enable_user_reg: DF.Check
		enabled: DF.Check
		issuer: DF.Data | None
		jwks_url: DF.Data | None
		jwt_header: DF.Data | None
		jwt_private_secret: DF.Password | None
		login_url: DF.Data | None
		logout_url: DF.Data | None
		redirect_param: DF.Data | None
		sign_in_mode: DF.Literal["Proxy", "OpenID Connect"]
	# end: auto-generated types

	@property
	def uses_oidc(self) -> bool:
		return self.get("sign_in_mode") == OPENID_CONNECT

	def validate(self) -> None:
		if not self.enabled:
			return
		for fieldname in OPENID_CONNECT_FIELDS if self.uses_oidc else PROXY_FIELDS:
			if not self.get(fieldname):
				frappe.throw(
					_("{0} is required").format(_(self.meta.get_label(fieldname))), frappe.MandatoryError
				)
		if self.uses_oidc:
			self.validate_issuer()

	def validate_issuer(self) -> None:
		"""Ask the provider for its discovery document now, not when the first person signs in."""
		from jwt_bearer_auth.oidc import ProviderError, discover

		self.issuer = (self.issuer or "").strip()
		url = urlsplit(self.issuer)
		if url.scheme != "https" and not (url.scheme == "http" and url.hostname in LOCAL_HOSTS):
			frappe.throw(_("The issuer must be an https address"))
		try:
			discover(self.issuer, fresh=True)
		except ProviderError as e:
			frappe.throw(_("The issuer cannot be used: {0}").format(frappe.utils.escape_html(str(e))))
