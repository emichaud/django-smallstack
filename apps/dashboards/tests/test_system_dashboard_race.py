"""Concurrent first visits to /smallstack/ (main review G10-1).

``system_dashboard`` creates its row on first use. Two requests that both find
none both create it; the loser's save hit the unique ``system_key`` in the
model's own validation (``save()`` runs ``full_clean()``), a ValidationError,
not the IntegrityError it caught: a 500. The loser now reads the winner's row.
The race is made deterministic here: the row exists, but the first lookup is
told it doesn't, as it would be just before the other request's commit."""

from __future__ import annotations

import pytest

from apps.dashboards import boards
from apps.dashboards.models import Dashboard

pytestmark = pytest.mark.django_db


def test_the_loser_of_the_creation_race_gets_the_winners_row(monkeypatch):
    winner = boards.system_dashboard("race-home", name="Race home")
    real_filter = Dashboard.objects.filter
    missed = []

    def first_lookup_misses(*args, **kwargs):
        qs = real_filter(*args, **kwargs)
        if kwargs == {"system_key": "race-home"} and not missed:
            missed.append(True)
            return qs.none()  # "not there yet", as the other request commits it
        return qs

    monkeypatch.setattr(Dashboard.objects, "filter", first_lookup_misses)
    loser = boards.system_dashboard("race-home", name="Race home")
    assert missed and loser.pk == winner.pk
    assert Dashboard.objects.filter(system_key="race-home").count() == 1
