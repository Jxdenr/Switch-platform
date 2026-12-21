"""Who works at the portal's company, and what they say to Suppliers, Clients and each other.

Read-only input for the AI: the boss asks "what did Tamarind say about Nigeria?" and the answer comes
from here. For now it is only filled with clearly fake data on test copies (manage.py demo_workplace);
later it will be fed from shared mailboxes (rates@, billing@, noc@) or a Teams channel, never from
anyone's personal inbox.
"""
from django.conf import settings
from django.db import models

from core.tenancy import TenantOwned


class StaffMember(TenantOwned):
    DEPARTMENTS = [
        ("management", "Management"), ("sales", "Sales and account management"), ("sms", "SMS"),
        ("voice", "Voice and routing"), ("finance", "Finance and billing"), ("noc", "NOC (network operations)"),
    ]
    name = models.CharField(max_length=120)
    job_title = models.CharField(max_length=120, help_text="As they'd sign an email, e.g. Head of SMS.")
    department = models.CharField(max_length=12, choices=DEPARTMENTS)
    email = models.EmailField()
    reports_to = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="team")
    login = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="staff_member",
                                 help_text="Their portal login, if they have one (used for Account manager).")
    is_demo = models.BooleanField(default=False, help_text="Fake person made by demo_workplace on a test copy.")

    class Meta:
        ordering = ["department", "name"]
        constraints = [models.UniqueConstraint(fields=["tenant", "email"], name="workplace_staff_email_per_portal")]

    def __str__(self):
        return f"{self.name} ({self.job_title})"


class Correspondence(TenantOwned):
    EMAIL, TEAMS, WHATSAPP = "email", "teams", "whatsapp"
    CHANNELS = [(EMAIL, "Email"), (TEAMS, "Microsoft Teams"), (WHATSAPP, "WhatsApp Business")]
    IN, OUT, INTERNAL = "in", "out", "internal"
    DIRECTIONS = [(IN, "From outside to us"), (OUT, "From us to outside"), (INTERNAL, "Between our staff")]

    channel = models.CharField(max_length=10, choices=CHANNELS)
    mailbox = models.CharField(max_length=80, help_text="Where it was seen: a shared mailbox like rates@, "
                                                        "a Teams channel like #routing, or a WhatsApp Business number.")
    thread = models.CharField(max_length=200, help_text="Email subject or chat name; messages with the same "
                                                        "thread and mailbox belong together.")
    direction = models.CharField(max_length=8, choices=DIRECTIONS)
    sender_name = models.CharField(max_length=120)
    sender_address = models.CharField(max_length=200, blank=True)
    recipients = models.CharField(max_length=400, blank=True)
    staff = models.ForeignKey(StaffMember, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="messages", help_text="Our staff member who sent it, if one did.")
    account = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="correspondence", help_text="The Supplier or Client it's about.")
    company = models.CharField(max_length=120, blank=True,
                               help_text="The outside company, also when they aren't an account yet (a prospect).")
    sent_at = models.DateTimeField(db_index=True)
    body = models.TextField()
    is_demo = models.BooleanField(default=False)

    class Meta:
        ordering = ["-sent_at"]
        verbose_name_plural = "correspondence"

    def __str__(self):
        return f"{self.get_channel_display()} {self.mailbox}: {self.thread}"
