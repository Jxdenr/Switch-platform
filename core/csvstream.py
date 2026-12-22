"""CSV downloads that stream row by row.

A big export (a month of SMS or calls) can take longer than the web server waits for a page
(30 seconds), which ends in an error page and no file. Streaming sends the first bytes at once and
the rest as they're read, so a download of any size finishes.
"""
from core.csvsafe import csv_writer
import csv

from django.http import StreamingHttpResponse

from . import tenancy


class _Echo:
    def write(self, value):
        return value


def csv_download(filename, header, rows):
    """rows: an iterable of lists, read lazily while the file is sent."""
    portal = tenancy.current()  # the rows are read after the view returns: keep the same portal
    writer = csv_writer(_Echo())

    def lines():
        with tenancy.use_tenant(portal):
            yield writer.writerow(header)
            for row in rows:
                yield writer.writerow(row)

    resp = StreamingHttpResponse(lines(), content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp
