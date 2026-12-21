"""Fill a TEST portal with fake staff and a month of fake emails, Teams and WhatsApp messages."""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = ("Add 5 fake staff (with team logins nobody can sign in to) and a month of fake correspondence with "
            "Suppliers, Clients and a prospect, so the AI can be tried on a boss's questions. Test copies only. "
            "Run again to refresh the dates.")

    def add_arguments(self, parser):
        parser.add_argument("--portal", default="Test portal", help="Portal to fill (must exist).")

    def handle(self, *args, **opts):
        from core.environment import is_production
        from core.models import Tenant
        from core.tenancy import use_tenant
        from workplace.demo import fill
        if is_production():
            raise CommandError("This is the live copy: fake staff and messages are refused here.")
        tenant = Tenant.objects.filter(name=opts["portal"]).first()
        if tenant is None:
            raise CommandError(f'No portal called "{opts["portal"]}".')
        with use_tenant(tenant):
            people, messages = fill(tenant)
        self.stdout.write(f'Added {people} fake staff and {messages} fake messages to "{tenant}".')
