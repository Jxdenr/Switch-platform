"""Send one test email and say plainly whether it worked.

    manage.py send_test_email you@example.com
"""
from django.core.management.base import BaseCommand, CommandError

from emails import sender
from emails.models import EmailLog


class Command(BaseCommand):
    help = "Send a test email to check email sending works."

    def add_arguments(self, p):
        p.add_argument("to")

    def handle(self, *a, to, **o):
        st = sender.status()
        self.stdout.write(f"Provider: {st['provider_name']}  Server: {st['host'] or '-'}:{st['port']}  From: {st['from']}")
        for w in st["warnings"]:
            self.stdout.write(f"Warning: {w}")
        result = sender.send(EmailLog.TEST, "Test email from your switch platform", [to],
                             "This is a test email from your switch platform. If you can read this, sending works.\n")
        if not result.ok:
            raise CommandError(f"Not sent: {result.error}")
        self.stdout.write(f"Sent to {to}. Check the inbox (and spam).")
