from django.apps import AppConfig


class CommonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "attendance_system.common"

    # Explicit, namespaced app_label. Without this, Django would default
    # the label to "common" — a name a host project (or another
    # pip-installed package) is quite likely to already use for its own
    # app, which Django will refuse to run with (app labels must be unique
    # per project). Every app in this package will get the same
    # "attendance_system_<name>" treatment in its own phase.
    label = "attendance_system_common"