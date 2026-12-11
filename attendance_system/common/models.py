"""
Abstract base models shared by every app in this package (employees,
attendance, leave, payroll).

Nothing in this file is a real database table on its own — everything here
is `abstract = True`, meaning it contributes fields to whichever concrete
model inherits it, but never gets its own migration or table. Phase 1
onward will build `Employee`, `AttendanceSession`, etc. on top of these.
"""
import uuid

from django.db import models


class UUIDModel(models.Model):
    """
    Swaps Django's default auto-incrementing integer primary key for a UUID.

    This matters specifically because this app is meant to be pip-installed
    into other Django projects (per your framework setup) rather than run
    as its own standalone project. Once these tables sit inside a host
    project's database next to the host's own models, UUID primary keys
    mean:
      - IDs are safe to expose in API responses/URLs without revealing
        row counts (an integer PK leaks "how many employees exist").
      - If data ever needs to be merged, exported, or migrated between
        two installations of this package, there's no risk of two
        different employees both being "id=7".
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    class Meta:
        abstract = True


class TimeStampedModel(models.Model):
    """Adds created/updated timestamps to any model that inherits it."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class BaseModel(UUIDModel, TimeStampedModel):
    """
    Convenience base combining a UUID primary key + timestamps.

    Use this for every concrete model in employees/attendance/leave/payroll
    unless there's a specific reason not to (e.g. a pure many-to-many
    through-table, which usually doesn't need its own timestamps).
    """

    class Meta:
        abstract = True


class Tenant(BaseModel):
    """Built-in tenant model for standalone use; hosts may configure their own."""

    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=160, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name
