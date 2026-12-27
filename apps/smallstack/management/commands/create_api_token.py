"""Management command to create API tokens for REST API authentication."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from apps.smallstack.models import APIToken

User = get_user_model()


class Command(BaseCommand):
    help = "Create an API token for a user"

    def add_arguments(self, parser):
        parser.add_argument("username", help="Username to create the token for")
        parser.add_argument("--name", default="CLI Token", help="Token name/label")
        parser.add_argument(
            "--access-level",
            choices=["auth", "staff", "readonly"],
            default="staff",
            help="Token access level (default: staff)",
        )
        parser.add_argument(
            "--group",
            action="append",
            dest="groups",
            metavar="NAME",
            help="Limit the token to what this group grants (repeat for several). "
            "The user must be in it, unless they are a superuser.",
        )

    def handle(self, *args, **options):
        try:
            user = User.objects.get(username=options["username"])
        except User.DoesNotExist:
            raise CommandError(f"User '{options['username']}' does not exist")

        groups = None
        if options["groups"] is not None:
            groups = list(Group.objects.filter(name__in=options["groups"]).order_by("name"))
            unknown = sorted(set(options["groups"]) - {g.name for g in groups})
            if unknown:
                raise CommandError(f"No such group: {', '.join(unknown)}")
        try:
            token, raw_key = APIToken.create_token(
                user=user,
                name=options["name"],
                access_level=options["access_level"],
                groups=groups,
            )
        except ValueError as exc:
            raise CommandError(str(exc))
        self.stdout.write(self.style.SUCCESS(f"Token created for {user.username}:"))
        self.stdout.write(f"  Access level: {token.access_level}")
        if groups is not None:
            self.stdout.write(f"  Limited to groups: {', '.join(g.name for g in groups)}")
        self.stdout.write(f"\n  {raw_key}\n")
        self.stdout.write("  # Add to your .env:")
        self.stdout.write(f"  SMALLSTACK_API_TOKEN={raw_key}\n")
        self.stdout.write(self.style.WARNING("Save this key — it cannot be retrieved later."))
