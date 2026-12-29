"""Search ignores accents on both engines: ``cafe`` finds ``Café`` (evaluation 56, P1-10).

SQLite's FTS5 ``unicode61`` tokenizer folds accents; Postgres' ``english``
configuration didn't, so ``cafe`` missed ``Café`` there only. The Postgres
backend now indexes and queries with ``smallstack_unaccent`` (``english`` with
the ``unaccent`` dictionary first), self-provisioned like its columns.

The search tests run through ``search_all`` (what the omnibar, ``/search/api/``
and the MCP search tools call) on whichever engine the suite runs on; the
provisioning tests need Postgres.
"""

from __future__ import annotations

import logging

import pytest
from django.contrib.auth import get_user_model
from django.db import connection

from apps.search.backends.base import IndexedView
from apps.search.registry import search_all

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def accented(db):
    admin = User.objects.create_superuser("p110-admin", "p110@example.test", "pw")
    person = User.objects.create_user(
        "p110_person", email="jean.p110@example.test", first_name="Jean-Paul", last_name="Café Ñandú"
    )
    if connection.vendor == "postgresql":  # the signal handler indexed it; rebuild to be sure
        from apps.search.backends import get_backend
        from apps.search.registry import _search_registry

        backend = get_backend()
        for view in _search_registry.values():
            if view.model is User:
                backend.rebuild(view)
    return admin, person


@pytest.mark.parametrize("query", ["cafe", "Café", "CAFE", "nandu", "Ñandú"])
def test_an_accent_never_decides_a_match(accented, query):
    admin, person = accented
    hits = [h for h in search_all(query, user=admin) if h.object_id == person.pk and "user" in h.model_label.lower()]
    assert hits, f"{query!r} didn't find {person.last_name!r} on {connection.vendor}"


# -- Postgres provisioning --------------------------------------------------------------------------

pg = pytest.mark.skipif(connection.vendor != "postgresql", reason="needs Postgres (TEST_DB=postgres)")


def _view():
    return IndexedView(
        view_cls=type("V", (), {}), model=User, fields=["username", "last_name"], display_field="username"
    )


@pg
def test_the_configuration_is_provisioned_and_used():
    from apps.search.backends.postgres_fts import UNACCENT_CONFIG, PostgresFTSBackend, provision_ts_config, ts_config

    backend = PostgresFTSBackend()
    assert backend.ensure_index(_view())
    assert provision_ts_config() is False  # exists already: no DDL the second time
    assert ts_config() == UNACCENT_CONFIG
    with connection.cursor() as cur:
        cur.execute(f"SELECT to_tsvector('{UNACCENT_CONFIG}', 'Café Ñandú')::text")
        assert cur.fetchone()[0] == "'cafe':1 'nandu':2"


@pg
def test_without_it_search_stays_up_on_english(monkeypatch, caplog):
    """A role that can't CREATE EXTENSION: a warning, english, and a usable transaction."""
    from apps.search.backends import postgres_fts as pf

    monkeypatch.setattr(pf, "UNACCENT_CONFIG", "p110_cannot_exist")
    real_cursor = connection.cursor

    class Refusing:
        def __init__(self):
            self._cur = real_cursor()

        def __enter__(self):
            self._inner = self._cur.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cur.__exit__(*exc)

        def execute(self, sql, params=None):
            if sql.startswith("CREATE EXTENSION"):
                self._inner.execute("SELECT * FROM p110_permission_denied_stand_in")  # fails like a refusal
            return self._inner.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(connection, "cursor", Refusing)
    pf._config_by_db.clear()
    with caplog.at_level(logging.WARNING, logger=pf.__name__):
        assert pf.provision_ts_config() is False
    monkeypatch.undo()
    pf._config_by_db.clear()
    assert any("accent-sensitive" in r.getMessage() for r in caplog.records)
    assert User.objects.count() >= 0  # the savepoint kept the transaction usable


@pg
def test_rows_indexed_before_still_match_an_accented_query():
    """A vector built with plain english (an install from before) matches 'café'
    through the english half of the query until it is re-indexed."""
    from apps.search.backends.postgres_fts import PostgresFTSBackend

    backend = PostgresFTSBackend()
    view = _view()
    backend.ensure_index(view)
    person = User.objects.create_user("p110_old", last_name="Café")
    with connection.cursor() as cur:
        cur.execute(
            f'UPDATE "{User._meta.db_table}" SET search_vector = to_tsvector(\'english\', %s) WHERE id = %s',
            ["p110_old Café", person.pk],
        )
    assert [h.object_id for h in backend.query(view, "café")] == [person.pk]
