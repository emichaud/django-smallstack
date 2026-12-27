"""The groups dashboards ships: one per job, for people and for the API tokens
limited to them (see apps/access and apps/smallstack/token_groups.py)."""

from apps.access.registry import register_group

register_group(
    "Dashboard viewer",
    description="Reads dashboards, metrics, goal lists and reports (their data needs its own view permission).",
    permissions=[
        "smallstack_dashboards.view_dashboard",
        "smallstack_dashboards.view_component",
        "smallstack_dashboards.view_metric",
        "smallstack_dashboards.view_metricentry",
        "smallstack_dashboards.view_goallist",
        "smallstack_dashboards.view_report",
        "smallstack_dashboards.view_playlist",
    ],
    app_label="smallstack_dashboards",
)

register_group(
    "Dashboard builder",
    description="Builds dashboards, metrics, goal lists and reports; deletes none.",
    permissions=[
        "smallstack_dashboards.view_dashboard",
        "smallstack_dashboards.view_component",
        "smallstack_dashboards.view_metric",
        "smallstack_dashboards.view_metricentry",
        "smallstack_dashboards.view_goallist",
        "smallstack_dashboards.view_report",
        "smallstack_dashboards.view_playlist",
        "smallstack_dashboards.add_dashboard",
        "smallstack_dashboards.change_dashboard",
        "smallstack_dashboards.add_component",
        "smallstack_dashboards.change_component",
        "smallstack_dashboards.add_metric",
        "smallstack_dashboards.change_metric",
        "smallstack_dashboards.add_goallist",
        "smallstack_dashboards.change_goallist",
        "smallstack_dashboards.add_report",
        "smallstack_dashboards.change_report",
        "smallstack_dashboards.add_playlist",
        "smallstack_dashboards.change_playlist",
        "smallstack_dashboards.add_snapshot",
    ],
    app_label="smallstack_dashboards",
)

register_group(
    "Metric recorder",
    description="Records the values of hand-entered metrics.",
    permissions=[
        "smallstack_dashboards.view_metric",
        "smallstack_dashboards.view_metricentry",
        "smallstack_dashboards.add_metricentry",
        "smallstack_dashboards.change_metricentry",
    ],
    app_label="smallstack_dashboards",
)
