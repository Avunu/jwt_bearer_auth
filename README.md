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

JWT Bearer Authentication signs people in to a Frappe site from the JSON Web Token (JWT) that an identity provider in front of the site attaches to each request. Cloudflare Access is the provider it is built and used with; any provider that signs RS256 tokens and publishes its keys at a JWKS URL works the same way.

It is for teams that already sign in through an identity provider and don't want a second Frappe password to manage. The identity provider decides who someone is, and Frappe logs that person in from the signed token without asking for a Frappe password.

Full documentation: [docs.avunu.net/jwt-bearer-auth/docs/](https://docs.avunu.net/jwt-bearer-auth/docs/).

## Features

- **Token login.** On each request from a visitor who is not logged in, the app reads the JWT from the cookie or header you name and logs in the Frappe user whose email the token carries.
- **Verified tokens.** A token must be RS256, signed by a key from the provider's JWKS endpoint and issued for your application's audience. With no audience set, every token is rejected.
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

Open **JWT Auth Settings** from the desk search (System Manager only). You need an identity provider that issues JWTs; for Cloudflare Access, put the site behind an Access application first. The three checkboxes are on by default, and the form cannot be saved without the cookie or header name, the JWKS URL, the audience and the login and logout URLs.

| Setting                          | What it does                                                                                                                                             |
| -------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Enable JWT User Auth**         | Turns token login and the login override on.                                                                                                             |
| **Enable New User Registration** | Creates a user when a valid token names an email with no user yet.                                                                                       |
| **Override Frappe Login**        | Sends guests who open Frappe's `/login` page to the provider's **Login URL**, carrying the page they asked for in **Redirect Param**.                    |
| **JWT Cookie/Header**            | The cookie or header that carries the token; the cookie is checked first. For Cloudflare Access, `CF_Authorization` or `Cf-Access-Jwt-Assertion`.        |
| **JWKS URL**                     | The provider's public keys. For Cloudflare Access, `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`.                                           |
| **JWT Private Secret**           | The audience the token must be issued for (for Cloudflare Access, the application's AUD tag), stored as a password. Without it, every token is rejected. |
| **Login URL**                    | The provider's login page, used by **Override Frappe Login**.                                                                                            |
| **Logout URL**                   | Where the browser goes after logging out, so the provider's session ends too.                                                                            |
| **Redirect Param**               | The query parameter that carries the address to return to, added to the login and logout URLs. Required while **Override Frappe Login** is on.           |

Every field, example values for Cloudflare Access and everything the app adds to a site are in [docs/configuration.md](docs/configuration.md); troubleshooting is in [docs/troubleshooting.md](docs/troubleshooting.md).

## How It Works

- **`auth_hooks`** runs `jwt_bearer_auth.auth.validate_auth` on every request. For a guest with token login on, it reads the token, verifies it with PyJWT against each key from the JWKS URL (RS256 and the audience), and logs in the user its `email` claim names: an existing User, else the Website User linked to a Contact with that email, else a new Website User when registration is on.
- **`after_request`** runs `jwt_bearer_auth.auth.handle_redirects`, which applies the redirect to the provider after logout, the redirect to the profile page after registration, and the login override.
- **Logout.** `on_logout` records the provider's logout URL. The desk's logout is replaced by a small bundle (`app.bundle.ts`) that calls `jwt_bearer_auth.auth.jwt_logout`; the website's **Log out** calls `jwt_bearer_auth.auth.web_logout`.
- **Contact sync** is a `doc_events` hook on Contact's `on_update`.

The full walk-through is in [docs/development.md](docs/development.md#how-it-works).

## Limitations

- Only RS256 tokens are accepted, and only the `email` claim is used to find the user. The issuer is not checked; expiry is checked when the token has an `exp` claim.
- The JWKS is fetched again for every token it checks, with no cache.
- Users created by registration are Website Users. Give them roles and desk access by hand if they need it.
- The app does not check that a request came through the identity provider: any client holding a valid token for the audience can send it. Keep the site reachable only through the provider.
- One identity provider per site.
- Turning **Enable JWT User Auth** off does not stop logouts from being redirected to the **Logout URL**.
- The app's logout hook also redirects the desk's background logout call to the **Logout URL**, so the browser follows it inside that call rather than in the page. See [docs/logout.md](docs/logout.md#log-out-of-the-desk).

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
