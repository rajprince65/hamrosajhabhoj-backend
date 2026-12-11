from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Custom user model for the restaurant management system.

    is_platform_superuser marks SaaS-level admins who can see and manage every
    restaurant.  Regular restaurant staff only get access through a
    RestaurantMembership row — they never hold is_superuser=True in Django's
    built-in sense.
    """

    email = models.EmailField(unique=True)

    # True only for SaaS-platform operators (can access all restaurants).
    is_platform_superuser = models.BooleanField(
        default=False,
        help_text="Designates whether this user is a SaaS platform superuser "
                  "who can manage all restaurants.",
    )

    # Legacy single-tenant FK kept for backwards-compat during migration.
    # New code must use RestaurantMembership instead.  Will be removed once
    # all views have been migrated.
    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        related_name="staff",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )

    class Meta:
        app_label = "accounts"


class Permission(models.Model):
    """A named capability that can be granted to a Role.

    These are platform-wide capability definitions (orders.create, etc.).
    Seeded once via the ``seed_rbac`` management command — restaurant admins
    can assign them to roles but cannot invent new global ones.
    """

    code = models.CharField(
        max_length=100,
        unique=True,
        help_text="Dot-namespaced identifier, e.g. 'orders.create'.",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} — {self.name}" if self.name else self.code


class Role(models.Model):
    """A named collection of permissions, scoped to one restaurant.

    ``restaurant=NULL`` is reserved for the platform-level Super User role.
    Every regular restaurant role must point at exactly one Restaurant.

    ``is_system_role=True`` marks roles that are auto-created by the platform
    (e.g. "Restaurant Admin") and should not be deleted through the UI.
    """

    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        on_delete=models.CASCADE,
        related_name="roles",
        null=True,
        blank=True,
        help_text="NULL for platform-level roles (Super User).",
    )
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    is_system_role = models.BooleanField(
        default=False,
        help_text="System roles are created by the platform and cannot be deleted.",
    )
    permissions = models.ManyToManyField(
        Permission,
        through="RolePermission",
        related_name="roles",
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # A restaurant can have only one role with a given name.
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "name"],
                name="unique_role_name_per_restaurant",
            )
        ]
        ordering = ["name"]

    def __str__(self):
        if self.restaurant:
            return f"{self.name} ({self.restaurant.name})"
        return f"{self.name} (Platform)"


class RolePermission(models.Model):
    """Through-model linking Role → Permission (allows future extra fields)."""

    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="role_permissions")
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, related_name="role_permissions")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["role", "permission"],
                name="unique_role_permission",
            )
        ]

    def __str__(self):
        return f"{self.role} → {self.permission}"


class RestaurantMembership(models.Model):
    """Associates a User with a Restaurant under a specific Role.

    This is the central tenant-isolation record: every permission check
    goes through this table.  A user can belong to multiple restaurants
    (one membership per restaurant) — the primary active restaurant is
    resolved by ``get_restaurant_for_user()`` in ``accounts.services.rbac``.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="restaurant_memberships",
    )
    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.ForeignKey(
        Role,
        on_delete=models.PROTECT,
        related_name="memberships",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "restaurant"],
                name="unique_user_restaurant_membership",
            )
        ]

    def __str__(self):
        return f"{self.user.email} @ {self.restaurant.name} [{self.role.name}]"