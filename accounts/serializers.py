from django.contrib.auth import authenticate
from rest_framework import serializers
from rest_framework_simplejwt.tokens import RefreshToken

from .models import Permission, RestaurantMembership, Role, RolePermission, User
from accounts.services.rbac import (
    get_restaurant_for_user,
    get_user_permissions,
    is_admin_role,
    is_global_superuser,
)


# ─── Auth ────────────────────────────────────────────────────────────────────

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "is_staff",
            "is_superuser",
            "is_platform_superuser",
        ]


class EmailLoginSerializer(serializers.Serializer):
    """
    Authenticates with email + password and returns a JWT pair.

    The User model's USERNAME_FIELD stays 'username' (Django's default,
    left untouched so admin/createsuperuser keep working normally), but
    the frontend collects an email address, so this looks the user up
    by email first and then authenticates with their real username.
    """

    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        email = attrs["email"]
        password = attrs["password"]

        try:
            user_obj = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            raise serializers.ValidationError(
                {"non_field_errors": ["No account found with that email."]}
            )

        user = authenticate(username=user_obj.username, password=password)

        if user is None:
            raise serializers.ValidationError(
                {"non_field_errors": ["Incorrect email or password."]}
            )

        if not user.is_active:
            raise serializers.ValidationError(
                {"non_field_errors": ["This account is inactive."]}
            )

        restaurant = get_restaurant_for_user(user)

        # Staff whose restaurant (or own membership) has been switched off can't sign in.
        if restaurant is None and not is_global_superuser(user):
            memberships = RestaurantMembership.objects.filter(user=user)
            if memberships.exists():
                if not memberships.filter(restaurant__is_active=True).exists():
                    msg = "Your restaurant has been deactivated. Please contact the platform administrator."
                else:
                    msg = "Your access has been deactivated. Please contact your restaurant admin."
                raise serializers.ValidationError({"non_field_errors": [msg]})

        refresh = RefreshToken.for_user(user)

        return {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user": UserSerializer(user).data,
            "restaurant": {
                "id": restaurant.id,
                "name": restaurant.name,
                "slug": restaurant.slug,
            } if restaurant else None,
            "permissions": list(get_user_permissions(user, restaurant)) if restaurant else [],
        }


# ─── Permission ──────────────────────────────────────────────────────────────

class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ["id", "code", "name", "description"]
        read_only_fields = fields


# ─── Role ────────────────────────────────────────────────────────────────────

class RoleSerializer(serializers.ModelSerializer):
    permissions = PermissionSerializer(many=True, read_only=True)
    permission_ids = serializers.PrimaryKeyRelatedField(
        queryset=Permission.objects.all(),
        many=True,
        write_only=True,
        required=False,
    )
    permission_codes = serializers.ListField(
        child=serializers.CharField(),
        write_only=True,
        required=False,
    )

    class Meta:
        model = Role
        fields = [
            "id",
            "name",
            "description",
            "is_system_role",
            "permissions",
            "permission_ids",
            "permission_codes",
            "created_at",
        ]
        read_only_fields = ["id", "is_system_role", "created_at", "permissions"]

    def validate(self, attrs):
        perms = []
        if "permission_ids" in attrs:
            perms.extend(attrs.pop("permission_ids"))
        if "permission_codes" in attrs:
            codes = attrs.pop("permission_codes")
            found_perms = list(Permission.objects.filter(code__in=codes))
            found_codes = {p.code for p in found_perms}
            invalid_codes = set(codes) - found_codes
            if invalid_codes:
                raise serializers.ValidationError({
                    "permission_codes": f"Invalid permission code(s): {', '.join(sorted(invalid_codes))}"
                })
            perms.extend(found_perms)

        # Deduplicate while preserving order
        unique_perms = []
        seen = set()
        for p in perms:
            if p.id not in seen:
                seen.add(p.id)
                unique_perms.append(p)

        request = self.context.get("request")
        user = getattr(request, "user", None)
        is_super = user and (user.is_superuser or getattr(user, "is_platform_superuser", False))

        for p in unique_perms:
            if p.code.startswith("platform.") and not is_super:
                raise serializers.ValidationError({
                    "permissions": f"Platform-level permission '{p.code}' cannot be assigned to restaurant roles."
                })

        # A non-superuser can only hand out permissions they hold themselves, so a
        # restaurant admin restricted by the platform cannot re-grant the missing ones.
        # (Permissions the role already has may stay when editing; only additions are checked.)
        if not is_super and unique_perms:
            restaurant = getattr(request, "restaurant", None)
            if restaurant is None and user is not None and user.is_authenticated:
                restaurant = get_restaurant_for_user(user)
            held = set(get_user_permissions(user, restaurant)) if restaurant else set()
            if self.instance is not None:
                held |= {p.code for p in self.instance.permissions.all()}
            forbidden = sorted(p.code for p in unique_perms if p.code not in held)
            if forbidden:
                raise serializers.ValidationError({
                    "permission_codes": "You can't grant permissions you don't have: "
                                        + ", ".join(forbidden)
                })

        if "permission_ids" in self.initial_data or "permission_codes" in self.initial_data:
            attrs["_resolved_permissions"] = unique_perms

        return attrs

    def create(self, validated_data):
        resolved_perms = validated_data.pop("_resolved_permissions", [])
        role = Role.objects.create(**validated_data)
        for perm in resolved_perms:
            RolePermission.objects.get_or_create(role=role, permission=perm)
        return role

    def update(self, instance, validated_data):
        if instance.is_system_role:
            # Allow updating permissions on system roles, but not renaming them.
            validated_data.pop("name", None)

        has_perms = "_resolved_permissions" in validated_data
        resolved_perms = validated_data.pop("_resolved_permissions", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if has_perms and resolved_perms is not None:
            # Replace all permissions.
            instance.role_permissions.all().delete()
            for perm in resolved_perms:
                RolePermission.objects.get_or_create(role=instance, permission=perm)

        return instance


# ─── Membership ──────────────────────────────────────────────────────────────

class MembershipUserSerializer(serializers.ModelSerializer):
    """Minimal user info embedded inside a membership."""
    class Meta:
        model = User
        fields = ["id", "email", "first_name", "last_name", "is_active"]


class RestaurantMembershipSerializer(serializers.ModelSerializer):
    user = MembershipUserSerializer(read_only=True)
    role = RoleSerializer(read_only=True)
    # True when this member holds the system "Restaurant Admin" role. The frontend uses
    # it to lock these rows for restaurant-level users (only the platform admin may edit them).
    is_admin = serializers.SerializerMethodField()

    class Meta:
        model = RestaurantMembership
        fields = ["id", "user", "role", "is_admin", "is_active", "created_at"]
        read_only_fields = ["id", "created_at"]

    def get_is_admin(self, obj):
        return is_admin_role(obj.role)


# ─── User management (Restaurant Admin creates users) ─────────────────────────

class CreateRestaurantUserSerializer(serializers.Serializer):
    """Body for POST /api/restaurant/users/ — creates a user and a membership."""
    email = serializers.EmailField(required=True)
    first_name = serializers.CharField(max_length=150, required=True, allow_blank=False)
    last_name = serializers.CharField(max_length=150, required=True, allow_blank=False)
    password = serializers.CharField(write_only=True, min_length=8)
    role_id = serializers.PrimaryKeyRelatedField(queryset=Role.objects.all())

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value.lower()

    def validate_role_id(self, role):
        request = self.context.get("request")
        restaurant = getattr(request, "restaurant", None)
        if restaurant and role.restaurant_id and role.restaurant_id != restaurant.id:
            raise serializers.ValidationError(
                "This role does not belong to your restaurant."
            )
        if role.is_system_role:
            raise serializers.ValidationError("This role can't be assigned.")
        return role


class UpdateMembershipSerializer(serializers.Serializer):
    """Body for PATCH /api/restaurant/users/{id}/ — change role, active status,
    user personal info, or reset a staff user's password.

    Restaurant admins' own rows are blocked in the view, so this only ever edits regular staff.
    """
    email = serializers.EmailField(required=False)
    first_name = serializers.CharField(max_length=150, required=False)
    last_name = serializers.CharField(max_length=150, required=False)
    password = serializers.CharField(write_only=True, min_length=8, required=False)
    role_id = serializers.PrimaryKeyRelatedField(queryset=Role.objects.all(), required=False)
    is_active = serializers.BooleanField(required=False)

    def validate_role_id(self, role):
        request = self.context.get("request")
        restaurant = getattr(request, "restaurant", None)
        if restaurant and role.restaurant_id and role.restaurant_id != restaurant.id:
            raise serializers.ValidationError(
                "This role does not belong to your restaurant."
            )
        return role


class PlatformMemberUpdateSerializer(serializers.Serializer):
    """Body for PATCH /api/platform/restaurants/{id}/members/{membership_id}/ (superuser only).

    Lets the platform admin edit any member of a restaurant, restaurant admins included:
    name, email, password and active status.
    """
    email = serializers.EmailField(required=False)
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=False)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=False)
    password = serializers.CharField(write_only=True, min_length=8, required=False)
    is_active = serializers.BooleanField(required=False)


class PlatformRestaurantActiveSerializer(serializers.Serializer):
    """Body for POST /api/platform/restaurants/{id}/active/."""
    is_active = serializers.BooleanField()