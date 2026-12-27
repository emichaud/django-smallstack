"""The groups blog ships: one per job, for people and for the API tokens
limited to them (see apps/access and apps/smallstack/token_groups.py)."""

from apps.access.registry import register_group

register_group(
    "Blog writer",
    description="Drafts blog posts; publishes nothing.",
    permissions=[
        "smallstack_blog.view_blog",
        "smallstack_blog.view_tag",
        "smallstack_blog.view_post",
        "smallstack_blog.add_post",
    ],
    app_label="smallstack_blog",
)

register_group(
    "Blog publisher",
    description="Writes, edits, publishes and unpublishes blog posts.",
    permissions=[
        "smallstack_blog.view_blog",
        "smallstack_blog.view_tag",
        "smallstack_blog.view_post",
        "smallstack_blog.add_post",
        "smallstack_blog.change_post",
    ],
    app_label="smallstack_blog",
)
