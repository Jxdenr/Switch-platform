"""One batch import: the file someone uploaded, how its columns were matched, and the check report.

The rows are kept only until the import runs (they can hold SMPP passwords); after that only the
report stays, as a record of what was brought in.
"""
from django.conf import settings
from django.db import models

from core.tenancy import TenantOwned


class ImportBatch(TenantOwned):
    CHECKED, IMPORTED = "checked", "imported"
    STATUSES = [(CHECKED, "Checked, not imported yet"), (IMPORTED, "Imported")]
    SKIP, UPDATE = "skip", "update"
    OFF, AS_FILE = "off", "file"

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    filename = models.CharField(max_length=200)
    # [{name, kind, headers, rows, mapping, ai}]
    sheets = models.JSONField(default=list, blank=True)
    existing = models.CharField(max_length=6, default=SKIP)
    connections = models.CharField(max_length=4, default=OFF)
    report = models.JSONField(default=dict, blank=True)
    ai_note = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=8, choices=STATUSES, default=CHECKED)
    imported_at = models.DateTimeField(null=True, blank=True)
    # Set when it was prepared in the portal's Ask anything chat, so the chat can show Confirm and Cancel.
    conversation = models.ForeignKey("assistant.Conversation", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="imports")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.filename

    @property
    def row_count(self):
        return sum(len(s.get("rows", [])) for s in self.sheets)
