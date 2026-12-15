"""One bill check: a file someone else sent (a bill, CDRs, or an old platform's records), how its
columns were read, and the comparison with our own records for the same period.

The file's rows are kept so the columns or settings can be changed and the check run again without
uploading it twice. Delete the check to remove them.
"""
from django.conf import settings
from django.db import models

from core.tenancy import TenantOwned


class Reconciliation(TenantOwned):
    BILL, MIGRATION = "bill", "migration"
    PURPOSES = [(BILL, "A bill or records from a company we work with"),
                (MIGRATION, "Records from our old platform")]
    SMS_IN, SMS_OUT, VOICE = "sms_in", "sms_out", "voice"
    TRAFFIC = [(SMS_IN, "SMS to our numbers"), (SMS_OUT, "Outbound SMS"), (VOICE, "Voice calls")]
    SUPPLIER, CLIENT = "supplier", "client"
    SIDES = [(SUPPLIER, "Traffic sent to us (supplier side)"), (CLIENT, "Traffic we passed on (client side)")]

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    filename = models.CharField(max_length=200)
    purpose = models.CharField(max_length=9, choices=PURPOSES, default=BILL)
    account = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                help_text="Blank = the whole portal (old platform records)")
    traffic = models.CharField(max_length=7, choices=TRAFFIC, default=SMS_IN)
    side = models.CharField(max_length=8, choices=SIDES, default=SUPPLIER)
    first_day = models.DateField()
    last_day = models.DateField()
    file_time_zone = models.CharField(max_length=64, default="UTC")
    tolerance = models.PositiveIntegerField(default=300, help_text="Seconds allowed between matching records")
    # [{name, headers, rows}] as read from the file; `sheet` is the one being compared.
    sheets = models.JSONField(default=list, blank=True)
    sheet = models.PositiveSmallIntegerField(default=0)
    mapping = models.JSONField(default=list, blank=True, help_text="Field key for each column, '' = not used")
    report = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.filename

    @property
    def current(self):
        return self.sheets[self.sheet] if self.sheet < len(self.sheets) else {"name": "", "headers": [], "rows": []}
