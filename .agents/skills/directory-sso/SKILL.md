---
name: directory-sso
description: "Read before writing any SSO backend, middleware or claims hook — put the app behind any identity provider or auth proxy and take group membership from it at sign-in, provider-neutral: the contract (a subject and a list of roles), register_group(..., directory_role=) / map_directory_role, three ways in — TrustedProxyMiddleware + a principal reader (presets: apps.access.providers.headers for oauth2-proxy/Pomerium style headers, apps.access.providers.easyauth), apps.access.directory.sign_in_or_refuse from your own OIDC/SAML library, link_identity for accounts you already have — email linking off by default, what sign-in does (sync_roles sets exactly the roles sent, None changes nothing, never superuser), worked examples (Entra + Easy Auth, oauth2-proxy + Okta, a hand-written OIDC callback, Google), access directory-manifest, the migration off hand-set groups"
license: MIT
metadata:
  source: "docs/skills/directory-sso.md"
  section: "Available Skills"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/directory-sso.md` by `make skills-index` — edit the source, not this file.

# Skill: Directory SSO — groups whose membership comes from the identity provider

How to put an app behind any identity provider (Entra, Okta, Keycloak,
Google) or an auth proxy (Easy Auth, oauth2-proxy, Pomerium) so that **IT
assigns people to groups in the directory and the app picks membership up at
sign-in**. Read before writing any sign-in backend, middleware or claims hook,
and before deciding what a directory should be allowed to grant. The access
model it builds on is `access-control.md`.

## The one rule

**The directory decides who. The app decides what.** A group's permissions are
set in the app (declared in `groups.py`, or on the Access pages); its members
are whoever the directory says, at each sign-in. Nobody manages a
directory-managed group's membership inside the app, and the app never asks
the directory for write access. A group without a role key is an ordinary
local Django group and the sync never touches it.

This skill is long; the full text is in [references/directory-sso.md](references/directory-sso.md) — read it before acting.
