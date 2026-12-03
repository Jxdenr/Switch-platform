"""Email for test and local copies: everything is sent to EMAIL_REDIRECT_TO instead of its real
recipients, with the original addresses in the subject, so test runs never email a customer."""
from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend


class RedirectEmailBackend(EmailBackend):
    def send_messages(self, email_messages):
        for m in email_messages:
            was = ", ".join(m.to + m.cc + m.bcc)
            m.to, m.cc, m.bcc = [settings.EMAIL_REDIRECT_TO], [], []
            m.reply_to = []
            m.subject = f"[TEST for {was}] {m.subject}"
        return super().send_messages(email_messages)
