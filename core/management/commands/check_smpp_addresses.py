from django.core.management.base import BaseCommand

from core.environment import is_production, smpp_host_problem
from crm.models import ClientSmsc
from wholesale.models import VendorBind


class Command(BaseCommand):
    help = "List SMPP hosts refused by this environment without connecting or changing binds."

    def handle(self, **options):
        if not is_production():
            self.stdout.write("The production SMPP host check is inactive on this copy.")
            return
        count = 0
        for model in (VendorBind, ClientSmsc):
            rows = model.unscoped.order_by("pk").values_list("pk", "host")
            for pk, host in rows.iterator():
                problem = smpp_host_problem(host)
                if problem:
                    count += 1
                    self.stdout.write(f"{model.__name__} #{pk} {host}: {problem}")
        self.stdout.write(f"Refused SMPP addresses: {count}")
