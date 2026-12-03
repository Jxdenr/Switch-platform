from django.db import models


class EmailLog(models.Model):
    """One row per email the platform tried to send, so a failure is never silent.

    Platform-level (not TenantOwned): only the master admin sees this list. It holds who an
    email went to and its subject, never the body or attachments.
    """

    INVOICE, INVITE, RESET, ALERT, TEST, OTHER = "invoice", "invite", "reset", "alert", "test", "other"
    KINDS = [(INVOICE, "Invoice / statement"), (INVITE, "Login invite"), (RESET, "Password reset"),
             (ALERT, "Alert"), (TEST, "Test email"), (OTHER, "Other")]
    SENT, FAILED, OFF = "sent", "failed", "off"
    STATUSES = [(SENT, "Sent"), (FAILED, "Failed"), (OFF, "Not sent: email is off")]

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    kind = models.CharField(max_length=10, choices=KINDS, default=OTHER)
    status = models.CharField(max_length=10, choices=STATUSES, db_index=True)
    to = models.CharField(max_length=300)
    subject = models.CharField(max_length=200)
    error = models.CharField(max_length=300, blank=True)
    tenant = models.ForeignKey("core.Tenant", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-at"]

    def __str__(self):
        return f"{self.get_kind_display()} to {self.to}: {self.status}"
