"""``sc`` — SmallStack's framework CLI: a fifth thin skin over the same operations as the
web/REST/MCP surfaces.

Git-style subcommands over the ``CRUDView`` registry (``manage.py sc <verb> …`` / ``sc <verb> …``
via the console shim). Read verbs (this module's P1 scope):

    sc ls                       # every registered CRUDView model (a → api, m → mcp, s → search)
    sc ls user -q alice --json  # rows of one model (search / --filter / --order / --limit)
    sc get user 3               # one object's detail fields
    sc describe user            # introspection: fields, search/filter fields, actions, flags
    sc search "acme"            # cross-model keyword search (via apps.search)

Reuses the transport-agnostic helpers the MCP factory already proves out (``apply_search`` /
``apply_filters`` / ``apply_ordering`` / ``serialize`` + ``get_list_queryset`` tenancy), so results
match the REST/MCP surfaces. Every read verb accepts ``--json``; failures exit non-zero.
"""

from __future__ import annotations

import argparse
import difflib
import sys
from collections import Counter
from typing import Any, Optional
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Model
from django.http import HttpRequest, QueryDict

from apps.smallstack import row_versions
from apps.smallstack.api import apply_filters, apply_ordering, apply_search, serialize
from apps.smallstack.audit import ADDITION, CHANGE, DELETION, log_write
from apps.smallstack.cli_format import json_dump, table
from apps.smallstack.crud import CRUDView
from apps.smallstack.form_bridge import _accepts_user, build_form, merge_form_payload

# Never emitted by the CLI, even when a view falls back to "all concrete fields" for
# detail: a password hash in --json (which gets piped/logged) is a sharp edge, and the
# User model's real REST surface omits it too.
SENSITIVE_FIELDS = frozenset({"password"})


class Command(BaseCommand):
    help = "SmallStack framework CLI (ls, get, describe, search) over the CRUDView registry."

    # -- dispatch -------------------------------------------------------------

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("subcommand", nargs="?", help="ls | get | describe | search")
        # Not "args": Django pops an "args" dest and passes it positionally to handle().
        parser.add_argument("subargs", nargs=argparse.REMAINDER, help="Arguments for the subcommand.")

    def handle(self, *args: Any, **options: Any) -> None:
        sub = options.get("subcommand")
        dispatch = {
            # resource verbs (model CRUD)
            "ls": self._cmd_ls,
            "get": self._cmd_get,
            "describe": self._cmd_describe,
            "search": self._cmd_search,
            # write verbs (model mutations)
            "new": self._cmd_new,
            "set": self._cmd_set,
            "rm": self._cmd_rm,
            # operational verbs (framework ops)
            "doctor": self._cmd_doctor,
            "backup": self._cmd_backup,
            "token": self._cmd_token,
            "status": self._cmd_status,
            "index": self._cmd_index,
            "webhook": self._cmd_webhook,
            "access": self._cmd_access,
            "commands": self._cmd_commands,
        }
        if sub is None:
            self.stdout.write(self.help)
            self.stdout.write("\nSubcommands: " + ", ".join(dispatch))
            self.stdout.write("Run 'sc ls' for the list of models.")
            return
        handler = dispatch.get(sub)
        if handler is None:
            raise CommandError(f"unknown subcommand {sub!r}; try one of: {', '.join(dispatch)}")
        handler(options.get("subargs") or [])

    # -- shared helpers -------------------------------------------------------

    def _parser(self, verb: str) -> argparse.ArgumentParser:
        return argparse.ArgumentParser(prog=f"manage.py sc {verb}")

    def _resolve_actor(self, username: Optional[str]):
        """A username → User, or None.

        None means **no --user**: the CLI acts as a local admin with full,
        unscoped access (like ``manage.py shell`` and ``sc search``). A username
        scopes reads/writes through the view's ``get_list_queryset`` tenancy hook
        as that user, and is the audit actor.
        """
        if not username:
            return None
        user = get_user_model().objects.filter(username=username).first()
        if user is None:
            raise CommandError(f"no user with username {username!r}")
        if not user.is_active:
            # Every other surface refuses a deactivated account; acting as one
            # would also put its name on the audit entry.
            raise CommandError(f"user {username!r} is deactivated; sc won't act as an inactive account")
        return user

    @staticmethod
    def _shown(view, actor, request, data: dict) -> dict:
        """With ``--user``, a row as that user may see it: the view's
        ``api_row_for`` hook, as REST and MCP apply it (e.g. a dashboard card's
        filter over data they can't open is left out). Without ``--user`` the CLI
        is the local admin and shows everything."""
        hook = getattr(view, "api_row_for", None)
        if actor is None or hook is None:
            return data
        return hook(request, data)

    def _fake_request(self, actor) -> HttpRequest:
        """Minimal HttpRequest so ``get_list_queryset(qs, request)`` sees the acting user."""
        req = HttpRequest()
        req.method = "GET"
        req.user = actor if actor is not None else AnonymousUser()
        req.GET = QueryDict("", mutable=False)
        req.META = {}
        return req

    def _scoped_qs(self, view, actor, request, *, check_view: bool = True):
        """Base queryset, scoped by the view's tenancy hook **only** when acting as
        a user (``--user``). Without ``--user`` the CLI is a local admin tool with
        full access, so no scoping is applied — this keeps ``ls``/``get``/``--counts``
        consistent with each other and with ``sc search``."""
        qs = view._get_queryset()
        if actor is not None:
            refusal = view.off_page_refusal()
            if refusal:
                raise CommandError(refusal)
            # A write verb checks its own permission first (`_check_write_permission`).
            missing = view.missing_permission(request) if check_view else None
            if missing:
                raise CommandError(f"{actor.get_username()} lacks {missing}")
            if check_view and not view.has_model_permission(request, "view"):
                raise CommandError(f"{actor.get_username()} lacks the view permission on {view.model.__name__}")
            # The rest of the view's gate, as REST applies it: its login / staff
            # mixins (eval 48 G2-6). `--user` answers "what does this user see".
            refusal = view.gate_refusal(request, "view") if check_view else None
            if refusal:
                raise CommandError(f"{actor.get_username()} may not read {view.model.__name__}: {refusal}")
            qs = view.get_list_queryset(qs, request)
        return qs

    @staticmethod
    def _display_fields(view, field_list: list[str]) -> list[str]:
        """Drop sensitive fields (password) and many-to-many relations (which don't
        serialize cleanly in the flat CLI view) from a resolved field list."""
        model = view.model
        out = []
        for f in field_list:
            if f in SENSITIVE_FIELDS:
                continue
            try:
                if model._meta.get_field(f).many_to_many:
                    continue
            except Exception:
                pass  # property / computed column — keep it
            out.append(f)
        return out

    # -- model addressing -----------------------------------------------------

    def _tokens_for(self, model, view) -> set[str]:
        """Every lowercased token that addresses this view."""
        meta = model._meta
        toks = {
            meta.model_name,
            f"{meta.app_label}.{meta.model_name}",
            str(meta.verbose_name),
            str(meta.verbose_name_plural),
        }
        for attr in ("mcp_singular", "mcp_plural"):
            val = getattr(view, attr, None)
            if val:
                toks.add(val)
        url_base = view._get_url_base()
        if url_base:
            toks.add(url_base)
            toks.add(url_base.rsplit("/", 1)[-1])
        return {t.lower().replace(" ", "") for t in toks if t}

    def _canonical_token(self, model) -> str:
        """The short display token (``model_name`` unless it collides → ``app.model``)."""
        counts = Counter(m._meta.model_name for m in CRUDView._registry)
        mn = model._meta.model_name
        return mn if counts[mn] == 1 else model._meta.label_lower

    def _resolve_view(self, token: str):
        needle = token.strip().lower().replace(" ", "")
        matches = [(m, v) for m, v in CRUDView._registry.items() if needle in self._tokens_for(m, v)]
        if len(matches) == 1:
            return matches[0][1]
        if not matches:
            all_tokens = sorted({t for m, v in CRUDView._registry.items() for t in self._tokens_for(m, v)})
            near = difflib.get_close_matches(needle, all_tokens, n=3)
            hint = f" did you mean: {', '.join(near)}?" if near else ""
            raise CommandError(f"unknown model {token!r}.{hint} (try 'sc ls')")
        labels = sorted(m._meta.label for m, _ in matches)
        raise CommandError(f"ambiguous model {token!r}; matches {', '.join(labels)}. Use the app.model form.")

    def _sorted_views(self) -> list[tuple[str, type[Model], type[CRUDView]]]:
        """[(canonical_token, model, view)] sorted by token."""
        rows = [(self._canonical_token(m), m, v) for m, v in CRUDView._registry.items()]
        rows.sort(key=lambda r: r[0])
        return rows

    @staticmethod
    def _is_staff_gated(view) -> bool:
        from apps.smallstack.mixins import StaffRequiredMixin

        return any(m is StaffRequiredMixin or (isinstance(m, type) and issubclass(m, StaffRequiredMixin))
                   for m in getattr(view, "mixins", []) or [])

    @staticmethod
    def _is_explorer(view) -> bool:
        return "explorer" in (getattr(view, "__module__", "") or "").lower()

    @staticmethod
    def _cell(obj, field: str) -> str:
        val = getattr(obj, field, "")
        if hasattr(val, "pk"):
            val = str(val)
        text = "" if val is None else str(val)
        text = text.replace("\n", " ")
        return text if len(text) <= 48 else text[:47] + "…"

    @staticmethod
    def _normalize_order(argv: list[str]) -> list[str]:
        """Join ``--order -field`` into ``--order=-field`` so argparse doesn't read a
        descending-order value (leading ``-``) as an unknown option."""
        out: list[str] = []
        i = 0
        while i < len(argv):
            if argv[i] == "--order" and i + 1 < len(argv) and argv[i + 1].startswith("-"):
                out.append(f"--order={argv[i + 1]}")
                i += 2
            else:
                out.append(argv[i])
                i += 1
        return out

    # -- ls -------------------------------------------------------------------

    def _cmd_ls(self, argv: list[str]) -> None:
        parser = self._parser("ls")
        parser.add_argument("model", nargs="?", help="model token (omit to list registered models)")
        parser.add_argument("-q", "--query", help="text search over the model's search fields")
        parser.add_argument("--filter", action="append", default=[], metavar="k=v",
                            help="field filter (repeatable)")
        parser.add_argument("--order", help="comma-separated order fields ('-' prefix = desc; "
                                            "e.g. --order=-created_at)")
        parser.add_argument("--limit", type=int, help="max rows")
        parser.add_argument("--counts", action="store_true",
                            help="include a row count per model (one extra COUNT each)")
        parser.add_argument("--user", help="act as this username (tenancy scoping)")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(self._normalize_order(argv))

        if not opts.model:
            self._ls_models(as_json=opts.json, counts=opts.counts)
            return

        view = self._resolve_view(opts.model)
        actor = self._resolve_actor(opts.user)
        req = self._fake_request(actor)
        qs = self._scoped_qs(view, actor, req)

        if opts.query and view._resolve_search_fields():
            req.GET = QueryDict(urlencode({"q": opts.query}), mutable=False)
            qs = apply_search(qs, req, view)

        if opts.filter:
            pairs: dict[str, str] = {}
            for raw in opts.filter:
                if "=" not in raw:
                    raise CommandError(f"bad --filter {raw!r}; expected key=value")
                key, value = raw.split("=", 1)
                pairs[key] = value
            allowed = set(view._resolve_filter_fields())
            unknown = set(pairs) - allowed
            if unknown:
                raise CommandError(
                    f"unknown filter field(s): {', '.join(sorted(unknown))}. "
                    f"allowed: {', '.join(sorted(allowed)) or '(none)'}"
                )
            req.GET = QueryDict(urlencode(pairs), mutable=False)
            qs = apply_filters(qs, req, view)

        if opts.order:
            # Allow ordering by any concrete DB column (not just list columns);
            # apply_ordering still ignores computed/non-orderable fields.
            allowed_order = ({f.name for f in view.model._meta.concrete_fields}
                             | set(view._get_list_fields()) | {"pk", "id"})
            qs = apply_ordering(qs, opts.order, allowed_order)

        limit = opts.limit or view._resolve_paginate_by() or 50
        limit = max(1, min(int(limit), 500))
        fields = self._display_fields(view, view._get_list_fields())
        # select_related FK columns present in the list so serialize() doesn't N+1.
        fk_names = []
        for f in fields:
            try:
                mf = view.model._meta.get_field(f)
            except Exception:
                continue
            if getattr(mf, "many_to_one", False):
                fk_names.append(f)
        if fk_names:
            qs = qs.select_related(*fk_names)
        from apps.smallstack.pagination import total_order

        rows_objs = list(total_order(qs)[:limit])

        if opts.json:
            self.stdout.write(json_dump([self._shown(view, actor, req, serialize(o, fields)) for o in rows_objs]))
            return
        if not rows_objs:
            self.stdout.write("(no rows)")
            return
        headers = ["ID"] + [f.upper() for f in fields]
        rows = [[str(o.pk)] + [self._cell(o, f) for f in fields] for o in rows_objs]
        self.stdout.write(table(rows, headers))

    def _ls_models(self, *, as_json: bool, counts: bool) -> None:
        data = []
        for token, model, view in self._sorted_views():
            entry = {
                "model": token,
                "label": model._meta.label,
                "name": str(model._meta.verbose_name),
                "api": bool(getattr(view, "enable_api", False)),
                "mcp": bool(getattr(view, "enable_mcp", False)),
                "search": bool(getattr(view, "enable_search", False)),
                "webhooks": bool(getattr(view, "enable_webhooks", False)),
                "explorer": self._is_explorer(view),
            }
            if counts:
                entry["rows"] = view._get_queryset().count()
            data.append(entry)

        if as_json:
            self.stdout.write(json_dump(data))
            return
        if not data:
            self.stdout.write("(no registered CRUDView models)")
            return

        def flags(e):
            return "".join(
                c if e[k] else "-"
                for c, k in (("a", "api"), ("m", "mcp"), ("s", "search"), ("w", "webhooks"))
            )

        headers = ["MODEL", "FLAGS", "NAME"] + (["ROWS"] if counts else [])
        rows = []
        for e in data:
            row = [e["model"], flags(e), e["name"]]
            if counts:
                row.append(str(e["rows"]))
            rows.append(row)
        self.stdout.write(table(rows, headers))
        self.stdout.write(
            "\nflags: a=api  m=mcp  s=search  w=webhooks   ·   'sc describe <model>' for detail"
        )

    # -- get ------------------------------------------------------------------

    def _cmd_get(self, argv: list[str]) -> None:
        parser = self._parser("get")
        parser.add_argument("model", help="model token")
        parser.add_argument("pk", help="primary key")
        parser.add_argument("--user", help="act as this username (tenancy scoping)")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv)

        view = self._resolve_view(opts.model)
        actor = self._resolve_actor(opts.user)
        req = self._fake_request(actor)
        qs = self._scoped_qs(view, actor, req)
        try:
            obj = qs.filter(pk=opts.pk).first()
        except (ValueError, TypeError):
            raise CommandError(f"invalid id {opts.pk!r} for {self._canonical_token(view.model)}")
        if obj is None:
            raise CommandError(f"{self._canonical_token(view.model)} {opts.pk!r} not found")

        result = self._shown(view, actor, req, serialize(obj, self._display_fields(view, view._get_detail_fields())))
        # For `sc set/rm --if-version` (row_versions.py): change only this version.
        result[row_versions.RESULT_KEY] = row_versions.version_of(obj)
        if opts.json:
            self.stdout.write(json_dump(result))
            return
        width = max(len(k) for k in result)
        for key, value in result.items():
            self.stdout.write(f"{key.ljust(width)}  {value}")

    # -- describe -------------------------------------------------------------

    def _cmd_describe(self, argv: list[str]) -> None:
        parser = self._parser("describe")
        parser.add_argument("model", help="model token")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv)

        view = self._resolve_view(opts.model)
        model = view.model
        write_fields = self._writable_fields(view)
        info = {
            "model": self._canonical_token(model),
            "label": model._meta.label,
            "verbose_name": str(model._meta.verbose_name),
            "url_base": view._get_url_base(),
            "explorer_synthesized": self._is_explorer(view),
            "staff_only": self._is_staff_gated(view),
            "api": bool(getattr(view, "enable_api", False)),
            "mcp": bool(getattr(view, "enable_mcp", False)),
            "search": bool(getattr(view, "enable_search", False)),
            "webhooks": bool(getattr(view, "enable_webhooks", False)),
            "actions": [a.value for a in getattr(view, "actions", []) or []],
            "list_fields": list(view._get_list_fields()),
            "detail_fields": list(view._get_detail_fields()),
            "search_fields": list(view._resolve_search_fields()),
            "filter_fields": list(view._resolve_filter_fields()),
            # Fields sc new/set accept (the view's form) — a subset of model fields.
            "write_fields": write_fields,
            "fields": [
                {"name": f.name, "type": f.get_internal_type(), "null": bool(f.null),
                 "writable": f.name in write_fields}
                for f in model._meta.concrete_fields
            ],
        }
        if opts.json:
            self.stdout.write(json_dump(info))
            return

        self.stdout.write(f"{info['model']}  ({info['label']}) — {info['verbose_name']}")
        self.stdout.write(f"  url_base   : {info['url_base']}")
        badges = [b for b, on in (("api", info["api"]), ("mcp", info["mcp"]), ("search", info["search"]),
                                  ("webhooks", info["webhooks"]),
                                  ("staff-only", info["staff_only"]),
                                  ("explorer", info["explorer_synthesized"])) if on]
        self.stdout.write(f"  flags      : {', '.join(badges) or '(none)'}")
        self.stdout.write(f"  actions    : {', '.join(info['actions']) or '(none)'}")
        self.stdout.write(f"  list       : {', '.join(info['list_fields']) or '(none)'}")
        self.stdout.write(f"  search     : {', '.join(info['search_fields']) or '(none)'}")
        self.stdout.write(f"  filter     : {', '.join(info['filter_fields']) or '(none)'}")
        self.stdout.write(f"  writable   : {', '.join(info['write_fields']) or '(none — read-only)'}")
        self.stdout.write("  fields  (rw = accepted by new/set):")
        for f in info["fields"]:
            marker = "rw " if f["writable"] else "   "
            self.stdout.write(f"    {marker}{f['name']:<22} {f['type']}{' (null)' if f['null'] else ''}")

    # -- search ---------------------------------------------------------------

    def _cmd_search(self, argv: list[str]) -> None:
        parser = self._parser("search")
        parser.add_argument("query", help="text to search across all searchable models")
        parser.add_argument("--limit", type=int, default=10, help="max hits per model (default 10)")
        parser.add_argument("--user", help="scope results to this username's visibility")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv)

        try:
            from apps.search.registry import search_all
        except ImportError:
            raise CommandError("search is unavailable (apps.search is not installed)")

        actor = self._resolve_actor(opts.user)  # None → trusted (sees everything)
        hits = search_all(opts.query, limit_per_model=opts.limit, user=actor)
        if opts.json:
            self.stdout.write(json_dump([h.as_dict() for h in hits]))
            return
        if not hits:
            self.stdout.write("(no matches)")
            return
        rows = [[h.model_verbose, f"{h.rank:.3f}", (h.display or "")[:60]] for h in hits]
        self.stdout.write(table(rows, ["TYPE", "RANK", "RESULT"]))

    # -- write verbs ----------------------------------------------------------

    def _check_write_permission(self, view, actor, action: str) -> None:
        """Staff-gated models (StaffRequiredMixin) require a staff --user for writes,
        mirroring the MCP tools' requires_access='staff'. A view with
        ``model_permissions`` also needs the --user's ``action`` permission."""
        if self._is_staff_gated(view) and not (actor is not None and getattr(actor, "is_staff", False)):
            raise CommandError(
                f"{self._canonical_token(view.model)} is staff-only; pass --user <staff-username> to write"
            )
        refusal = view.off_page_refusal() if actor is not None else None
        if refusal:
            raise CommandError(refusal)
        missing = view.missing_permission(self._fake_request(actor)) if actor is not None else None
        if missing:
            raise CommandError(f"{actor.get_username()} lacks {missing}")
        if actor is not None and not view.has_model_permission(self._fake_request(actor), action):
            raise CommandError(f"{actor.get_username()} lacks the {action} permission on {view.model.__name__}")

    @staticmethod
    def _parse_field_assignments(tokens: list[str]) -> dict[str, str]:
        """Parse leftover ``--key=value`` / ``--key value`` / ``--flag`` tokens into a dict."""
        fields: dict[str, str] = {}
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if not tok.startswith("--"):
                raise CommandError(f"unexpected argument {tok!r}; use --field=value")
            body = tok[2:]
            if "=" in body:
                key, value = body.split("=", 1)
                fields[key] = value
                i += 1
            elif i + 1 < len(tokens) and not tokens[i + 1].startswith("--"):
                fields[body] = tokens[i + 1]
                i += 2
            else:
                fields[body] = "true"  # bare --flag → truthy
                i += 1
        return fields

    @staticmethod
    def _validate_write_fields(form_class, field_names) -> None:
        """Reject unknown ``--field`` keys before a write, so a typo (``--enalbed``)
        errors instead of silently no-op'ing. Mirrors --filter's key validation.
        Django field names use underscores — write ``--expected_status``, not
        ``--expected-status``."""
        valid = set(form_class.base_fields)
        unknown = set(field_names) - valid
        if unknown:
            raise CommandError(
                f"unknown field(s): {', '.join(sorted(unknown))}. "
                f"valid: {', '.join(sorted(valid)) or '(none)'}"
            )

    @staticmethod
    def _read_stdin_or_file(file_arg: Optional[str]) -> str:
        if file_arg:
            with open(file_arg, encoding="utf-8") as handle:
                return handle.read()
        return sys.stdin.read()

    @staticmethod
    def _form_class_for(view):
        form_class = view.form_class or (view._make_form_class() if hasattr(view, "_make_form_class") else None)
        if form_class is None:
            raise CommandError(f"{view.model._meta.label_lower} has no form (writes unsupported)")
        return form_class

    def _writable_fields(self, view) -> list[str]:
        """Field names sc new/set accept (the view's form) — [] for read-only views."""
        try:
            return list(self._form_class_for(view).base_fields)
        except Exception:
            return []

    def _fail_form(self, form, actor=None) -> None:
        lines = [f"{field}: {err}" for field, errs in form.errors.items() for err in errs]
        if actor is None and _accepts_user(type(form)):
            # A form that checks who is saving (an owned row such as a dashboards
            # metric, or choices scoped per user) has no one to check without
            # --user: say so rather than leave "Sign in to save this" to puzzle out.
            lines.append(
                "hint: this model's form checks who is saving (an owner, or choices scoped per user); "
                "pass --user <username> to act as that account"
            )
        raise CommandError("validation failed:\n  " + "\n  ".join(lines))

    def _emit_write(self, view, obj, *, as_json: bool, verb: str) -> None:
        if as_json:
            self.stdout.write(json_dump(serialize(obj, self._display_fields(view, view._get_detail_fields()))))
            return
        self.stdout.write(self.style.SUCCESS(f"{verb} {self._canonical_token(view.model)} #{obj.pk}"))

    def _cmd_new(self, argv: list[str]) -> None:
        parser = self._parser("new")
        parser.add_argument("model", help="model token")
        parser.add_argument("--stdin-field", help="read this field's value from stdin (or -f FILE)")
        parser.add_argument("-f", "--file", help="read the --stdin-field value from FILE")
        parser.add_argument("--user", help="act as this username (audit actor + staff gate)")
        parser.add_argument("--json", action="store_true")
        opts, extras = parser.parse_known_args(argv)

        view = self._resolve_view(opts.model)
        actor = self._resolve_actor(opts.user)
        self._check_write_permission(view, actor, "add")

        fields = self._parse_field_assignments(extras)
        if opts.stdin_field:
            fields[opts.stdin_field] = self._read_stdin_or_file(opts.file)

        form_class = self._form_class_for(view)
        self._validate_write_fields(form_class, fields)
        request = self._fake_request(actor)
        # Omitted fields fall back to model defaults (mirrors REST/MCP create) —
        # so e.g. a BooleanField(default=True) isn't silently created as False.
        # build_form passes --user to a form that takes ``user=`` (scoped
        # choices, the account rules), as REST and MCP do.
        form = build_form(form_class, merge_form_payload(form_class, fields, fill_defaults=True), user=actor)
        if not form.is_valid():
            self._fail_form(form, actor)
        try:
            obj = form.save()
        except DjangoValidationError as exc:
            raise CommandError("validation failed:\n  " + "\n  ".join(exc.messages))
        view.on_form_valid(request, form, obj, is_create=True)
        log_write(actor, obj, ADDITION, "CLI")
        self._emit_write(view, obj, as_json=opts.json, verb="created")

    def _cmd_set(self, argv: list[str]) -> None:
        parser = self._parser("set")
        parser.add_argument("model", help="model token")
        parser.add_argument("pk", help="primary key")
        parser.add_argument("--stdin-field", help="read this field's value from stdin (or -f FILE)")
        parser.add_argument("-f", "--file", help="read the --stdin-field value from FILE")
        parser.add_argument("--user", help="act as this username (audit actor + staff gate)")
        parser.add_argument("--if-version", help="update only if the row is still at this row_version (sc get)")
        parser.add_argument("--json", action="store_true")
        opts, extras = parser.parse_known_args(argv)

        view = self._resolve_view(opts.model)
        actor = self._resolve_actor(opts.user)
        self._check_write_permission(view, actor, "change")
        request = self._fake_request(actor)

        obj = self._fetch(view, actor, request, opts.pk)
        if not view.can_update(obj, request):
            raise CommandError("update not permitted")

        fields = self._parse_field_assignments(extras)
        if opts.stdin_field:
            fields[opts.stdin_field] = self._read_stdin_or_file(opts.file)
        if not fields:
            raise CommandError("nothing to update; pass --field=value")

        form_class = self._form_class_for(view)
        self._validate_write_fields(form_class, fields)

        from django.db import transaction

        with transaction.atomic():
            self._check_version(obj, opts.if_version)
            obj = self._update(view, obj, form_class, fields, actor, request)
        self._emit_write(view, obj, as_json=opts.json, verb="updated")

    def _check_version(self, obj: Model, expected: str | None) -> None:
        """Refuse when ``--if-version`` was given and the row moved on (inside
        the write's transaction, with the row locked)."""
        try:
            row_versions.check(obj, expected or None)
        except row_versions.VersionMismatch as exc:
            raise CommandError(str(exc)) from exc

    def _update(self, view, obj, form_class, fields, actor, request):
        # PATCH-merge: existing values overlaid with incoming (mirrors the REST/MCP
        # path). Native values — a populated JSONField round-trips unchanged.
        merged = merge_form_payload(
            form_class,
            fields,
            instance=obj,
            instance_fields=view.fields or view._get_detail_fields(),
        )

        form = build_form(form_class, merged, instance=obj, user=actor)
        if not form.is_valid():
            self._fail_form(form, actor)
        try:
            obj = form.save()
        except DjangoValidationError as exc:
            raise CommandError("validation failed:\n  " + "\n  ".join(exc.messages))
        view.on_form_valid(request, form, obj, is_create=False)
        log_write(actor, obj, CHANGE, "CLI")
        return obj

    def _cmd_rm(self, argv: list[str]) -> None:
        parser = self._parser("rm")
        parser.add_argument("model", help="model token")
        parser.add_argument("pk", help="primary key")
        parser.add_argument("--force", action="store_true", help="required — there is no undo")
        parser.add_argument("--user", help="act as this username (audit actor + staff gate)")
        parser.add_argument("--if-version", help="delete only if the row is still at this row_version (sc get)")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv)

        view = self._resolve_view(opts.model)
        actor = self._resolve_actor(opts.user)
        self._check_write_permission(view, actor, "delete")
        request = self._fake_request(actor)

        obj = self._fetch(view, actor, request, opts.pk)
        if not view.can_delete(obj, request):
            raise CommandError("delete not permitted")
        if actor is not None:
            try:
                view.check_cascade_permission(obj, request)
            except PermissionDenied as exc:
                raise CommandError(str(exc)) from exc
        if not opts.force:
            raise CommandError(
                f"refusing to delete {self._canonical_token(view.model)} #{obj.pk} without --force"
            )
        label = str(obj)
        from django.db import transaction

        with transaction.atomic():
            self._check_version(obj, opts.if_version)
            log_write(actor, obj, DELETION, "CLI")  # before delete — obj.pk still set
            obj.delete()
        if opts.json:
            self.stdout.write(json_dump({"deleted": True, "pk": opts.pk}))
            return
        self.stdout.write(self.style.SUCCESS(f"deleted {self._canonical_token(view.model)} #{opts.pk} ({label})"))

    def _fetch(self, view, actor, request, pk):
        """Fetch one object (scoped as ``actor`` when given), with clean errors."""
        try:
            obj = self._scoped_qs(view, actor, request, check_view=False).filter(pk=pk).first()
        except (ValueError, TypeError):
            raise CommandError(f"invalid id {pk!r} for {self._canonical_token(view.model)}")
        if obj is None:
            raise CommandError(f"{self._canonical_token(view.model)} {pk!r} not found")
        return obj

    # -- operational verbs (thin fronts over management commands) --------------

    def _run(self, command: str, args: list[str]) -> None:
        """Dispatch to an existing management command, routing its output to ours."""
        call_command(command, *args, stdout=self.stdout, stderr=self.stderr)

    def _cmd_doctor(self, argv: list[str]) -> None:
        """sc doctor [api|mcp|search|webhook|migrations|all] [--json …] — health-check the framework surfaces."""
        rest = list(argv)
        which = "all"
        if rest and not rest[0].startswith("-"):
            which = rest.pop(0)
        mapping = {
            "api": "api_doctor",
            "mcp": "mcp_doctor",
            "search": "search_doctor",
            "webhook": "webhook_doctor",
            # Not in "all": it reads the migration plan, not a surface's health.
            "migrations": "migration_doctor",
        }
        if which == "all":
            targets = ["api_doctor", "mcp_doctor", "search_doctor", "webhook_doctor"]
        elif which in mapping:
            targets = [mapping[which]]
        else:
            raise CommandError(f"unknown doctor {which!r}; use api | mcp | search | webhook | migrations | all")
        for cmd in targets:
            if len(targets) > 1:
                self.stdout.write(self.style.MIGRATE_HEADING(f"\n=== {cmd} ==="))
            self._run(cmd, rest)

    def _cmd_backup(self, argv: list[str]) -> None:
        """sc backup [--flags] — SQLite database backup (backup_db)."""
        self._run("backup_db", list(argv))

    def _cmd_status(self, argv: list[str]) -> None:
        """sc status [check|maintenance …] — run monitors, or manage maintenance windows."""
        rest = list(argv)
        sub = rest.pop(0) if rest and not rest[0].startswith("-") else "check"
        if sub == "check":
            self._run("heartbeat", rest)
        elif sub == "maintenance":
            self._run("maintenance", rest)
        else:
            raise CommandError(f"unknown status verb {sub!r}; use check | maintenance")

    def _cmd_index(self, argv: list[str]) -> None:
        """sc index [rebuild|sync …] — rebuild the search index, or sync the help index."""
        rest = list(argv)
        sub = rest.pop(0) if rest and not rest[0].startswith("-") else None
        if sub == "rebuild":
            self._run("rebuild_search_index", rest)
        elif sub == "sync":
            self._run("sync_help_index", rest)
        else:
            raise CommandError("usage: sc index rebuild [model|--all] | sync")

    def _cmd_webhook(self, argv: list[str]) -> None:
        """sc webhook status|list|test|replay|deliveries|tick — webhook operations.

        Fronts the `webhook` management command. Endpoint/receiver CRUD uses the
        generic verbs (`sc ls/new/set/rm webhook`); this covers the ops verbs.
        """
        self._run("webhook", list(argv))

    def _cmd_access(self, argv: list[str]) -> None:
        """sc access explain|check|grant|revoke|groups|findings — who may do what.

        Fronts the `access` management command: the same membership service
        and audit trail as the Access pages, REST and the approved MCP request.
        """
        self._run("access", list(argv))

    def _cmd_token(self, argv: list[str]) -> None:
        """sc token create|list|revoke|limit — API token operations."""
        rest = list(argv)
        sub = rest.pop(0) if rest else None
        if sub == "create":
            self._run("create_api_token", rest)
        elif sub == "list":
            self._token_list(rest)
        elif sub == "revoke":
            self._token_revoke(rest)
        elif sub == "limit":
            self._token_limit(rest)
        else:
            raise CommandError(
                "usage: sc token create <username> [--name --access-level] | list | revoke <prefix> "
                "| limit [<prefix> <n|site|none>] [--read N --write N --staff-multiplier N --on|--off|--reset]"
            )

    def _token_limit(self, argv: list[str]) -> None:
        """sc token limit — read or change the API rate limits (rate_limits.py).

        ``sc token limit`` prints the site's; ``--read/--write/--staff-multiplier``
        and ``--on/--off`` change them (as the Limits page does), ``--reset`` puts
        back the defaults from settings; ``sc token limit <prefix> <n|site|none>``
        sets one token's own limit (``site``: back to the site's; ``none``: no limit)."""
        from apps.smallstack import rate_limits
        from apps.smallstack.models import APIToken, RateLimitPolicy

        parser = self._parser("token limit")
        parser.add_argument("prefix", nargs="?", help="a token's prefix, to set its own limit")
        parser.add_argument("value", nargs="?", help="requests a minute, 'site' (the site's) or 'none' (no limit)")
        parser.add_argument("--read", type=int, help="the site's reads a minute (0: no limit)")
        parser.add_argument("--write", type=int, help="the site's writes a minute (0: no limit)")
        parser.add_argument("--staff-multiplier", type=int, help="staff tokens get this many times the limits")
        parser.add_argument("--on", action="store_true", help="turn the limits on")
        parser.add_argument("--off", action="store_true", help="turn every limit off")
        parser.add_argument("--reset", action="store_true", help="the site's limits back to the defaults from settings")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv)

        if opts.prefix:
            if opts.value is None:
                raise CommandError("usage: sc token limit <prefix> <n|site|none>")
            tokens = list(APIToken.objects.filter(prefix=opts.prefix, is_active=True))
            if not tokens:
                raise CommandError(f"no active token with prefix {opts.prefix!r}")
            word = opts.value.strip().lower()
            if word in ("site", "default"):
                value = None
            elif word in ("none", "unlimited"):
                value = 0
            elif word.isdigit():
                value = int(word)
            else:
                raise CommandError("the limit is a number of requests a minute, 'site' or 'none'")
            for token in tokens:
                token.rate_limit = value
                token.save(update_fields=["rate_limit"])
                log_write(None, token, CHANGE, "CLI")
            self.stdout.write(self.style.SUCCESS(f"{opts.prefix}: {rate_limits.describe(tokens[0])}"))
            return

        changing = opts.read is not None or opts.write is not None or opts.staff_multiplier is not None
        if opts.on and opts.off:
            raise CommandError("--on or --off, not both")
        if opts.reset:
            RateLimitPolicy.objects.all().delete()
        elif changing or opts.on or opts.off:
            limits = rate_limits.current()
            row = RateLimitPolicy.objects.order_by("pk").first() or RateLimitPolicy(
                enabled=limits.enabled,
                read_per_minute=limits.read_per_minute,
                write_per_minute=limits.write_per_minute,
                staff_multiplier=limits.staff_multiplier,
            )
            if opts.read is not None:
                row.read_per_minute = max(0, opts.read)
            if opts.write is not None:
                row.write_per_minute = max(0, opts.write)
            if opts.staff_multiplier is not None:
                row.staff_multiplier = max(1, opts.staff_multiplier)
            if opts.on or opts.off:
                row.enabled = bool(opts.on)
            row.save()
        rate_limits.invalidate()
        limits = rate_limits.current()
        data = {
            "enabled": limits.enabled,
            "read_per_minute": limits.read_per_minute,
            "write_per_minute": limits.write_per_minute,
            "staff_multiplier": limits.staff_multiplier,
            "source": limits.source,
        }
        if opts.json:
            self.stdout.write(json_dump(data))
            return
        state = "on" if limits.enabled else "off"
        where = "edited" if limits.source == "page" else "the defaults from settings"
        self.stdout.write(
            f"API rate limits {state} ({where}): {limits.read_per_minute or 'any'} reads, "
            f"{limits.write_per_minute or 'any'} writes a minute per token; staff ×{limits.staff_multiplier}"
        )

    def _token_list(self, argv: list[str]) -> None:
        from apps.smallstack.models import APIToken

        parser = self._parser("token list")
        parser.add_argument("--user", help="filter by username")
        parser.add_argument("--all", action="store_true", help="include revoked tokens")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv)

        qs = APIToken.objects.select_related("user").prefetch_related("groups").order_by("-created_at")
        if opts.user:
            qs = qs.filter(user__username=opts.user)
        if not opts.all:
            qs = qs.filter(is_active=True)
        rows_objs = list(qs)
        data = [
            {"prefix": t.prefix, "name": t.name, "access_level": t.access_level,
             "active": t.is_active, "user": t.user.username if t.user_id else None,
             "groups": sorted(g.name for g in t.groups.all()) if t.group_limited else None,
             "last_used_at": t.last_used_at}
            for t in rows_objs
        ]
        if opts.json:
            self.stdout.write(json_dump(data))
            return
        if not data:
            self.stdout.write("(no tokens)")
            return
        rows = [[str(d["prefix"]), str(d["name"]),
                 str(d["access_level"]) + ("" if d["groups"] is None else " (limited to groups)"),
                 "yes" if d["active"] else "no",
                 str(d["user"] or "-"), str(d["last_used_at"] or "-")] for d in data]
        self.stdout.write(table(rows, ["PREFIX", "NAME", "ACCESS", "ACTIVE", "USER", "LAST USED"]))

    def _token_revoke(self, argv: list[str]) -> None:
        from apps.smallstack.models import APIToken

        parser = self._parser("token revoke")
        parser.add_argument(
            "prefix",
            help=(
                "token prefix to revoke. A prefix starting with '-' (possible on "
                "tokens minted before prefixes were re-rolled) looks like an "
                "option flag to argparse — pass it after a '--' separator: "
                "sc token revoke -- -AbC1234"
            ),
        )
        # argparse's own error for a dash-leading prefix is "the following
        # arguments are required: prefix", which is true but useless — the
        # argument WAS supplied. Name the fix before it reaches argparse.
        if argv and argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--"):
            raise CommandError(
                f"{argv[0]!r} starts with '-', so argparse reads it as an option. "
                f"Pass it after a separator:\n\n    sc token revoke -- {argv[0]}\n"
            )
        opts = parser.parse_args(argv)
        # token.revoke() (not .update()) so each one is stamped and recorded
        # as a token_revoked access event.
        tokens = list(APIToken.objects.filter(prefix=opts.prefix, is_active=True))
        for token in tokens:
            token.revoke()
        if not tokens:
            raise CommandError(f"no active token with prefix {opts.prefix!r}")
        self.stdout.write(self.style.SUCCESS(f"revoked token {opts.prefix}"))

    def _cmd_commands(self, argv: list[str]) -> None:
        """sc commands — discover the framework's management commands, grouped by app."""
        from django.core.management import get_commands, load_command_class

        parser = self._parser("commands")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv)

        groups: dict[str, list[tuple[str, str]]] = {}
        for name, app in sorted(get_commands().items()):
            if not str(app).startswith("apps."):
                continue  # framework apps only (skip Django core + third-party)
            try:
                help_text = (load_command_class(app, name).help or "").strip().splitlines()
                help_line = help_text[0] if help_text else ""
            except Exception:
                help_line = ""
            groups.setdefault(str(app).split(".")[-1], []).append((name, help_line))

        if opts.json:
            self.stdout.write(json_dump(
                {app: [{"command": n, "help": h} for n, h in cmds] for app, cmds in groups.items()}
            ))
            return
        for app in sorted(groups):
            self.stdout.write(self.style.MIGRATE_HEADING(app))
            for name, help_line in groups[app]:
                self.stdout.write(f"  {name:<26} {help_line[:66]}")
