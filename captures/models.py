"""A packet capture (PCAP) of one bind, run from the portal to find whose side a fault is on."""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.tenancy import TenantOwned

KINDS = {
    # kind: (label, side, section that can capture it)
    "smpp-user": ("SMPP user (they bind to us)", "in", "customers"),
    "smsc": ("SMSC (we bind to the carrier)", "out", "customers"),
    "vendor-bind": ("Vendor bind (we bind to the vendor)", "out", "wholesale"),
    "client-smsc": ("Client SMSC (we bind to the client)", "out", "customers"),
}


class Capture(TenantOwned):
    QUEUED, RUNNING, DONE, FAILED, DELETED = "queued", "running", "done", "failed", "deleted"
    STATUSES = [(QUEUED, "Waiting to start"), (RUNNING, "Capturing"), (DONE, "Ready"),
                (FAILED, "Failed"), (DELETED, "File deleted")]

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    account = models.ForeignKey("crm.Account", on_delete=models.CASCADE, related_name="captures")
    kind = models.CharField(max_length=12, choices=[(k, v[0]) for k, v in KINDS.items()])
    bind_id = models.PositiveIntegerField()
    bind_label = models.CharField(max_length=200)
    seconds = models.PositiveIntegerField(default=120)
    hide_passwords = models.BooleanField(default=True)
    hide_text = models.BooleanField(default=True)
    status = models.CharField(max_length=8, choices=STATUSES, default=QUEUED)
    verdict = models.CharField(max_length=10, blank=True)
    headline = models.CharField(max_length=300, blank=True)
    facts = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=300, blank=True)
    packets = models.PositiveIntegerField(default=0)
    file_size = models.PositiveIntegerField(default=0)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    downloads = models.PositiveIntegerField(default=0)
    last_download_at = models.DateTimeField(null=True, blank=True)
    last_download_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Capture of {self.bind_label} at {self.created_at:%d %b %H:%M}"

    @property
    def side(self):
        return KINDS[self.kind][1]

    @property
    def section(self):
        return KINDS[self.kind][2]

    @property
    def active(self):
        return self.status in (self.QUEUED, self.RUNNING)

    @property
    def has_file(self):
        return self.status == self.DONE and self.expires_at and self.expires_at > timezone.now()

    @property
    def ends_at(self):
        return self.created_at + timezone.timedelta(seconds=self.seconds)
