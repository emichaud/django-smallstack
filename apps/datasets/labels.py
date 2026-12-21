"""The fields a model's shown label (``str()``) is made of (T2-9, Z1-6).

A filter on a link to more than 100 rows finds a row by its name through
``Dataset.related_search``. For that to be a database query, and so reach every
row a viewer may pick, the search needs the fields the label is built from.
They're looked up, first match wins:

1. the dataset's ``@dataset(search_labels={"column": ["field", ...]})``;
2. the linked model's own ``label_fields`` class attribute (declare it once on a
   model and every dataset linking to it inherits it)::

       class Depot(models.Model):
           label_fields = ("name",)
           def __str__(self): return self.name

3. :data:`FRAMEWORK_LABEL_FIELDS`, for SmallStack's own models;
4. the user model, when it keeps Django's ``__str__`` (the username): its
   ``USERNAME_FIELD``.

None of this decides what can match: every row the query finds is checked
against its real label before it's returned, so a field that isn't in the label
narrows nothing it shouldn't and can't be searched by itself. Declare only the
fields the label is built from all the same: past ``RELATED_SCAN_MAX`` rows
that match a declared field but not the label, the answer's ``partial`` says the
search was cut short, which tells the typist that many rows hold the text in a
field they can't see (evaluation 49 Z1-6).
"""

from __future__ import annotations

from typing import Any, Optional

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser

#: SmallStack's own models that its shipped datasets link to.
FRAMEWORK_LABEL_FIELDS: dict[str, tuple[str, ...]] = {
    "accounts.User": ("username",),
    "smallstack_dashboards.Metric": ("name",),
    "smallstack.APIToken": ("name", "prefix", "user__username"),
    "smallstack_blog.Issue": ("subject",),
    "smallstack_blog.Blog": ("name",),
    "smallstack_runbook.Document": ("title",),
    "smallstack_runbook.Runbook": ("name",),
    "smallstack_runbook.Section": ("name",),
    "scheduler.ScheduledJob": ("name",),
    "webhooks.WebhookEndpoint": ("name",),
    "webhooks.WebhookReceiver": ("name",),
}


def label_fields_for(model: Any, declared: Optional[list[str] | tuple[str, ...]] = None) -> tuple[str, ...]:
    """The fields *model*'s label is made of, or ``()`` when nobody said."""
    if declared:
        return tuple(declared)
    own = getattr(model, "label_fields", None)
    if own:
        return tuple(own)
    known = FRAMEWORK_LABEL_FIELDS.get(model._meta.label)
    if known:
        return known
    user_model = get_user_model()
    if model is user_model and user_model.__str__ is AbstractBaseUser.__str__:
        return (user_model.USERNAME_FIELD,)
    return ()
