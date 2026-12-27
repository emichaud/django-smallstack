"""Views for the Token Manager.

Self-service permissions:

- Authenticated user: lists / views / revokes their OWN tokens, mints
  readonly tokens for themselves.
- Staff: same as above, plus mints staff-level tokens. Seeing other
  accounts' tokens needs ``smallstack.view_apitoken``
  (``mixins.may_read_all_tokens``). Revoking someone else's token needs
  ``smallstack.change_apitoken``,
  and only a superuser revokes a superuser's (``mixins.revoke_refusal``).
- Superuser: same as staff, plus mints auth-level tokens.

The CRUDView's `get_list_queryset` enforces the row-level scoping; the
custom views (create / reveal / revoke / stats) enforce ownership via
the `is_owner_or_staff` helper.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import FormView, TemplateView

from apps.smallstack import token_groups
from apps.smallstack.crud import Action, CRUDView
from apps.smallstack.models import APIToken
from apps.smallstack.stat_lists import render_stat_list, stat_list_row

from .forms import REACH_GROUPS, TokenCreateForm, may_mint_for_others
from .mixins import is_owner_or_staff, may_read_all_tokens, may_revoke, revoke_refusal
from .stats import get_overview_stats, get_usage_stats

REVEAL_SESSION_KEY = "_tokenmgr_reveal_key"


# ---------------------------------------------------------------------------
# CRUDView for list + detail
# ---------------------------------------------------------------------------


class TokenCRUDView(CRUDView):
    model = APIToken
    actions = [Action.LIST, Action.DETAIL]
    # mixins is empty — we authenticate by hand in get_list_queryset / the
    # custom view classes so the LoginRequiredMixin can wrap everything
    # without forcing staff like the upstream package did.
    url_base = "tokens"
    namespace = "tokenmgr"
    list_fields = [
        "name",
        "prefix",
        "user",
        "token_type",
        "access_level",
        "is_active",
        "request_count",
        "last_used_at",
        "created_at",
    ]
    detail_fields = [
        "name",
        "description",
        "prefix",
        "user",
        "token_type",
        "access_level",
        "is_active",
        "expires_at",
        "revoked_at",
        "request_count",
        "last_used_at",
        "created_at",
    ]
    search_fields = ["name", "prefix"]
    filter_fields = ["is_active", "user", "token_type", "access_level"]

    # Opted into the unified search index by default. Same search_fields
    # already drive the list-page search box; opting in lights up the
    # global /smallstack/search/ page, the topbar omnibar, and an MCP
    # `search_api_tokens` tool Claude can call.
    enable_search = True
    search_display = "name"
    search_subtitle = "prefix"
    # Search hits follow the list: your own tokens, or every token with
    # view_apitoken. Applied to staff too (search otherwise lets staff past
    # a visibility callback).
    search_visibility_applies_to_staff = True

    @classmethod
    def search_visibility(cls, qs, user):
        return qs if may_read_all_tokens(user) else qs.filter(user=user)

    paginate_by = 20
    link_field = "name"

    # A token's request log belongs to the token: whoever may open this token
    # (its owner, or a reader of every token; check_object_permission) reads its
    # log here, though RequestLog's own view (Explorer's) is staff-only. Without
    # this, a related tab applies the child view's staff mixin (eval 48 G2-2).
    related_tabs_follow_parent = ["request_logs"]

    @classmethod
    def _get_template_names(cls, suffix):
        if suffix == "list":
            return ["tokenmgr/crud/apitoken_list.html"]
        if suffix == "list_content":
            # Toolbar HTMX (search / filter changes) returns just this
            # fragment — replaces #crud-list-content innerHTML without
            # re-rendering the page header, stat cards, or toolbar.
            return ["tokenmgr/crud/apitoken_list_content.html"]
        if suffix == "list_partial":
            # Fallback when an HTMX request doesn't target the list-
            # content div. Re-render the whole page block.
            return ["tokenmgr/crud/apitoken_list.html"]
        if suffix == "detail":
            return ["tokenmgr/crud/apitoken_detail.html"]
        return super()._get_template_names(suffix)

    @classmethod
    def get_detail_queryset(cls, qs, request):
        """Unscoped on purpose — ownership is enforced by ``check_object_permission``.

        The base defaults ``get_detail_queryset`` to ``get_list_queryset`` so a
        row hidden from the list isn't readable at its own URL. Inheriting it here
        would 404 your *own* revoked tokens, because ``get_list_queryset`` applies
        a list-only ``is_active=True`` default. So this view opts out of the
        queryset scoper and expresses ownership as authorization instead:
        :meth:`check_object_permission`, which the base applies to **every**
        single-object surface. tokenmgr deliberately tells a signed-in user "not
        yours" rather than "doesn't exist" — the pk space is small and sequential,
        so existence is not a secret worth hiding, while a clear 403 is a better
        answer.

        Historical note: this docstring used to claim "the ownership check
        already lives in ``get_object``". It lived in the ``get_object`` of one of
        the *five* generated single-object bases, so
        ``/smallstack/tokens/<pk>/related/request_logs/`` returned **200** with
        another user's token activity while the detail page beside it returned
        403. Any view that opts out of the read scoper needs a hook that covers
        all five; per-base ``get_object`` injection is not that hook.
        """
        return qs.select_related("user")

    @classmethod
    def check_object_permission(cls, obj, request):
        """A token is readable by its owner, or by an account holding
        ``smallstack.view_apitoken`` (``may_read_all_tokens``).

        Applied by the base to detail, edit, delete, field preview, related tabs,
        the REST detail/update/delete handlers and the generated MCP tools.
        """
        if not is_owner_or_staff(getattr(request, "user", None), obj):
            raise PermissionDenied

    @classmethod
    def get_list_queryset(cls, qs, request):
        """Filter to the requester's tokens unless they read every token
        (``may_read_all_tokens``: staff holding ``smallstack.view_apitoken``).

        Defaults to active-only on landings without an `is_active` query
        param. Explicit choices in the toolbar — `?is_active=` (empty,
        i.e. "All"), `?is_active=true`, `?is_active=false` — bypass the
        default and let `_apply_list_filters` handle the filter itself.
        """
        qs = qs.select_related("user")
        if not getattr(request, "user", None) or not request.user.is_authenticated:
            return qs.none()
        if not may_read_all_tokens(request.user):
            qs = qs.filter(user=request.user)
        # Hide revoked tokens by default. Users opt into them via the
        # Is Active dropdown ("All" or "No").
        if "is_active" not in request.GET:
            qs = qs.filter(is_active=True)
        return qs

    @classmethod
    def _make_view(cls, base_class):
        view_class = super()._make_view(base_class)
        from apps.smallstack.crud import _CRUDDetailBase, _CRUDListBase

        # Inject auth + per-view extras around the generated CRUDView class.
        original_dispatch = view_class.dispatch

        def dispatch(self, request, *args, **kwargs):
            if not request.user.is_authenticated:
                from django.contrib.auth.decorators import login_required

                return login_required(view_class.as_view())(request, *args, **kwargs)
            return original_dispatch(self, request, *args, **kwargs)

        view_class.dispatch = dispatch

        if base_class is _CRUDListBase:
            original_get_context = view_class.get_context_data

            def get_context_data(self, **kwargs):
                context = original_get_context(self, **kwargs)
                context["overview_stats"] = get_overview_stats(self.request.user)
                context["reads_all_tokens"] = may_read_all_tokens(self.request.user)
                # The Revoke button shows only where the POST would succeed.
                for token in context.get("object_list") or []:
                    token.can_revoke = may_revoke(self.request.user, token)
                # Mirror the queryset default: when is_active is absent
                # from the GET params, pre-select "Yes" in the dropdown
                # so the UI matches what the user is actually seeing.
                if "is_active" not in self.request.GET:
                    for f in context.get("toolbar_filters", []):
                        if f.get("name") == "is_active":
                            f["current_value"] = "true"
                            break
                return context

            view_class.get_context_data = get_context_data

        elif base_class is _CRUDDetailBase:
            original_get_context = view_class.get_context_data

            # Ownership is NOT re-enforced here any more — it lives in
            # check_object_permission, which the base applies to all five
            # single-object bases. Injecting it on this one base is what left
            # the related-tab route open.

            def get_context_data(self, **kwargs):
                context = original_get_context(self, **kwargs)
                context["token_stats"] = get_usage_stats(self.object, hours=24)
                context["can_revoke"] = may_revoke(self.request.user, self.object)
                context["selected_hours"] = 24
                if self.object.group_limited:
                    groups = list(self.object.groups.order_by("name"))
                    context["token_groups"] = groups
                    context["allowed"] = token_groups.describe(self.object.user, groups, self.object.access_level)
                from apps.smallstack import rate_limits

                context["rate_limit_text"] = rate_limits.describe(self.object)
                context["can_set_rate_limit"] = rate_limits.may_change(self.request.user)
                return context

            view_class.get_context_data = get_context_data

        return view_class


# ---------------------------------------------------------------------------
# Custom views
# ---------------------------------------------------------------------------


class TokenCreateView(LoginRequiredMixin, FormView):
    template_name = "tokenmgr/token_create.html"
    form_class = TokenCreateForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["request_user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        token, raw_key = APIToken.create_token(
            user=form.cleaned_data["user"],
            name=form.cleaned_data["name"],
            description=form.cleaned_data.get("description", ""),
            expires_at=form.cleaned_data.get("expires_at"),
            token_type="manual",
            access_level=form.cleaned_data["access_level"],
            groups=form.chosen_groups(),
        )
        # One-shot reveal — stashed in session so a refresh of the reveal
        # page can't re-expose the key.
        self.request.session[REVEAL_SESSION_KEY] = raw_key
        return redirect(reverse("tokenmgr:token-reveal", kwargs={"pk": token.pk}))


class TokenReachView(LoginRequiredMixin, View):
    """The mint form's preview: the permissions a token would hold with the
    owner, groups and access level chosen so far. Reads the form, saves nothing, and
    says only what submitting the same choice would (the form's own rules)."""

    http_method_names = ["post"]

    def post(self, request):
        form = TokenCreateForm(request.POST, request_user=request.user)
        form.is_valid()
        cleaned = form.cleaned_data
        owner, level = cleaned.get("user"), cleaned.get("access_level")
        context = {"limited": cleaned.get("reach") == REACH_GROUPS, "owner": owner, "access_level": level}
        problems = [e for name in ("user", "access_level", "groups", "reach") for e in form.errors.get(name, [])]
        if context["limited"] and not cleaned.get("groups") and "groups" in form.errors:
            context["nothing_chosen"] = not request.POST.getlist("groups")
        if context["limited"] and owner is not None and not problems:
            context["allowed"] = token_groups.describe(owner, cleaned["groups"], level)
        context["problem"] = problems[0] if problems else ""
        return render(request, "tokenmgr/includes/token_reach.html", context)


class TokenRevealView(LoginRequiredMixin, TemplateView):
    template_name = "tokenmgr/token_reveal.html"

    def get(self, request, pk):
        token = get_object_or_404(APIToken, pk=pk)
        # Whoever may mint for others is sent here for the token they just
        # minted, which they may not otherwise read; the key shown is only
        # ever the one in their own session.
        if not (is_owner_or_staff(request.user, token) or may_mint_for_others(request.user)):
            raise PermissionDenied
        raw_key = request.session.pop(REVEAL_SESSION_KEY, None)
        if not raw_key:
            messages.warning(
                request,
                "Token key is no longer available. The raw key is only shown once at creation.",
            )
            return redirect(reverse("tokenmgr:tokens-list"))
        return self.render_to_response(self.get_context_data(token=token, raw_key=raw_key))


class TokenRevokeView(LoginRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        token = get_object_or_404(APIToken.objects.select_related("user"), pk=pk)
        refusal = revoke_refusal(request.user, token)
        if refusal:
            raise PermissionDenied(refusal)
        if token.is_active:
            token.revoke()  # recorded as a token_revoked access event (apps.access.signals)
            messages.success(request, f'Token "{token.name}" has been revoked.')
        else:
            messages.info(request, f'Token "{token.name}" was already inactive.')
        return redirect(reverse("tokenmgr:tokens-list"))


class TokenRateLimitView(LoginRequiredMixin, View):
    """Set or clear a token's own rate limit (apps/smallstack/rate_limits.py).

    Blank puts it back on the site's limits; 0 means no limit. Needs the
    permission that changes the site's limits: a token's owner can't raise
    their own."""

    http_method_names = ["post"]

    def post(self, request, pk):
        from apps.smallstack import rate_limits
        from apps.smallstack.audit import CHANGE, log_write

        if not rate_limits.may_change(request.user):
            raise PermissionDenied(f"Setting a token's rate limit needs {rate_limits.CHANGE_PERMISSION}.")
        token = get_object_or_404(APIToken.objects.select_related("user"), pk=pk)
        raw = (request.POST.get("rate_limit") or "").strip()
        if raw == "":
            token.rate_limit = None
        elif raw.isdigit():
            token.rate_limit = int(raw)
        else:
            messages.error(request, "A rate limit is a whole number of requests a minute (0 for no limit), or blank.")
            return redirect(reverse("tokenmgr:tokens-detail", kwargs={"pk": token.pk}))
        token.save(update_fields=["rate_limit"])
        log_write(request.user, token, CHANGE, "web")
        messages.success(request, f'"{token.name}": {rate_limits.describe(token)}.')
        return redirect(reverse("tokenmgr:tokens-detail", kwargs={"pk": token.pk}))


class TokenStatsView(LoginRequiredMixin, TemplateView):
    template_name = "tokenmgr/includes/stats_cards.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        token = get_object_or_404(APIToken, pk=self.kwargs["pk"])
        if not is_owner_or_staff(self.request.user, token):
            raise PermissionDenied
        try:
            hours = int(self.request.GET.get("hours", 24))
        except (TypeError, ValueError):
            hours = 24
        hours = max(1, min(hours, 24 * 30))
        context["token"] = token
        context["stats"] = get_usage_stats(token, hours=hours)
        context["selected_hours"] = hours
        return context


def _token_list_row(token, meta):
    """A clickable token row for the stat modal: avatar · name · meta · chevron."""
    return stat_list_row(
        token.name,
        href=reverse("tokenmgr:tokens-detail", kwargs={"pk": token.pk}),
        avatar=True,
        meta=meta,
    )


@login_required
def token_stat_detail(request, stat_type: str) -> HttpResponse:
    """HTMX endpoint returning HTML for the token stat-card drill-down modals.

    Respects self-service scoping: callers without ``smallstack.view_apitoken``
    only ever see their own tokens (same rule as the overview counts).
    """
    user = request.user
    is_staff = may_read_all_tokens(user)
    qs = APIToken.objects.select_related("user").order_by("-created_at")
    if not is_staff:
        qs = qs.filter(user=user)

    def _meta(token) -> str:
        # Staff see the owner; an owner viewing their own tokens sees the
        # access level + key prefix instead (owner would be redundant).
        if is_staff and token.user:
            return str(token.user)
        return f"{token.access_level or 'staff'} · {token.prefix}…"

    rows: list = []
    empty_msg = "Nothing to show."

    if stat_type == "total":
        rows = [_token_list_row(t, _meta(t)) for t in qs]
        empty_msg = "No tokens yet."
    elif stat_type == "active":
        rows = [_token_list_row(t, _meta(t)) for t in qs.filter(is_active=True)]
        empty_msg = "No active tokens."
    elif stat_type == "revoked":
        rows = [_token_list_row(t, _meta(t)) for t in qs.filter(is_active=False)]
        empty_msg = "No revoked tokens."
    elif stat_type == "volume":
        empty_msg = "No API requests in the last 24 hours."
        try:
            from apps.activity.models import RequestLog

            cutoff = timezone.now() - timedelta(hours=24)
            counts = dict(
                RequestLog.objects.filter(api_token__in=qs, timestamp__gte=cutoff)
                .values_list("api_token")
                .annotate(c=Count("id"))
            )
            tokens_by_id = {t.pk: t for t in qs}
            rows = [
                stat_list_row(
                    tokens_by_id[tid].name,
                    href=reverse("tokenmgr:tokens-detail", kwargs={"pk": tid}),
                    avatar=True,
                    count=cnt,
                )
                for tid, cnt in sorted(counts.items(), key=lambda kv: -kv[1])
                if tid in tokens_by_id
            ]
        except Exception:  # noqa: BLE001 — activity app optional / any query failure → empty
            rows = []

    return render_stat_list(rows, empty=empty_msg)
