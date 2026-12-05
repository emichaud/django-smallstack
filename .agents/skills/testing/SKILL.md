---
name: testing
description: "Read before writing tests — pytest/locmem stack, patterns for email + multi-step auth flows + CRUDView + guardrails, regression guards, and the form.is_valid()/DeleteView gotchas"
license: MIT
metadata:
  source: "docs/skills/testing.md"
  section: "Available Skills"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/testing.md` by `make skills-index` — edit the source, not this file.

# Skill: Testing (pytest, auth flows, email, CRUDView, regressions)

**Read this before writing or changing tests** — especially for auth, email, or
User-Manager / CRUDView work. It documents the test stack, the conventions, the
patterns for the hard-to-test surfaces (emails, multi-step auth, guardrails),
and the gotchas that have bitten this codebase.

## The stack

- **pytest + pytest-django + pytest-xdist** (`make test` runs on every core; `uv run pytest` runs in one process).
- Settings: **`config.settings.test`** (`--ds=config.settings.test`, set in `pyproject.toml [tool.pytest.ini_options]`). It `from .base import *`, then for speed/determinism sets:
  - `EMAIL_BACKEND = locmem` → sent mail lands in `django.core.mail.outbox` (reset per test).
  - `AXES_ENABLED = False` → `client.login()` works without a request; no lockout flakiness.
  - Fast `PASSWORD_HASHERS`.
  - `AUTHENTICATION_BACKENDS` inherits base, so the `EmailOrUsernameBackend` is active in tests.
- `testpaths = ["apps"]`; test files match `test_*.py`, `*_test.py`, `tests.py`. Put tests in `apps/<app>/tests.py` or `apps/<app>/test_<area>.py`.
- Coverage is off by default; **`make coverage`** runs the suite with it (about 40% slower).
- `make test` runs `pytest -n auto`, so every test must hold up in a worker of its own: no reliance on test order, on another test's rows, or on a fixed port or file path. `PYTEST_WORKERS=0 make test` runs in one process when you need to tell an isolation bug from a real one.

```bash
make test                                   # full suite, every core (~1.5 min)
make coverage                               # full suite + coverage report
uv run pytest apps/accounts -q              # one app
uv run pytest -k invite                     # by name
uv run pytest apps/accounts/test_invite_passwordless.py::TestInvite -q
```

## Conventions (match these)

```python
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

pytestmark = pytest.mark.django_db        # module-level DB access
User = get_user_model()

@pytest.fixture
def staff_user(db):
    return User.objects.create_user("staff", email="s@x.com", password="pw", is_staff=True)

def test_staff_only(client, staff_user):
    client.force_login(staff_user)        # skip the login form
    assert client.get(reverse("manage/users-list")).status_code == 200
```

- `client` is pytest-django's test-client fixture. **`force_login(user)`** to authenticate without credentials; **`client.login(username=…, password=…)`** when you're testing the login path itself.
- Authenticated-but-unauthorized → **403** (StaffRequiredMixin); unauthenticated → **302** to the login URL. Use this to assert "is the session logged in":
  ```python
  assert "_auth_user_id" in client.session
  ```
- Override settings per-test with the **`settings`** fixture: `settings.SMALLSTACK_PASSWORDLESS_LOGIN = True`.

## Pattern: email flows (the whole point of locmem)

Don't scrape the dev console — read `mail.outbox`, and pull the link/code straight out to drive the next step.

```python
from django.core import mail

def test_invite_emails_a_set_password_link(client, staff_user):
    from django.contrib.auth.models import Permission

    # Inviting needs accounts.add_user, not just the staff flag.
    staff_user.user_permissions.add(Permission.objects.get(codename="add_user", content_type__app_label="accounts"))
    client.force_login(staff_user)
    client.post(reverse("accounts:invite"), {"email": "new@acme.com"})

    assert len(mail.outbox) == 1
    msg = mail.outbox[0]
    assert msg.to == ["new@acme.com"]
    html = next(c for c, t in msg.alternatives if t == "text/html")   # HTML part
    # ... assert the link / branding is present, or extract a token to POST next.
```

For **codes** (passwordless), the 6-digit code is in the subject + body:

```python
import re
code = re.search(r"\b(\d{6})\b", msg.subject + msg.body).group(1)
```

**No-enumeration tests**: an unknown email must produce the *same* response and **send nothing** — assert `len(mail.outbox) == 0`.

## Pattern: multi-step auth flows

The test client carries the session across requests, so two-step flows just work:

```python
def test_passwordless_login(client, settings):
    settings.SMALLSTACK_PASSWORDLESS_LOGIN = True
    User.objects.create_user("u", email="u@x.com", password="pw")
    client.post(reverse("accounts:passwordless_login"), {"action": "request", "email": "u@x.com"})
    code = re.search(r"\b(\d{6})\b", mail.outbox[0].subject).group(1)
    resp = client.post(reverse("accounts:passwordless_login"), {"action": "verify", "code": code})
    assert resp.status_code == 302 and "_auth_user_id" in client.session
```

**Token links** (invite accept / password reset) — build them with Django's generator instead of parsing the email when you only care about the accept step:

```python
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

uid = urlsafe_base64_encode(force_bytes(user.pk))
token = default_token_generator.make_token(user)
url = reverse("accounts:invite_accept", kwargs={"uidb64": uid, "token": token})
```

## Pattern: CRUDView management pages

A CRUDView (e.g. `UserCRUDView`) generates `{url_base}-list|create|update|delete`
URL names. Test the four operations + the staff gate:

```python
client.post(reverse("manage/users-create"), {"username": "x", "is_active": "on",
            "password1": "Cr3ate!pass99", "password2": "Cr3ate!pass99"})   # 302 on success
client.get(reverse("manage/users-update", kwargs={"pk": u.pk}))            # 200
client.post(reverse("manage/users-delete", kwargs={"pk": u.pk}))          # 302 → list
```

Unchecked checkboxes (`is_staff`, `is_active`) are **omitted** from the POST, not sent as `False`.

## Regression guards (cheap insurance)

When a refactor can silently swap behaviour, assert the wiring directly. Example —
the v0.11.19 CRUD refactor renamed the form template suffix (`form` → `create`/`edit`)
and silently dropped the User Manager's tabbed form:

```python
def test_user_form_template_is_used():
    from apps.usermanager.views import UserCRUDView
    for suffix in ("create", "edit", "form"):
        assert UserCRUDView._get_template_names(suffix) == ["accounts/user_form.html"]

def test_edit_renders_tabbed_form(client, staff_user):
    client.force_login(staff_user)
    body = client.get(reverse("manage/users-update", kwargs={"pk": staff_user.pk})).content.decode()
    assert "user-tabs" in body            # not the generic CRUD form
```

## Framework tests must not pin what downstreams may legitimately change

Every test here ships to every clone. A test that asserts *configuration* or a
*policy layer* rather than the behaviour it names turns a legitimate downstream
customisation into a red suite — which trains people to ignore a red suite.
This has bitten four times:

| Test asserted | Downstream that broke | Fix |
|---|---|---|
| the literal string `"SmallStack Status"` | any project setting `BRAND_NAME` | assert `settings.BRAND_NAME` |
| one theme's `✓`/`—` boolean glyphs | any project overriding `detail_grid.html` | assert False renders *differently* from True |
| memo self-heal, driven through the help-search **dispatcher** | a project routing Postgres to the fallback scan | drive the FTS query path directly; pin routing in its own named test |
| a group named `"Readers"`, the directory role `"Service.Admin"` | any project whose migrations made a group or role of that name (unique constraints), or set `SMALLSTACK_DIRECTORY_*` in `.env` | `isolate_from_downstream` (below) |

**The rule:** test the invariant *at the layer where it lives*. The self-heal
fix lives in the query functions, so the test calls those — not the dispatcher
that decides which engine reaches them. Where a routing/policy contract is
genuinely upstream's (and it often is), give it **its own test with a name that
says so**, so a diverging downstream sees one honest failure ("you overrode the
dispatcher") instead of three misleading ones about something else.

**The project's data is in the test database too.** Framework tests run
against the project's migrated database: its declared groups, their directory
roles, whatever its post-migrate hooks made. The root `conftest.py` runs
`apps.smallstack.isolation.isolate_from_downstream` before every framework test
(a test under `apps/<framework app>/`, never the project's own): it renames
every group SmallStack didn't declare to `downstream group #<pk>`, clears
directory roles and restores the `SMALLSTACK_DIRECTORY_*` settings, all rolled
back with the test. A framework test that needs another unique value a
project may also hold (a slug, a username) should either pick one no project
would (`test-…`) or extend that function. To check, seed the collision
yourself: a `-p` plugin with an autouse fixture that creates the project's rows
before each test, then run the suite.

Corollary: when a downstream reports "your new tests fail on our fork," check
whether the tests over-reach before assuming the fork is wrong — and read their
justification, because it may be reporting a second bug (it did here: the
routing divergence existed to dodge an upstream performance bug).

## Gotchas (these have caused real bugs here)

1. **`form.is_valid()` mutates the model instance.** A `ModelForm`'s `is_valid()`
   runs `construct_instance`, copying cleaned data onto `form.instance` (= the
   view's `self.object`). Any guard that reads "the old value" must capture it
   **before** validating, or it compares new-vs-new:
   ```python
   self.object = self.get_object()
   was_staff = self.object.is_staff          # capture BEFORE get_form()/is_valid()
   ```
2. **Django 5+/6 `DeleteView` doesn't call `delete()` on POST** — it routes through
   `FormMixin.form_valid()`. Guard deletes by overriding **`post()`**, and test the
   guard via a `client.post(...delete...)` returning 403 (overriding `delete()`
   alone is a silent no-op — exactly how an old self-delete guard broke).
3. **`mail.outbox` is per-test**, auto-reset by pytest-django. Assert `len(...)`
   rather than clearing it yourself.
4. **`client.login()` needs axes off** (it is, in test settings) because the axes
   backend wants a request. For unauthenticated-flow tests, `force_login` sidesteps it.
5. **Settings read at import time** (e.g. feature flags pulled into module-level
   constants) won't pick up the `settings` fixture. The auth views read flags at
   request time via `getattr(settings, ...)`, so `settings.SMALLSTACK_PASSWORDLESS_LOGIN = True`
   works — but if you add a flag, read it inside the view/dispatch, not at import.

## Where to look

- `apps/accounts/test_invite_passwordless.py` — invite, passwordless, email login.
- `apps/accounts/tests.py` — password-reset email (HTML alternative, no enumeration).
- `apps/usermanager/tests/test_usermanager.py` — CRUD, create-with-password, guardrails, account actions, the tabbed-form regression guard.
- `conftest.py` (root) — session-scoped DB setup for the MCP test-only tables.

## Related skills

- `authentication.md` — the auth surfaces these tests cover.
- `user-management.md` — the User Manager / CRUDView under test.
- `background-tasks.md` — testing tasks (use `locmem` + run the task inline).
