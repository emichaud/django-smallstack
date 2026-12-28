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

## The contract: a subject and a list of roles

Whatever the protocol, a sign-in hands the app two things: *who this is* (a
**stable subject**, never an email) and *a list of role strings*. SmallStack
turns them into group membership; nothing else about the provider matters.

```
(provider, subject, roles)  →  sign_in_or_refuse()  →  the account, its directory groups set to exactly those roles
                                                      or None: refuse (403)
```

| Provider | Subject | Roles arrive as |
|---|---|---|
| Entra app roles | `oid` | `roles` claim (v2 tokens; `…/claims/role` URI on v1) |
| Entra, behind App Service / Container Apps Easy Auth | `X-MS-CLIENT-PRINCIPAL-ID` | the same claims, base64-JSON in `X-MS-CLIENT-PRINCIPAL` |
| Okta | `sub` | `groups` claim (filtered to the app's groups) |
| Keycloak | `sub` | `realm_access.roles` / `resource_access.<client>.roles` |
| Auth0 | `sub` | a namespaced custom claim |
| Google Workspace | `sub` | **no groups claim**: group emails via the Directory API, mapped with `SMALLSTACK_DIRECTORY_ROLE_MAP` |
| oauth2-proxy / Pomerium / Authelia / Cloudflare Access | a header | a header (`X-Forwarded-Groups`, `Remote-Groups`, …) |

Everything from "list of strings" downward is identical and lives in
`apps/access/directory.py`. The provider-specific part is only reading the
subject and the list.

## Three ways in

1. **A trusted proxy in front of Django** (Easy Auth, oauth2-proxy, Pomerium,
   Authelia, Cloudflare Access) signs people in and forwards who they are in
   headers. Install **`TrustedProxyMiddleware`** and name a **principal
   reader**: a preset or your own few lines (`request -> Principal | None`).
   The middleware holds every trust and safety rule.
2. **Your own OIDC or SAML library** (`mozilla-django-oidc`,
   `django-allauth`, `python3-saml`) runs the sign-in flow; in its callback or
   claims hook, call **`sign_in_or_refuse(provider, subject, roles, …)`** and
   refuse on `None`.
3. **You already know who is who** (your own table keyed on the provider's
   id, accounts made before single sign-on): call **`link_identity(user,
   provider, subject)`** once per person; ways 1 and 2 then find that account
   by subject.

### 1. The trusted proxy: `TrustedProxyMiddleware` + a reader

```python
# config/settings/…
MIDDLEWARE = [
    ...,
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.access.providers.proxy.TrustedProxyMiddleware",   # directly after
    "apps.access.view_as.ViewAsMiddleware",
    ...,
]
SMALLSTACK_DIRECTORY_PRINCIPAL_READER = "apps.access.providers.easyauth.read_principal"
# SMALLSTACK_DIRECTORY_PROXY_TRUSTED=True  ← in the environment of the deployment the proxy fronts, only
```

The order is **Authentication → TrustedProxy → ViewAs**. **The header-forgery
warning:** the proxy strips these headers from what a client sends, so behind
it they can't be forged. Anywhere a request can reach Django without passing
through the proxy (local development, a staging slot without
authentication, a container port reachable directly) anyone can send them and
**be anyone**. So the middleware ignores them unless
`SMALLSTACK_DIRECTORY_PROXY_TRUSTED` is on; set it only where the proxy fronts
every request. `manage.py check` reports the setting without the middleware
(`access.W010`), the middleware out of place (`access.W011`), the setting
without a reader or with one that won't import (`access.E002`, `access.E003`),
and the middleware with the setting off (`access.I010`).

What the middleware does, whatever the reader:

- **no principal**: the request goes on as Django sees it, so a break-glass
  local sign-in works where the proxy lets a request through without one;
- **a principal the reader can't read** (it raises `InvalidPrincipal`: bad
  encoding, a subject that disagrees with itself, an identity provider it
  doesn't sign in): **403**, never "anonymous", so it can't fall back to a
  local session the browser also carries;
- **a principal**: `sign_in_or_refuse(provider, subject, roles, …,
  link_by_email=False)`. The subject is the only key; the forwarded email only
  fills a newly created account's address and is **never used to link**.
  Refused (no recognised role, no roles claim, a deactivated account, a role
  that means two groups) is the themed 403; otherwise `request.user` is that
  account, whoever the session said;
- under `SMALLSTACK_DIRECTORY_PROXY_PUBLIC_PATHS` (`/health/`, `/static/`,
  `/status/`) a refused or unreadable principal is served as **anonymous**,
  never as the session's user;
- the principal is **never written into Django's login session**: a request
  without the headers is anonymous (or the local session's user);
- an unchanged principal is synced at most every
  `SMALLSTACK_DIRECTORY_PROXY_RESYNC_SECONDS` (300; 0 syncs every request), and
  only while the identity still links that subject to that active account and
  a role is still recognised. A changed principal, another person, a deleted
  identity or a deactivated account is looked at again at once.

**The readers.** A reader takes the request and returns
`apps.access.providers.proxy.Principal(provider, subject, roles, name=,
email=)`, `None` when there is no principal, or raises `InvalidPrincipal`.
`roles=None` means the claim is missing (nothing changes, the sign-in is
refused); `[]` means the provider said "none". Two ship:

| Reader | For | Settings |
|---|---|---|
| `apps.access.providers.easyauth.read_principal` | Azure App Service / Container Apps authentication ("Easy Auth") in front of Entra | none: the platform fixes the header shape |
| `apps.access.providers.headers.read_principal` | plain headers: oauth2-proxy, Pomerium, Authelia, Cloudflare Access-style | `SMALLSTACK_DIRECTORY_HEADER_PROVIDER` (`proxy`), `SMALLSTACK_DIRECTORY_HEADER_SUBJECT` (`X-Forwarded-User`), `SMALLSTACK_DIRECTORY_HEADER_ROLES` (`X-Forwarded-Groups`), `SMALLSTACK_DIRECTORY_HEADER_ROLES_SEPARATOR` (`,`), `SMALLSTACK_DIRECTORY_HEADER_EMAIL` (`X-Forwarded-Email`), `SMALLSTACK_DIRECTORY_HEADER_NAME` (none) |

The headers reader: no subject header is no principal; a roles header
without a subject, or an empty subject, is `InvalidPrincipal`; no roles header
at all is `roles=None`, an empty one `[]`. Point `_SUBJECT` at the provider's
stable id, not an email the person can change. A UTF-8 name in `_NAME` is read
as UTF-8 (headers arrive as latin-1), and every reader's name is stored without
control or invisible format characters, at most 150 characters. Your own reader, for a proxy
that forwards a signed JWT (Cloudflare's `Cf-Access-Jwt-Assertion`), verifies
the token and returns a `Principal`; raising `InvalidPrincipal` on a bad
signature gives the 403.

### 2. Your own library: `sign_in_or_refuse`

```python
from django.core.exceptions import PermissionDenied

from apps.access.directory import sign_in_or_refuse

identity = sign_in_or_refuse(
    "okta",                  # the <provider> in directory:<provider>
    claims["sub"],           # the provider's stable subject — never the email
    claims.get("groups"),    # the list as sent; None when the claim is absent
    email=claims.get("email", ""),
    name=claims.get("name", ""),
    link_by_email=False,     # unless the provider verified the email; see below
)
if identity is None:
    raise PermissionDenied   # no recognised role, a missing claim, a deactivated account
user = identity.user         # log this account in with your library's own login()
```

### 3. Accounts you already have: `link_identity`

```python
from apps.access.directory import IdentityConflict, link_identity

link_identity(account, "entra", oid, email=email, name=name)  # idempotent
```

The recommended way to keep someone's pre-single-sign-on account and history.
It never moves an identity: a subject already linked to another account, or an
account already linked to a different subject of the same provider, raises
`IdentityConflict` (either would sign one person in as someone else). Unlink
in the admin first if that's really what you mean.

## Worked examples

### Entra behind Easy Auth (App Service or Container Apps)

1. Declare the groups with `directory_role` (below) and deploy; create the
   app roles and groups from the manifest (*Entra, step by step*).
2. Turn on App Service / Container Apps authentication with the Microsoft
   provider, "require authentication".
3. Settings: the middleware as in way 1,
   `SMALLSTACK_DIRECTORY_PRINCIPAL_READER =
   "apps.access.providers.easyauth.read_principal"`, and
   `SMALLSTACK_DIRECTORY_PROXY_TRUSTED=True` in that app's environment only.

The reader takes the `oid` from `X-MS-CLIENT-PRINCIPAL-ID` (cross-checked
against the principal's own object-id claim), roles from the claim type the
principal names in `role_typ`, `roles` (v2) and the `…/claims/role` URI (v1),
`None` when there is no role claim at all, and the email from
`preferred_username` then `email`. Only the `aad` identity provider signs in;
a principal from Easy Auth's others (Google, GitHub) is refused. Entra leaves
the roles claim out when someone holds no role, so removing a person from
every role refuses them on their next request but leaves their directory
groups as they were; deactivate the account to cut API tokens too. Signing
out is Easy Auth's (`/.auth/logout`): Django's own sign-out doesn't end the
Easy Auth session.

### oauth2-proxy in front of Okta

```bash
oauth2-proxy --provider=oidc --oidc-issuer-url=https://example.okta.com/oauth2/default \
  --user-id-claim=sub --oidc-groups-claim=groups \
  --pass-user-headers=true --upstream=http://app:8000
```

```python
SMALLSTACK_DIRECTORY_PRINCIPAL_READER = "apps.access.providers.headers.read_principal"
SMALLSTACK_DIRECTORY_HEADER_PROVIDER = "okta"
# defaults: X-Forwarded-User (the sub), X-Forwarded-Groups (comma-separated), X-Forwarded-Email
```

Filter the groups claim at Okta to the app's own groups. Bind the app so only
oauth2-proxy can reach it, then set `SMALLSTACK_DIRECTORY_PROXY_TRUSTED=True`.
Pomerium (`X-Pomerium-Claim-*`) and Authelia (`Remote-User`,
`Remote-Groups`) are the same reader with other header names.

### A hand-written OIDC callback

```python
# apps/website/views.py — after your library (authlib, requests-oauthlib)
# has exchanged the code and verified the ID token into `claims`.
from django.contrib.auth import login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

from apps.access.directory import sign_in_or_refuse


def oidc_callback(request):
    claims = verify_and_decode_id_token(request)          # yours: signature, iss, aud, nonce, exp
    identity = sign_in_or_refuse(
        "keycloak", claims["sub"], claims.get("realm_access", {}).get("roles"),
        email=claims.get("email", ""), name=claims.get("name", ""), link_by_email=False,
    )
    if identity is None:
        raise PermissionDenied("You have no role in this application.")
    login(request, identity.user, backend="django.contrib.auth.backends.ModelBackend")
    return redirect("/")
```

Unlike the proxy, this *does* log the account into Django's session: the
library owns the session, and roles change at the next sign-in.

## Email linking: off, and why

An account's email is set by its holder on the profile page and nobody
verifies it; a provider's email claim is often editable too (Entra's `email`,
the "nOAuth" pattern). Matching a new subject on it would hand that directory
user, with their roles, to whoever typed the address. So by default a new
subject always gets **a new account**; `link_identity` attaches an existing one.

`SMALLSTACK_DIRECTORY_LINK_BY_EMAIL=True` lets `resolve_identity` /
`sign_in` / `sign_in_or_refuse` link a new subject to a **pre-provisioned**
account instead: exactly one account has the email (case-insensitively), and
it is active, not staff, not superuser, has **no usable password** (invited
and never set one, or made for SSO) and no directory identity of any provider.
Everything else gets a new account and a logged reason. It applies only to
callers that pass `link_by_email=True` (the default for the functions; the
proxy middleware always passes `False`), so pass it only when the provider
verified the address. Every link to an account that already existed
(`link_identity`, or sign-in matching by email) is recorded as an
`identity_linked` access event, a grant (with the matched address when by
email); deleting an identity records `identity_unlinked`. Both are under
*Directory links* on the Changes page.

## What sign-in does

`sign_in(provider, subject, roles, *, email=, name=, link_by_email=True)` is
the non-refusing form: it returns `(identity, result)` (`result.unknown`
lists roles no group carries; logged once, shown as a finding).
`sign_in` is `resolve_identity` (find or create the account by `(provider,
subject)`) followed by `sync_roles` (set the directory-managed groups to
exactly the roles sent), and then stamps the account's `last_login` (at most
every 15 minutes), so a directory user isn't "never signed in" and the
dormancy findings see the sign-in. A backend that calls the two halves itself
gets no stamp; prefer `sign_in`. Call it on every authenticated request if your proxy
re-sends claims, or once per session on the sign-in callback; it's idempotent
and cheap (one query per directory-managed group plus the user's groups).

What `sync_roles` guarantees:

- Directory-managed groups (declared with `directory_role`) are set to
  **exactly** the matching roles. Groups without a role are **never touched**,
  so a locally granted group survives.
- **`roles=None` changes nothing.** A missing claim is a misconfiguration (the
  app registration was edited, the token version changed), not "this person
  holds nothing"; stripping everyone who signs in that morning is the wrong
  answer. It logs a warning (once per account until the process restarts,
  since a proxy sends the claim on every request) and stamps `last_seen_at`. **`[]` strips**: the
  directory said they hold no roles.
- `is_staff` is set when any resulting group was declared `staff=True`. It is
  never unset by the sync (a local administrator may have set it). The
  `directory_staff_orphaned` finding lists accounts a directory group made
  staff that are in no staff group now; take the flag off there.
- `is_superuser` is never touched. The `directory_superuser` finding goes red
  if a backend does it anyway, and `directory_reachable_superuser` goes red
  for a superuser account that has a directory identity (the directory never
  granted it, but whoever holds that subject is a superuser here).
- `resolve_identity` **never links a superuser, staff, deactivated or
  password-holding account by email**: the person gets a separate,
  unprivileged account and a warning is logged. Linking a
  superuser is only ever deliberate, through `link_identity`, and the finding
  above still flags it.
- Every change is recorded from `directory:<provider>` through the same
  signals as any other access change.
- **The display name is taken once.** An account `resolve_identity` creates or
  links takes the provider's `name` as its profile display name when that is
  empty, from the first page on. Later sign-ins never change it (a name its
  owner set stands), so an account first seen without a name keeps the
  username until someone sets one on the profile page.

### Marking a group directory-managed: code, page, REST, CLI

Four equivalent ways; each one records a change and gives the same result
(the sync, the refusals, the manifest and the findings don't care which):

| Where | How | Notes |
|---|---|---|
| Code | `register_group("Blog editors", permissions=[…], directory_role="Blog.Editors", staff=False)` in the app's `groups.py`, or `map_directory_role("Blog editors", "Blog.Editors")` for a group declared elsewhere | Applied at the next `migrate`; the page shows it read-only. A declaration wins over a page mapping. |
| Page | Group page → *Membership* → *Make directory-managed…* (role key, *Members are staff*); *Make local* undoes it | Setting or changing the role or *Members are staff* decides who is in the group, so it needs `auth.change_group` **and** the membership bar: `accounts.change_user` and every permission the group grants (as adding a member). *Make local* needs `auth.change_group` and `accounts.change_user` (it keeps members the directory would remove). Each is offered only to someone who may use it, and REST and the CLI refuse the same way. Not offered for a group declared in code. With members, the group can't be deleted until it's local. |
| REST | `PATCH /smallstack/api/access/groups/{group}/` with `{"directory_role": "Blog.Editors", "staff": false}`; `""` makes it local | Auth-level token; 400 for a bad or taken key. |
| CLI | `manage.py access group role "Blog editors" Blog.Editors [--staff] [--user ACTOR]`; `""` makes it local | Without `--user`, a local command. |

The page, REST and CLI all call `services.set_directory_role(group, role,
staff=, actor=, source=)`. It stores a `ManagedGroup` with `source="page"`
(a declared group's row is `source="code"`), refuses a group declared in code,
a key with spaces, a key another group already carries, and an actor below the
membership bar (`services.directory_role_refusal(actor, group, linking=)`), and records a
`directory_role_set` event (`detail`: from, to, staff, member count).
**Role keys are matched exactly at sign-in** (`Blog.Editors` is not
`blog.editors`): a claim in another case is an unknown role, so the person
leaves the group, which fails closed. Keys are unique ignoring case on every
surface (page, REST, CLI, `register_group`, `map_directory_role`), so the
directory's casing can never pick between two groups. Send the key exactly as
the group carries it.

A declaration (`register_group(..., directory_role=)`) whose key a group set
on the Access pages carries is a clash for a person to settle (`access.E001`,
below). A key still on a group **no longer declared** (a declaration renamed
keeping its role) moves to the declaration at the next `migrate`, and the old
group goes local (recorded as `directory_role_set` with `declared_by`, logged,
listed under `released_roles` in `sync_groups()`'s summary, and printed by
`migrate`). A declaration whose **name** matches an existing group made on the
page (or by hand) takes that group over: its members get the declared
permissions; it is logged, printed by `migrate` and listed under `adopted`,
and a page role the declaration replaces is recorded as `directory_role_set`.
The sync after `migrate` logs a failure and carries on, so `manage.py check`
warns (`access.W002`) when a declared role isn't in the database (a failed
sync, or a clash with a page role run past E001); during a rollback
of the access migrations the sync is skipped. **Current members keep the group until their next directory sign-in**; *make
local* keeps the members it has. A page group's name and permissions stay
editable on the page while it's directory-managed; only membership is the
directory's.

### Declaring the groups

```python
# apps/<app>/groups.py
from apps.access.registry import map_directory_role, register_group

register_group("Service administrators", permissions=[...], directory_role="Service.Admin", staff=True)
register_group("Event planner", permissions=["events.plan_event"], directory_role="Events.Planner")

# SmallStack's shipped groups, from your own groups.py — never edit theirs:
map_directory_role("Access reviewer", "Access.Reviewer")
map_directory_role("Log reader", "Logs.Reader")
```

`directory_role` is the one name everywhere: the Entra app-role `value`, the
Okta group name, the key in your Cloudflare policy. Keep to
`[A-Za-z0-9._-]` and treat it as permanent (renaming is a migration in both
places; display names can change freely).

**Other values for the same group: `accepts=`.** When the directory sends a
different value for a group you've declared (an app role renamed in Entra
while the old one is still assigned, a value you can't change), list it on
the declaration:

```python
register_group("Event planner", permissions=[...], directory_role="Events.Planner",
               accepts=["Events.Organiser"])
map_directory_role("Log reader", "Logs.Reader", accepts=["Ops.Logs"])
```

The sync reads an accepted value as the `directory_role`: the group is set,
the identity's roles show `Events.Planner`, and it's never an *unknown role*.
The manifest lists only `directory_role`, the group page shows the aliases,
and no value may mean two groups: one group's `directory_role` and another's
alias, an overlay made before its group is declared, or a role set on the
Access pages, compared ignoring case. That is a `ValueError` at import when the clash is already
visible, `access.E001` from `manage.py check` once everything is registered,
a refusal on the Access page, and at sign-in a value that means two groups
refuses the sign-in (`sign_in_or_refuse`) and grants neither (`sync_roles`).
`access.E001` stops `migrate` before the group sync; run anyway
(`--skip-checks`, a direct `sync_groups()`), the sync leaves a role set on the
Access pages where it is, keeps the declared group's previous role, logs the
clash and lists it under `role_clashes` in its summary. Settle it by making
the page group local (or declaring another role); the next sync applies the
declaration. A role still on a group **no longer declared** (a declaration
renamed in a release, keeping its role) is different: the sync moves it to the
declaration, makes the old group local, records `directory_role_set` with the
role and staff flag it had, and lists it under `released_roles`.
Prefer it to
`SMALLSTACK_DIRECTORY_ROLE_MAP`: the setting rewrites a value for every
declaration, SmallStack's own tests included, while an alias belongs to its
declaration and goes where it goes. Keep the setting for a provider whose
values can't be keys at all (Google group emails).

### Failing closed without creating accounts

Use `sign_in_or_refuse`: it returns the identity to sign in, or `None` to
refuse. A subject seen before is **synced first** — so someone IT removed from
every role (`[]`) loses their directory groups at once, instead of keeping them
behind a 403 — and then refused if no recognised role remains. A subject never
seen is refused before any account is created. A missing claim (`None`)
changes nothing and is refused. (`recognised_roles(roles)` answers the role
question alone, without a write.)

Behind a proxy, `TrustedProxyMiddleware` does exactly this (way 1); in a
library's callback, call it yourself (way 2).

A refused person's API tokens keep working until revoked (the sign-in can't
reach them): the *accounts the directory hasn't seen, with live tokens* finding
is the safety net, and deactivating the account revokes them.

## Entra, step by step

1. **Declare** the groups with `directory_role` and deploy.
2. **Emit the manifest** on the server:
   `manage.py access directory-manifest --provider entra --json`. It lists the
   `appRoles` to PATCH onto the app registration (ids are `uuid5` of the role,
   so reruns update rather than duplicate) and, per role, the security group
   to create (`APP - <brand> - <group>`) and assign to it.
3. **An Entra administrator** runs that against the tenant (Graph:
   `Application.ReadWrite.OwnedBy`, `Group.Create`,
   `AppRoleAssignment.ReadWrite.All`). The deployed app holds none of these.
   Group-to-role assignment needs Entra ID P1. Only *direct* members of the
   assigned group get the role: nested groups aren't honoured, so use flat or
   dynamic groups.
4. **Sign people in**: behind Easy Auth as in *Worked examples*, or with an
   OIDC library reading `oid` and `roles` from the ID token (way 2).
5. **Switch the token off the groups claim** once the roles path is live
   (`groupMembershipClaims: None`): the groups claim lists every group the user
   is in, and above 200 Entra drops it entirely (the "overage"), which reads as
   "no groups" and locks everyone out.

## Okta / Keycloak / Auth0 (native OIDC)

Use `mozilla-django-oidc` or `django-allauth`; don't write the redirect and
code exchange yourself. In its claims hook (`OIDCAuthenticationBackend.
create_user` / `update_user`, or allauth's `pre_social_login` /
`populate_user`) call `sign_in_or_refuse(provider, claims["sub"],
claims.get("groups"), …, link_by_email=False)`, refuse on `None` (so a
deactivated account or one without a role doesn't get in) and return
`identity.user`. Filter the groups claim at the provider to the
app's own groups so the list stays short and the names stay stable.

## Google Workspace

Google's OIDC token has no groups claim. After sign-in, fetch the user's groups
with the Admin SDK Directory API (a service account with domain-wide
delegation, `admin.directory.group.readonly`) and pass the group emails as
roles, with `SMALLSTACK_DIRECTORY_ROLE_MAP = {"service-admins@example.com":
"Service.Admin"}`.

## The migration from "we already set groups ourselves"

1. Declare the existing groups with their `directory_role`, **keeping the
   Django group names** so every `has_perm` and mixin keeps working.
2. Dual-read: keep the old mapping (GUIDs, a settings list) as a fallback
   while the new roles are rolled out, so nobody is locked out between the
   directory change and the deploy. Replace `user.groups.set(...)` with
   `sign_in(...)`. If you already match people to accounts by `oid`,
   `link_identity` each one first (a data migration or a one-off script), so
   `sign_in` reuses those accounts instead of matching by email.
3. Stop granting `is_superuser` from the directory. Administrators get a group
   with explicit permissions; one local break-glass superuser (password in
   the vault) stays outside the directory. Replace `is_superuser` checks with
   named permissions app by app, last.
4. Remove the fallback and the settings lists; the Access pages now show the
   groups as directory-managed and refuse local edits.

## What the Access pages show

- A directory-managed group's page: *directory-managed* under Membership,
  the role, no *Add people* or remove controls, and the current members'
  emails to hand the directory administrator. Local membership changes are refused on
  REST, the CLI and approvals too, with the reason
  (`SMALLSTACK_DIRECTORY_LOCAL_OVERRIDE` lifts it).
- A user's page: each provider that has seen them, when, and the roles it
  sent; the *directory* badge on their directory-managed groups; `added by
  directory:<provider>` (e.g. `directory:okta`) on the membership row.
- Findings: `directory_local_changes`, `directory_superuser`,
  `directory_reachable_superuser`, `directory_staff_orphaned`, `directory_unknown_roles`, `directory_undeclared_groups`,
  `directory_unseen_with_tokens`.

## Questions

The help page `apps/smallstack/docs/single-sign-on.md` (Help → Single
Sign-On) is the operator's version of this skill, with the Entra steps; the
*Questions people ask* section of `apps/smallstack/docs/access-control.md`
answers the common ones (does a group have to exist first, when does a
removal take effect, how break-glass accounts work, what Django checks on its
own). Keep the three in step when the behaviour changes.

## Limits

- **Changes land at the next sign-in.** Removing someone from an Entra group
  takes effect when their session renews; check the proxy's cookie and token
  lifetime. Disabling the user in the directory blocks sign-in at once.
- **Nobody is deprovisioned.** An account whose owner left can't sign in but
  keeps its row and its API tokens until revoked; `directory_unseen_with_tokens`
  is the safety net. SCIM (the directory pushing users and groups) would fix
  both and is a later, separate feature.
- **Accounts appear on first sign-in**, not before.

## Don't

- Don't match a directory user by email. The subject is stable; a mailbox
  can be renamed or reissued to someone else, and a profile email is
  whatever the account's holder typed. Leave `SMALLSTACK_DIRECTORY_LINK_BY_EMAIL`
  off and use `link_identity`; turn it on only if every account it could
  match was pre-provisioned by an administrator.
- Don't call `user.groups.set(...)` or `add(...)` from a sign-in backend; call
  `sign_in` so the rules above hold and the change is recorded.
- Don't treat a missing roles claim as "no roles". `sync_roles` won't; don't
  convert `None` to `[]` before passing it.
- Don't grant `is_superuser` from a claim, ever.
- Don't set `SMALLSTACK_DIRECTORY_PROXY_TRUSTED` anywhere the proxy doesn't
  front every request (a dev box, a staging slot without authentication, a port
  reachable directly): the headers are then anyone's to send.
- Don't give the deployed app directory write permissions to create its own
  roles and groups. That's one script run by a directory administrator.
