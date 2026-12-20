"""Keep the existing workspace usable while the additive migration rolls out."""

from django.db import connection

from .models import Inspection, InspectionPhoto, VacateNotice


def inspections_ready():
    # Cache success on this connection only. Retry on the next request if the
    # release job has not finished yet. Never cache an uncommitted DDL change.
    if getattr(connection, "_inspections_ready", False):
        return True
    required = {m._meta.db_table for m in (Inspection, InspectionPhoto, VacateNotice)}
    ready = required.issubset(connection.introspection.table_names())
    if ready and not connection.in_atomic_block:
        connection._inspections_ready = True
    return ready
