---
title: Log out
description: How logging out of the desk or the website ends both the Frappe session and the identity provider's session.
nav_title: Log out
order: 6
updated: 2026-12-31
---

Ending only the Frappe session is not enough behind an identity provider. The browser still holds the provider's token, so the next request would log the person straight back in. The app therefore ends the Frappe session and then sends the browser to the provider's **Logout URL**, which ends the provider's session too.

## Log out of the desk

1. Open the user menu in the desk sidebar.
2. Click **Logout**.

The app replaces the desk's logout with its own, which does not ask "Are you sure you want to log out?" first. It calls `jwt_bearer_auth.auth.jwt_logout` in the background, which ends the Frappe session and answers with the address to open next: the **Logout URL**, or `/login` with **Enable JWT User Auth** off. The desk then opens that address, or Frappe's login page when the answer holds none.

## Log out of the website

On the website, the account menu holds **My Account** and **Log out**. The app sets this menu for every website page.

1. Open the account menu at the top of the page.
2. Click **Log out**.

**Log out** opens `/api/method/jwt_bearer_auth.auth.web_logout`, which ends the Frappe session and redirects the browser to the **Logout URL**.

## Any other logout

The app also hooks into Frappe's own logout. Whenever a Frappe session ends during a browser request, for example through Frappe's `/api/method/logout`, the app records the **Logout URL**, and once the request is done it turns the response into a redirect to that address. Logging a user out from the desk on someone else's behalf, or a session that simply expires, involves no request from that user's browser, so nothing is redirected.

## The address the provider returns to

With a proxy, when **Redirect Param** is set, the app adds it to the **Logout URL** with the address of the site's home page, for example:

```text
https://erp.example.com/cdn-cgi/access/logout?redirect_url=https%3A%2F%2Ferp.example.com%2F
```

With OpenID Connect, the provider is given the same address as `post_logout_redirect_uri`. See [Sign in with OpenID Connect](openid-connect.md#sign-out).

## With token login turned off

With **Enable JWT User Auth** off, logging out ends the Frappe session only, and the browser stays on the site.
