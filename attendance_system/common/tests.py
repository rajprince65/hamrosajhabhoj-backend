"""
Field-level checks for the abstract base models.

These use SimpleTestCase (no database) deliberately: UUIDModel,
TimeStampedModel and BaseModel are all abstract, so there's nothing to save
to a table yet. What we CAN and should verify now, before Phase 1 builds
Employee on top of these, is that the fields exist with the right options.
"""
import uuid

from django.test import SimpleTestCase

from attendance_system.common.models import BaseModel, TimeStampedModel, UUIDModel


class UUIDModelTests(SimpleTestCase):
    def test_id_is_uuid_primary_key_with_default_factory(self):
        field = UUIDModel._meta.get_field("id")
        self.assertTrue(field.primary_key)
        self.assertFalse(field.editable)
        self.assertEqual(field.default, uuid.uuid4)

    def test_is_abstract(self):
        self.assertTrue(UUIDModel._meta.abstract)


class TimeStampedModelTests(SimpleTestCase):
    def test_created_at_is_set_once_on_creation(self):
        field = TimeStampedModel._meta.get_field("created_at")
        self.assertTrue(field.auto_now_add)

    def test_updated_at_refreshes_on_every_save(self):
        field = TimeStampedModel._meta.get_field("updated_at")
        self.assertTrue(field.auto_now)

    def test_is_abstract(self):
        self.assertTrue(TimeStampedModel._meta.abstract)


class BaseModelTests(SimpleTestCase):
    def test_combines_uuid_pk_and_timestamps(self):
        field_names = {f.name for f in BaseModel._meta.get_fields()}
        self.assertEqual({"id", "created_at", "updated_at"}, field_names)

    def test_is_abstract(self):
        self.assertTrue(BaseModel._meta.abstract)