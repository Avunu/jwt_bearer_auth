<!-- Copyright (c) 2026, Avunu LLC and contributors
For license information, please see license.txt-->

<!-- frappe-nix:begin header -->

<div align="center">

<img src="jwt_bearer_auth/public/images/jwt_bearer_auth-logo.svg" width="80" alt="">

# JWT Bearer Authentication

JWT single sign-on for Frappe via Cloudflare Access or another JWKS provider

[![CI](https://github.com/Avunu/jwt_bearer_auth/actions/workflows/ci.yml/badge.svg?branch=version-16-hotfix)](https://github.com/Avunu/jwt_bearer_auth/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/Avunu/jwt_bearer_auth)](https://github.com/Avunu/jwt_bearer_auth/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](license.txt)
[![Frappe v16](https://img.shields.io/badge/Frappe-v16-blue)](https://github.com/frappe/frappe/tree/version-16)
[![Documentation](https://img.shields.io/badge/docs-docs.avunu.net-blue)](https://docs.avunu.net/jwt-bearer-auth/)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/settings-dark.webp">
  <img src="docs/screenshots/settings-light.webp" alt="JWT Auth Settings filled in for Cloudflare Access: token cookie, JWKS URL, audience, and login and logout URLs">
</picture>

</div>

<!-- frappe-nix:end header -->

## Overview

JWT Bearer Authentication signs people in to a Frappe site through an identity provider, in one of two ways. With **OpenID Connect**, the site sends people to the provider and takes them back, with any provider that publishes its configuration. With a **proxy** such as Cloudflare Access in front of the site, it reads the JSON Web Token (JWT) the proxy attaches to each request.

It is for teams that already sign in through an identity provider and don't want a second Frappe password to manage. The identity provider decides who someone is, and Frappe logs that person in from the signed token without asking for a Frappe password.

Full documentation: [docs.avunu.net/jwt-bearer-auth/docs/](https://docs.avunu.net/jwt-bearer-auth/docs/).

## Features

- **OpenID Connect.** `/login` goes to the provider and back to the page the person asked for. It uses the authorization code flow with PKCE, and needs only the issuer and a client ID. See [docs/openid-connect.md](docs/openid-connect.md).
- **Token login.** Behind a proxy, on each request from a visitor who is not logged in, the app reads the JWT from the cookie or header you name and logs in the Frappe user whose email the token carries.
- **Verified tokens.** A token must be signed by a key the provider publishes and issued for your application. With OpenID Connect, the provider must also have verified the email.
- **User registration.** When it is on, a valid token for an email with no user creates a Website User, filled in from a Contact with that email where one exists. Without a Contact, or with a Contact that has no first name, the new user is sent to the profile page to complete their details.
- **Contact login.** A token whose email matches a Contact that is already linked to a Website User logs in that user. A user with desk access is logged in by their own email only.
- **Logout through the provider.** Logging out of the desk or the website ends the Frappe session and then sends the browser to the provider's logout URL, so the provider's session ends too and the next request doesn't log the user straight back in.
- **Contact sync.** Name, phone, mobile and gender changes on a Contact that is linked to a user are copied to that user. A Contact named `[Change Me]` by registration is renamed once it has a real name.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/registered-users-dark.webp">
  <img src="docs/screenshots/registered-users-light.webp" alt="The user list with two website users created from a token: one filled in from a Contact, one still to complete their profile">
</picture>

<!-- frappe-nix:begin compatibility -->

## Compatibility

| Frappe | Branch       |
| ------ | ------------ |
| v16    | `version-16` |

<!-- frappe-nix:end compatibility -->

<!-- frappe-nix:begin installation -->

## Installation

```bash
bench get-app https://github.com/Avunu/jwt_bearer_auth --branch version-16
bench --site <site> install-app jwt_bearer_auth
```

<!-- frappe-nix:end installation -->

## Configuration

Open **JWT Auth Settings** from the desk search (System Manager only) and choose the **Sign-in Mode**. For OpenID Connect, register the site at the provider and fill in the **Issuer** and **Client ID**: see [docs/openid-connect.md](docs/openid-connect.md). For Cloudflare Access, put the site behind an Access application first and fill in the fields of the Proxy mode below.

| Setting                          | What it does                                                                                                                                             |
| -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Enable JWT User Auth**         | Turns token login and the login override on.                                                                                                             |
| **Enable New User Registration** | Creates a user when a valid token names an email with no user yet.                                                                                       |
| **Override Frappe Login**        | Sends guests who open Frappe's `/login` page to the provider's **Login URL**, carrying the page they asked for in **Redirect Param**.                    |
| **JWT Cookie/Header**            | The cookie or header that carries the token; the cookie is checked first. For Cloudflare Access, `CF_Authorization` or `Cf-Access-Jwt-Assertion`.        |
| **JWKS URL**                     | The provider's public keys. For Cloudflare Access, `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`.                                           |
| **JWT Private Secret**           | The audience the token must be issued for (for Cloudflare Access, the application's AUD tag), stored as a password. Without it, every token is rejected. |
| **Login URL**                    | The provider's login page, used by **Override Frappe Login**.                                                                                            |
| **Logout URL**                   | Where the browser goes after logging out, so the provider's session ends too. Optional with OpenID Connect.                                              |
| **Redirect Param**               | The query parameter that carries the address to return to, added to the login and logout URLs. Required while **Override Frappe Login** is on.           |

Every field, example values for Cloudflare Access and everything the app adds to a site are in [docs/configuration.md](docs/configuration.md); troubleshooting is in [docs/troubleshooting.md](docs/troubleshooting.md).

## How It Works

- **`auth_hooks`** runs `jwt_bearer_auth.auth.validate_auth` on every request. For a guest in the Proxy mode, it reads the token, verifies it with PyJWT against the keys from the JWKS URL, and logs in the user its `email` claim names: an existing User, else the Website User linked to a Contact with that email, else a new Website User when registration is on. OpenID Connect ends in the same step, from `jwt_bearer_auth.auth.callback`.
- **`after_request`** runs `jwt_bearer_auth.auth.handle_redirects`, which applies the redirect to the provider after logout, the redirect to the profile page after registration, and the login override.
- **Logout.** `on_logout` records the provider's logout URL. The desk's logout is replaced by a small bundle (`app.bundle.ts`) that calls `jwt_bearer_auth.auth.jwt_logout`; the website's **Log out** calls `jwt_bearer_auth.auth.web_logout`.
- **Contact sync** is a `doc_events` hook on Contact's `on_update`.

The full walk-through is in [docs/development.md](docs/development.md#how-it-works).

## Limitations

- Only the `email` claim is used to find the user. In the Proxy mode the issuer is not checked, and expiry is checked when the token has an `exp` claim.
- Users created by registration are Website Users. Give them roles and desk access by hand if they need it.
- In the Proxy mode, the app does not check that a request came through the proxy: any client holding a valid token for the audience can send it. Keep the site reachable only through it.
- One identity provider per site.

The full list is in [docs/troubleshooting.md](docs/troubleshooting.md#limitations).

<!-- frappe-nix:begin support -->

## Support

- Documentation: [docs.avunu.net/jwt-bearer-auth/](https://docs.avunu.net/jwt-bearer-auth/)
- Bug reports and questions: [GitHub issues](https://github.com/Avunu/jwt_bearer_auth/issues)
- E-mail: <mail@avu.nu>

<!-- frappe-nix:end support -->

<!-- frappe-nix:begin development -->

## Development

```bash
nix develop        # or: direnv allow
prek install       # the git hooks CI runs
frappe-test        # the tests, the way CI runs them
```

The managed files, checks and release flow are described in the [app standards documentation](https://docs.avunu.net/frappe-nix/docs/app-standards/).

<!-- frappe-nix:end development -->

<!-- frappe-nix:begin license -->

## License

MIT, Copyright (c) 2024–present Avunu LLC → [license.txt](license.txt)

<!-- frappe-nix:end license -->
