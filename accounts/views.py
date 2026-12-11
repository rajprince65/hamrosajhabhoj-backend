from django.contrib.auth.hashers import make_password
from django.db import transaction
from rest_framework import generics, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasRestaurantPermission, IsPlatformSuperUser, IsRestaurantAdmin
from accounts.services.rbac import (
    get_restaurant_for_user,
    get_user_permissions,
    is_admin_role,
    is_global_superuser,
)
from .models import Permission, RestaurantMembership, Role, RolePermission, User
from .serializers import (
    CreateRestaurantUserSerializer,
    EmailLoginSerializer,
    MembershipUserSerializer,
    PermissionSerializer,
    PlatformMemberUpdateSerializer,
    PlatformRestaurantActiveSerializer,
    RestaurantMembershipSerializer,
    RoleSerializer,
    UpdateMembershipSerializer,
    UserSerializer,
)


def _assignable_permission_codes(request, restaurant):
    """Codes the requester may hand out. None = unrestricted (superusers)."""
    user = request.user
    if is_global_superuser(user):
        return None
    return set(get_user_permissions(user, restaurant)) if restaurant else set()


def _unique_username(email: str) -> str:
    """Derive a username from the email's local part that doesn't collide.

    username is unique on AbstractUser, so admin@a.com and admin@b.com would
    otherwise both try to use "admin" and the second create would crash.
    """
    base = (email.split("@")[0] or "user")[:140]
    username, i = base, 1
    while User.objects.filter(username=username).exists():
        username = f"{base}_{i}"
        i += 1
    return username


def _admin_locked_response(request, membership):
    """Restaurant admins are managed by the platform admin only.

    Returns a 403 Response when a non-superuser tries to touch a member who holds the
    "Restaurant Admin" role (name, email, role or active status), otherwise None.
    """
    if is_global_superuser(request.user):
        return None
    if is_admin_role(membership.role):
        return Response(
            {"detail": "Restaurant admins can only be changed by the platform administrator."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


# ─── Auth ────────────────────────────────────────────────────────────────────

class LoginView(APIView):
    """POST {email, password} -> {access, refresh, user, restaurant, permissions}"""

    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = EmailLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(serializer.validated_data)


class MeView(generics.RetrieveAPIView):
    """GET with a valid access token -> the logged-in user's profile + permissions"""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        perms = list(get_user_permissions(request.user, restaurant)) if restaurant else []
        return Response({
            "user": UserSerializer(request.user).data,
            "restaurant": {
                "id": restaurant.id,
                "name": restaurant.name,
                "slug": restaurant.slug,
            } if restaurant else None,
            "permissions": perms,
        })


# ─── Restaurant: User Management ─────────────────────────────────────────────

class RestaurantUserViewSet(viewsets.ViewSet):
    """
    Manages users within the currently authenticated user's restaurant.

    GET    /api/restaurant/users/          -> list memberships
    POST   /api/restaurant/users/          -> create user + membership
    PATCH  /api/restaurant/users/{id}/     -> update role / active status
    DELETE /api/restaurant/users/{id}/     -> deactivate membership (soft)
    """

    def _get_restaurant(self, request):
        restaurant = getattr(request, "restaurant", None)
        if not restaurant:
            restaurant = get_restaurant_for_user(request.user)
        return restaurant

    def get_permissions(self):
        if self.action == "list":
            return [permissions.IsAuthenticated(), HasRestaurantPermission("users.view")()]
        if self.action == "create":
            return [permissions.IsAuthenticated(), HasRestaurantPermission("users.create")()]
        if self.action in ("partial_update", "update"):
            return [permissions.IsAuthenticated(), HasRestaurantPermission("users.update")()]
        if self.action == "destroy":
            return [permissions.IsAuthenticated(), HasRestaurantPermission("users.delete")()]
        return [permissions.IsAuthenticated()]

    def list(self, request):
        restaurant = self._get_restaurant(request)
        if not restaurant:
            return Response({"detail": "No restaurant context."}, status=400)

        memberships = (
            RestaurantMembership.objects
            .filter(restaurant=restaurant)
            .select_related("user", "role")
            .order_by("user__email")
        )
        return Response(RestaurantMembershipSerializer(memberships, many=True).data)

    def create(self, request):
        restaurant = self._get_restaurant(request)
        if not restaurant:
            return Response({"detail": "No restaurant context."}, status=400)

        serializer = CreateRestaurantUserSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        role = data["role_id"]

        # Ensure role belongs to this restaurant.
        if role.restaurant and role.restaurant_id != restaurant.id:
            return Response(
                {"detail": "Role does not belong to this restaurant."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Create the user.
        user = User.objects.create(
            username=_unique_username(data["email"]),  # login uses email
            email=data["email"],
            first_name=data.get("first_name", ""),
            last_name=data.get("last_name", ""),
            restaurant=restaurant,
            password=make_password(data["password"]),
        )
        membership = RestaurantMembership.objects.create(
            user=user,
            restaurant=restaurant,
            role=role,
        )
        return Response(
            RestaurantMembershipSerializer(membership).data,
            status=status.HTTP_201_CREATED,
        )

    def partial_update(self, request, pk=None):
        restaurant = self._get_restaurant(request)
        try:
            membership = RestaurantMembership.objects.select_related("role", "user").get(
                pk=pk, restaurant=restaurant
            )
        except RestaurantMembership.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

        blocked = _admin_locked_response(request, membership)
        if blocked:
            return blocked

        serializer = UpdateMembershipSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if "is_active" in data and not data["is_active"] and membership.user_id == request.user.id:
            return Response(
                {"is_active": "You can't deactivate your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = membership.user
        user_modified = False
        if "first_name" in data:
            user.first_name = data["first_name"]
            user_modified = True
        if "last_name" in data:
            user.last_name = data["last_name"]
            user_modified = True
        if "email" in data:
            new_email = data["email"].lower()
            if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
                return Response(
                    {"email": "A user with this email already exists."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            user.email = new_email
            user_modified = True
        if "password" in data:
            user.set_password(data["password"])
            user_modified = True
        if user_modified:
            user.save()

        if "role_id" in data:
            role = data["role_id"]
            if role.restaurant and role.restaurant_id != restaurant.id:
                return Response(
                    {"detail": "Role does not belong to this restaurant."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if role.is_system_role and role.id != membership.role_id:
                return Response(
                    {"role_id": "This role can't be assigned."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            membership.role = role
        if "is_active" in data:
            membership.is_active = data["is_active"]
        membership.save()

        return Response(RestaurantMembershipSerializer(membership).data)

    def destroy(self, request, pk=None):
        restaurant = self._get_restaurant(request)
        try:
            membership = RestaurantMembership.objects.select_related("role").get(
                pk=pk, restaurant=restaurant
            )
        except RestaurantMembership.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

        blocked = _admin_locked_response(request, membership)
        if blocked:
            return blocked
        if membership.user_id == request.user.id:
            return Response(
                {"detail": "You can't deactivate your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Soft-delete: deactivate instead of hard delete.
        membership.is_active = False
        membership.save()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ─── Restaurant: Role Management ─────────────────────────────────────────────

class RestaurantRoleViewSet(viewsets.ViewSet):
    """
    Manages roles within the current restaurant.

    GET    /api/restaurant/roles/          -> list roles
    POST   /api/restaurant/roles/          -> create role
    PATCH  /api/restaurant/roles/{id}/     -> update role / assign permissions
    DELETE /api/restaurant/roles/{id}/     -> delete role (non-system only)
    """

    def _get_restaurant(self, request):
        return getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)

    def get_permissions(self):
        if self.action == "list":
            return [permissions.IsAuthenticated(), HasRestaurantPermission("roles.view")()]
        if self.action == "create":
            return [permissions.IsAuthenticated(), HasRestaurantPermission("roles.create")()]
        if self.action in ("partial_update", "update", "set_permissions"):
            return [permissions.IsAuthenticated(), HasRestaurantPermission("roles.update")()]
        if self.action == "destroy":
            return [permissions.IsAuthenticated(), HasRestaurantPermission("roles.delete")()]
        return [permissions.IsAuthenticated()]

    def list(self, request):
        restaurant = self._get_restaurant(request)
        if not restaurant:
            return Response({"detail": "No restaurant context."}, status=400)
        roles = Role.objects.filter(restaurant=restaurant, is_system_role=False).prefetch_related("permissions")
        return Response(RoleSerializer(roles, many=True).data)

    def create(self, request):
        restaurant = self._get_restaurant(request)
        if not restaurant:
            return Response({"detail": "No restaurant context."}, status=400)

        serializer = RoleSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save(restaurant=restaurant)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, pk=None):
        restaurant = self._get_restaurant(request)
        try:
            role = Role.objects.get(pk=pk, restaurant=restaurant, is_system_role=False)
        except Role.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

        serializer = RoleSerializer(role, data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @action(detail=True, methods=["post", "put"], url_path="permissions")
    def set_permissions(self, request, pk=None):
        """
        POST/PUT /api/auth/restaurant/roles/{id}/permissions/
        Assign multiple permissions at once.
        Supports:
          1. {"permission_codes": ["orders.view", "orders.create", "inventory.view"]}
          2. {"permission_ids": [1, 2, 3]}
          3. {"add": ["orders.view"], "remove": ["orders.delete"]}
        """
        restaurant = self._get_restaurant(request)
        try:
            role = Role.objects.get(pk=pk, restaurant=restaurant, is_system_role=False)
        except Role.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

        data = request.data
        if "add" in data or "remove" in data:
            if hasattr(data, "getlist"):
                to_add = data.getlist("add")
                to_remove = data.getlist("remove")
            else:
                to_add = data.get("add", [])
                to_remove = data.get("remove", [])

            if isinstance(to_add, (str, int)):
                to_add = [to_add]
            if isinstance(to_remove, (str, int)):
                to_remove = [to_remove]

            def _resolve_perms(items):
                from django.db.models import Q
                if not items:
                    return Permission.objects.none()
                q = Q()
                strs = [x for x in items if isinstance(x, str)]
                ints = [x for x in items if isinstance(x, int)]
                if strs:
                    q |= Q(code__in=strs)
                if ints:
                    q |= Q(id__in=ints)
                return Permission.objects.filter(q) if q else Permission.objects.none()

            if to_add:
                add_perms = list(_resolve_perms(to_add))
                allowed = _assignable_permission_codes(request, restaurant)
                if allowed is not None:
                    forbidden = sorted(p.code for p in add_perms if p.code not in allowed)
                    if forbidden:
                        return Response(
                            {"permission_codes": "You can't grant permissions you don't have: "
                                                 + ", ".join(forbidden)},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                for perm in add_perms:
                    if not perm.code.startswith("platform.") or is_global_superuser(request.user):
                        RolePermission.objects.get_or_create(role=role, permission=perm)

            if to_remove:
                role.role_permissions.filter(permission__in=_resolve_perms(to_remove)).delete()

            # Re-fetch with fresh prefetch so serializer sees updated permissions
            fresh_role = Role.objects.prefetch_related("permissions").get(pk=role.pk)
            return Response(RoleSerializer(fresh_role).data)

        serializer = RoleSerializer(role, data=data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def destroy(self, request, pk=None):
        restaurant = self._get_restaurant(request)
        try:
            role = Role.objects.get(pk=pk, restaurant=restaurant, is_system_role=False)
        except Role.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

        if role.is_system_role:
            return Response(
                {"detail": "System roles cannot be deleted."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if role.memberships.filter(is_active=True).exists():
            return Response(
                {"detail": "Cannot delete a role that is assigned to active users."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        role.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ─── Restaurant: Available Permissions ───────────────────────────────────────

class RestaurantPermissionListView(APIView):
    """GET /api/restaurant/permissions/ — list all assignable permissions.
    Restaurant admins use this to populate the role-editor checkbox list.
    Returns only non-platform permissions (platform.* are not assignable
    within a restaurant context).
    """

    permission_classes = [permissions.IsAuthenticated, HasRestaurantPermission("roles.view")]

    def get(self, request):
        from accounts.services.rbac import PERMISSION_CODES
        existing_codes = set(Permission.objects.values_list("code", flat=True))
        missing = [(code, name) for code, name in PERMISSION_CODES if code not in existing_codes]
        if missing:
            Permission.objects.bulk_create(
                [Permission(code=code, name=name) for code, name in missing],
                ignore_conflicts=True,
            )

        perms = Permission.objects.exclude(code__startswith="platform.").order_by("code")
        # Restaurant admins only see (and can assign) permissions they hold themselves.
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        allowed = _assignable_permission_codes(request, restaurant)
        if allowed is not None:
            perms = perms.filter(code__in=allowed)
        return Response(PermissionSerializer(perms, many=True).data)


# ─── Platform: Restaurant Management ─────────────────────────────────────────

class PlatformRestaurantViewSet(viewsets.ViewSet):
    """
    Platform-level restaurant management (Super User only).

    GET    /api/platform/restaurants/               -> list all restaurants
    GET    /api/platform/restaurants/{id}/           -> retrieve one
    POST   /api/platform/restaurants/               -> create restaurant
    PATCH  /api/platform/restaurants/{id}/           -> update restaurant
    DELETE /api/platform/restaurants/{id}/           -> delete restaurant
    POST   /api/platform/restaurants/{id}/admin/    -> create restaurant admin
    POST   /api/platform/restaurants/{id}/active/   -> activate / deactivate the restaurant
    GET    /api/platform/restaurants/{id}/members/  -> admins + users of the restaurant
    PATCH  /api/platform/restaurants/{id}/members/{membership_id}/
                                                    -> edit name/email/password/active of a member
    GET/PUT /api/platform/restaurants/{id}/permissions/ -> read/replace the admin role's permissions
    """

    permission_classes = [permissions.IsAuthenticated, IsPlatformSuperUser]

    def list(self, request):
        from resturents.models import Restaurant
        from resturents.serializers import RestaurantSerializer
        restaurants = Restaurant.objects.prefetch_related("bank_qr_codes", "delivery_charges")
        return Response(RestaurantSerializer(restaurants, many=True).data)

    def retrieve(self, request, pk=None):
        from resturents.models import Restaurant
        from resturents.serializers import RestaurantSerializer
        from django.shortcuts import get_object_or_404
        restaurant = get_object_or_404(Restaurant, pk=pk)
        return Response(RestaurantSerializer(restaurant).data)

    def create(self, request):
        from resturents.serializers import RestaurantSerializer

        # Optional: custom feature set for this restaurant's admin role.
        # Omitted -> the default Restaurant Admin permissions are used.
        perms = None
        if request.data.get("permission_codes") is not None:
            perms, error = self._resolve_permission_codes(request.data.get("permission_codes"))
            if error:
                return error

        serializer = RestaurantSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            restaurant = serializer.save()
            self._seed_admin_role(restaurant, perms)
        return Response(RestaurantSerializer(restaurant).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, pk=None):
        from resturents.models import Restaurant
        from resturents.serializers import RestaurantSerializer
        from django.shortcuts import get_object_or_404
        restaurant = get_object_or_404(Restaurant, pk=pk)
        serializer = RestaurantSerializer(restaurant, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def destroy(self, request, pk=None):
        from resturents.models import Restaurant
        from django.shortcuts import get_object_or_404
        from django.db import IntegrityError
        from django.db.models.deletion import ProtectedError, RestrictedError

        restaurant = get_object_or_404(Restaurant, pk=pk)
        try:
            with transaction.atomic():
                # Order matters: several FKs here are PROTECT, and Django treats PROTECT as
                # blocking even when the row is being cascade-deleted in the same operation.
                #  1. Employee.user is PROTECT -> remove this restaurant's HR profiles
                #     (and their schedules) first.
                #  2. RestaurantMembership.role is PROTECT -> remove the memberships so the
                #     restaurant's roles can be deleted.
                #  3. Don't delete the people themselves: unlink the legacy user.restaurant
                #     FK (otherwise it cascades to the user rows, which Employee blocks, and
                #     could also delete someone who belongs to another restaurant), then
                #     deactivate accounts that now belong to no restaurant at all.
                from attendance_system.employees.models import Employee

                member_user_ids = list(
                    RestaurantMembership.objects.filter(restaurant=restaurant)
                    .values_list("user_id", flat=True)
                )
                Employee.objects.filter(tenant=restaurant).delete()
                RestaurantMembership.objects.filter(restaurant=restaurant).delete()
                User.objects.filter(restaurant=restaurant).update(restaurant=None)
                User.objects.filter(
                    id__in=member_user_ids,
                    is_platform_superuser=False,
                    restaurant_memberships__isnull=True,
                ).update(is_active=False)
                restaurant.delete()
        except (ProtectedError, RestrictedError) as exc:
            # Some other table points at this restaurant (or its roles/users) with
            # on_delete=PROTECT/RESTRICT. Say which one instead of returning a bare 500.
            blocking = getattr(exc, "protected_objects", None) or getattr(exc, "restricted_objects", None) or []
            names = sorted({obj._meta.verbose_name.title() for obj in blocking})
            return Response(
                {"detail": "This restaurant can't be deleted because it still has linked records"
                           + (f" ({', '.join(names)})" if names else "")
                           + ". Remove them first, or deactivate the restaurant instead."},
                status=status.HTTP_409_CONFLICT,
            )
        except IntegrityError as exc:
            return Response(
                {"detail": f"This restaurant can't be deleted because of linked records: {exc}"},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="admin")
    def create_admin(self, request, pk=None):
        """POST /api/platform/restaurants/{id}/admin/
        Body: {email, first_name, last_name, password}
        Creates a user and assigns them the restaurant's Restaurant Admin role
        (which carries whatever permissions were chosen for this restaurant).
        """
        from resturents.models import Restaurant
        from django.shortcuts import get_object_or_404

        restaurant = get_object_or_404(Restaurant, pk=pk)

        email = str(request.data.get("email") or "").strip().lower()
        password = request.data.get("password") or ""
        first_name = str(request.data.get("first_name") or "").strip()
        last_name = str(request.data.get("last_name") or "").strip()

        errors = {}
        if not email:
            errors["email"] = "This field is required."
        elif User.objects.filter(email__iexact=email).exists():
            errors["email"] = "A user with this email already exists."
        if len(password) < 8:
            errors["password"] = "Password must be at least 8 characters."
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        # All-or-nothing: never leave a user without a membership.
        with transaction.atomic():
            admin_role = Role.objects.filter(
                restaurant=restaurant,
                name="Restaurant Admin",
                is_system_role=True,
            ).first() or self._seed_admin_role(restaurant)

            user = User.objects.create(
                username=_unique_username(email),
                email=email,
                first_name=first_name,
                last_name=last_name,
                restaurant=restaurant,
                password=make_password(password),
            )
            membership = RestaurantMembership.objects.create(
                user=user,
                restaurant=restaurant,
                role=admin_role,
            )
        return Response(
            RestaurantMembershipSerializer(membership).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="active")
    def set_active(self, request, pk=None):
        """POST /api/platform/restaurants/{id}/active/   Body: {"is_active": true|false}

        Switches a whole restaurant on/off. While off, none of its members can sign in or
        use any permission (see accounts.services.rbac).
        """
        from resturents.models import Restaurant
        from resturents.serializers import RestaurantSerializer
        from django.shortcuts import get_object_or_404

        restaurant = get_object_or_404(Restaurant, pk=pk)
        serializer = PlatformRestaurantActiveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        restaurant.is_active = serializer.validated_data["is_active"]
        restaurant.save(update_fields=["is_active"])
        return Response(RestaurantSerializer(restaurant).data)

    @action(detail=True, methods=["get"], url_path="members")
    def members(self, request, pk=None):
        """GET /api/platform/restaurants/{id}/members/ -> every membership, admins first."""
        from resturents.models import Restaurant
        from django.shortcuts import get_object_or_404

        restaurant = get_object_or_404(Restaurant, pk=pk)
        memberships = (
            RestaurantMembership.objects
            .filter(restaurant=restaurant)
            .select_related("user", "role")
            .prefetch_related("role__permissions")
            .order_by("user__email")
        )
        data = RestaurantMembershipSerializer(memberships, many=True).data
        data = sorted(data, key=lambda m: not m["is_admin"])  # stable: admins first
        return Response(data)

    @action(detail=True, methods=["patch"], url_path=r"members/(?P<membership_id>[0-9]+)")
    def update_member(self, request, pk=None, membership_id=None):
        """PATCH /api/platform/restaurants/{id}/members/{membership_id}/

        Body (all optional): first_name, last_name, email, password, is_active.
        Works on any member, including restaurant admins (restaurant admins themselves
        can't edit each other or themselves). is_active only affects this membership,
        not the user's account in other restaurants.
        """
        from django.shortcuts import get_object_or_404

        membership = get_object_or_404(
            RestaurantMembership.objects.select_related("user", "role"),
            pk=membership_id,
            restaurant_id=pk,
        )
        serializer = PlatformMemberUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = membership.user

        if "email" in data:
            new_email = data["email"].lower()
            if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
                return Response(
                    {"email": "A user with this email already exists."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        with transaction.atomic():
            if "first_name" in data:
                user.first_name = data["first_name"]
            if "last_name" in data:
                user.last_name = data["last_name"]
            if "email" in data:
                user.email = data["email"].lower()
            if "password" in data:
                user.set_password(data["password"])
            user.save()

            if "is_active" in data:
                membership.is_active = data["is_active"]
                membership.save(update_fields=["is_active"])

        return Response(RestaurantMembershipSerializer(membership).data)

    @action(detail=True, methods=["get", "put"], url_path="permissions")
    def admin_permissions(self, request, pk=None):
        """
        GET /api/platform/restaurants/{id}/permissions/
            -> {"role_id": int | null, "permission_codes": [...]}
        PUT /api/platform/restaurants/{id}/permissions/
            Body: {"permission_codes": [...]}  (replaces the whole set)

        Reads/updates the permissions of this restaurant's "Restaurant Admin"
        role, i.e. the feature set every admin of the restaurant gets.
        """
        from resturents.models import Restaurant
        from django.shortcuts import get_object_or_404

        restaurant = get_object_or_404(Restaurant, pk=pk)

        if request.method == "PUT":
            perms, error = self._resolve_permission_codes(request.data.get("permission_codes"))
            if error:
                return error
            with transaction.atomic():
                role = self._seed_admin_role(restaurant, perms)
                # Anything the admin no longer has must also leave every other role in this
                # restaurant, otherwise staff would keep permissions the admin can't grant.
                RolePermission.objects.filter(role__restaurant=restaurant).exclude(
                    permission__in=perms
                ).delete()
            return Response(self._admin_permission_payload(role))

        role = Role.objects.filter(
            restaurant=restaurant, name="Restaurant Admin", is_system_role=True
        ).first()
        return Response(self._admin_permission_payload(role))

    @staticmethod
    def _admin_permission_payload(role):
        if role is None:
            # Role not created yet: show what it would start with.
            from accounts.services.rbac import RESTAURANT_ADMIN_PERMISSIONS
            return {"role_id": None, "permission_codes": sorted(RESTAURANT_ADMIN_PERMISSIONS)}
        codes = role.permissions.values_list("code", flat=True)
        return {"role_id": role.id, "permission_codes": sorted(codes)}

    @staticmethod
    def _resolve_permission_codes(codes):
        """Validate a list of permission codes -> (list[Permission], error Response | None)."""
        if not isinstance(codes, list) or not codes or not all(isinstance(c, str) for c in codes):
            return None, Response(
                {"permission_codes": "Select at least one permission."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        from accounts.services.rbac import PERMISSION_CODES
        existing_codes = set(Permission.objects.values_list("code", flat=True))
        missing = [(code, name) for code, name in PERMISSION_CODES if code not in existing_codes and code in codes]
        if missing:
            Permission.objects.bulk_create(
                [Permission(code=code, name=name) for code, name in missing],
                ignore_conflicts=True,
            )
        found = list(Permission.objects.filter(code__in=codes))
        invalid = set(codes) - {p.code for p in found}
        if invalid:
            return None, Response(
                {"permission_codes": f"Invalid permission code(s): {', '.join(sorted(invalid))}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        platform = sorted(p.code for p in found if p.code.startswith("platform."))
        if platform:
            return None, Response(
                {"permission_codes": f"Platform-level permission(s) cannot be assigned: {', '.join(platform)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return found, None

    @staticmethod
    def _seed_admin_role(restaurant, permissions=None):
        """
        Get/create the restaurant's Restaurant Admin role.

        permissions=None  -> make sure the default admin permissions are present.
        permissions=[...] -> the role ends up with exactly these permissions.
        """
        from accounts.services.rbac import RESTAURANT_ADMIN_PERMISSIONS
        from accounts.models import RolePermission

        role, _ = Role.objects.get_or_create(
            restaurant=restaurant,
            name="Restaurant Admin",
            defaults={"is_system_role": True, "description": "Full restaurant access."},
        )
        if permissions is None:
            permissions = list(Permission.objects.filter(code__in=RESTAURANT_ADMIN_PERMISSIONS))
        else:
            role.role_permissions.exclude(permission__in=permissions).delete()
        for perm in permissions:
            RolePermission.objects.get_or_create(role=role, permission=perm)
        return role


# Needed for create_admin
from django.contrib.auth.hashers import make_password  # noqa: E402