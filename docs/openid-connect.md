---
title: Sign in with OpenID Connect
description: Connect a Frappe site to any OpenID Connect provider, such as Keycloak, Auth0, Zitadel or Avunu's own auth portal, without a proxy in front of the site.
nav_title: OpenID Connect
order: 4
updated: 2026-12-31
---

In the **OpenID Connect** mode the site itself sends people to your identity provider and takes them back, so nothing has to stand in front of it. Public pages stay public, and only people who sign in meet the provider. It uses the authorization code flow with PKCE.

To sign people in from a token that a proxy such as Cloudflare Access attaches to every request, use the **Proxy** mode: see [Sign in with a token](sign-in.md).

## Set it up

1. Register the site at the provider as a web application, with this redirect address:

   ```text
   https://erp.example.com/api/method/jwt_bearer_auth.auth.callback
   ```

   If the provider also asks where people may return to after signing out, give it `https://erp.example.com/`.

2. Open **JWT Auth Settings** and set **Sign-in Mode** to **OpenID Connect**.
3. Fill in the **Issuer**, the **Client ID** and, if the provider gave you one, the **Client Secret**.
4. Save. The app reads the provider's `/.well-known/openid-configuration` at once, and does not save an issuer it cannot use.
5. Keep that session open, and sign in from a private window.

The site's address must be right in Frappe (`host_name` in `site_config.json`, when the site has several), because the redirect address is built from it.

## What a person sees

1. A guest who opens `/login`, or a page that sends them there, goes to the provider. This needs **Override Frappe Login**, which is on by default.
2. They sign in at the provider.
3. They come back to the page they asked for, logged in to Frappe.

With **Override Frappe Login** off, `/login` stays Frappe's own page. A button of yours can start the sign-in by opening `/api/method/jwt_bearer_auth.auth.login?redirect_to=/orders`.

If the provider cannot be reached, `/login` shows Frappe's login page.

## What the app checks

- The person comes back in the same browser that started, within 10 minutes, and once.
- The ID token is signed by one of the provider's keys with a public-key algorithm (RSA, ECDSA or EdDSA), and was issued by the **Issuer**, for the **Client ID** and for this very sign-in. It has not expired, with a minute's allowance for clocks.
- The provider says that the email is verified. An email opens whatever account has it, a System Manager's included. If your provider proves every email but never sends `email_verified`, tick **Trust Emails Without email_verified**. Do not tick it for a provider where people can enter any email themselves. An email the provider calls unverified is always refused.

When the ID token has no email, the app asks the provider's userinfo address for it.

The verified email then picks the user, as in [Which user is logged in](sign-in.md#which-user-is-logged-in). A new user gets the provider's given and family name when it sends them and the Contact has none; otherwise they are asked to complete their profile.

## Sign out

Logging out ends the Frappe session and goes to the address the provider publishes for ending its own, which sends the browser back to the site's home page. Fill in **Logout URL** only to use another address; it is used exactly as you enter it. A provider that publishes no such address keeps its session, and the person stays on the site.

## Move a site from Cloudflare Access

1. Register the site at the new provider.
2. Change **JWT Auth Settings** as above. The Access fields keep their values, so setting **Sign-in Mode** back to **Proxy** undoes the change.
3. Clear **Logout URL** if it holds Access's address.
4. Try a sign-in, then remove the Access application. While it covers `/login`, people sign in twice.

Whatever the Access policy did beyond identifying people, such as letting in only certain addresses, ends with it.
