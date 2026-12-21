"""Bundled datasets for the scheduler: job definitions and their run history."""

from __future__ import annotations

from django.db.models import QuerySet

from apps.calendar import register_calendar
from apps.datasets.framework import framework_dataset

from .models import ScheduledJob, ScheduledJobRun


@framework_dataset(
    "smallstack_scheduled_jobs",
    label="Scheduled jobs",
    description=(
        "Every recurring job: its name and description, what it runs, its cadence, whether it is enabled, "
        "and its last/next run bookkeeping. Task kwargs are left out."
    ),
    columns=[
        "name",
        "description",
        "job_kind",
        "task_path",
        "queue_name",
        "schedule_type",
        "interval_spec",
        "cron_expression",
        "run_at",
        "timezone",
        "enabled",
        "source",
        "auto_retired",
        "next_run_at",
        "last_enqueued_at",
        "last_status",
        "total_runs",
        "created_at",
        "updated_at",
    ],
    # Free text (evaluation 55 T3-9): a "contains…" box and is-empty, never probed for choices.
    filterable=[
        "job_kind",
        "queue_name",
        "schedule_type",
        "enabled",
        "source",
        "auto_retired",
        "last_status",
        "next_run_at",
        "last_enqueued_at",
        "created_at",
        "name",
        "task_path",
        "description",
    ],
    free_text=["name", "task_path", "description"],
)
def scheduled_jobs() -> QuerySet[ScheduledJob]:
    return ScheduledJob.objects.all()


@framework_dataset(
    "smallstack_scheduled_job_runs",
    label="Scheduled job runs",
    description=(
        "One row per scheduled-job firing: the job, when it was due, when it was enqueued, its outcome and message."
    ),
    columns=["job", "status", "scheduled_for", "created_at", "message", "task_result_id"],
    # Free text (eval 49 T3-9): a "contains…" box and is-empty, never probed for choices.
    filterable=["job", "status", "scheduled_for", "created_at", "message"],
    free_text=["message"],
)
def scheduled_job_runs() -> QuerySet[ScheduledJobRun]:
    return ScheduledJobRun.objects.select_related("job")


# ---------------------------------------------------------------------------
# Calendar protocol
# ---------------------------------------------------------------------------

register_calendar(
    "smallstack_scheduled_jobs",
    start="next_run_at",
    title="name",
    subtitle="cadence_display",
    status="calendar_status",
    label="Upcoming scheduled jobs",
    description="Each enabled schedule on its next fire, tinted by the outcome of its last run.",
)

register_calendar(
    "smallstack_scheduled_job_runs",
    start="scheduled_for",
    title="job_name",
    subtitle="message",
    status="calendar_status",
    label="Scheduled job runs",
    description="Every firing on the day it was due, tinted by outcome.",
)
