"""The reports table reads each report's periods as its column headings
("This month so far, Last month"), not the stored keys (["mtd", "pmtd"]), and a
report with none as its one All-time column; the cell's tooltip says the same."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.django_db


def test_the_reports_table_words_its_periods(client):
    from django.contrib.auth import get_user_model

    from apps.dashboards.models import Report

    client.force_login(get_user_model().objects.create_user("rp-periods", password="x", is_staff=True))
    Report(name="Monthly", slug="rp-monthly", items=[], periods=["mtd", "pmtd", "ytd"]).save()
    Report(name="Plain", slug="rp-plain", items=[], periods=[]).save()
    html = client.get("/smallstack/dashboards/reports/?display=table").content.decode()
    assert '<td title="This month so far, Last month, This year so far">' in html
    assert "This month so far, Last month, This year so far" in html and '["mtd"' not in html
    plain = html.split("rp-plain", 1)[1].split("</tr>", 1)[0]
    assert "All time" in plain and "[]" not in plain  # no periods: the one All-time column
