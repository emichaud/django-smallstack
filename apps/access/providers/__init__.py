"""Claim readers for identity providers whose shape is fixed by the platform,
so every project would otherwise write the same lines. Each hands
:func:`apps.access.directory.sign_in_or_refuse` a subject and a roles list."""
