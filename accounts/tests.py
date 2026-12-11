from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from accounts.models import Permission, RestaurantMembership, Role, RolePermission, User
from accounts.services.rbac import get_user_permissions, has_permission
from resturents.models import Restaurant


class RbacIntegrationTests(TestCase):
    def setUp(self):
        # Restaurant 1
        self.r1 = Restaurant.objects.create(name="Restaurant Alpha", slug="alpha")
        # Restaurant 2
        self.r2 = Restaurant.objects.create(name="Restaurant Beta", slug="beta")

        call_command("seed_rbac")

        self.client = APIClient()

        # Roles
        self.admin_role_r1 = Role.objects.get(restaurant=self.r1, name="Restaurant Admin")
        self.admin_role_r2 = Role.objects.get(restaurant=self.r2, name="Restaurant Admin")

        # Custom Cashier role in R1 with orders.view, orders.create, billing.create
        self.cashier_role_r1 = Role.objects.create(restaurant=self.r1, name="Cashier")
        for code in ["orders.view", "orders.create", "billing.create", "menu.view"]:
            perm = Permission.objects.get(code=code)
            RolePermission.objects.create(role=self.cashier_role_r1, permission=perm)

        # Platform Superuser
        self.platform_super = User.objects.create(
            username="superadmin",
            email="superadmin@saas.com",
            password=make_password("password123"),
            is_platform_superuser=True,
        )

        # Restaurant 1 Admin
        self.r1_admin = User.objects.create(
            username="admin1",
            email="admin1@alpha.com",
            password=make_password("password123"),
        )
        RestaurantMembership.objects.create(
            user=self.r1_admin,
            restaurant=self.r1,
            role=self.admin_role_r1,
        )

        # Restaurant 2 Admin
        self.r2_admin = User.objects.create(
            username="admin2",
            email="admin2@beta.com",
            password=make_password("password123"),
        )
        RestaurantMembership.objects.create(
            user=self.r2_admin,
            restaurant=self.r2,
            role=self.admin_role_r2,
        )

        # Cashier in Restaurant 1
        self.r1_cashier = User.objects.create(
            username="cashier1",
            email="cashier1@alpha.com",
            password=make_password("password123"),
        )
        RestaurantMembership.objects.create(
            user=self.r1_cashier,
            restaurant=self.r1,
            role=self.cashier_role_r1,
        )

    def test_permission_helpers(self):
        # Platform superuser has all permissions
        self.assertTrue(has_permission(self.platform_super, "orders.create", self.r1))
        self.assertTrue(has_permission(self.platform_super, "orders.delete", self.r2))
        self.assertTrue(has_permission(self.platform_super, "platform.restaurants.view", None))

        # R1 Admin has orders.delete in R1 but not R2
        self.assertTrue(has_permission(self.r1_admin, "orders.delete", self.r1))
        self.assertFalse(has_permission(self.r1_admin, "orders.delete", self.r2))

        # Cashier in R1 has orders.create but NOT orders.delete or menu.create
        self.assertTrue(has_permission(self.r1_cashier, "orders.create", self.r1))
        self.assertFalse(has_permission(self.r1_cashier, "orders.delete", self.r1))
        self.assertFalse(has_permission(self.r1_cashier, "menu.create", self.r1))

    def test_auth_me_endpoint_returns_restaurant_and_permissions(self):
        self.client.force_authenticate(user=self.r1_cashier)
        response = self.client.get("/api/auth/me/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["restaurant"]["id"], self.r1.id)
        self.assertIn("orders.create", response.data["permissions"])
        self.assertNotIn("orders.delete", response.data["permissions"])

    def test_platform_super_can_list_all_restaurants(self):
        self.client.force_authenticate(user=self.platform_super)
        response = self.client.get("/api/auth/platform/restaurants/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # Should see both Alpha and Beta (and any seeded ones)
        names = [r["name"] for r in response.data]
        self.assertIn("Restaurant Alpha", names)
        self.assertIn("Restaurant Beta", names)

    def test_restaurant_admin_cannot_access_platform_endpoints(self):
        self.client.force_authenticate(user=self.r1_admin)
        response = self.client.get("/api/auth/platform/restaurants/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_restaurant_admin_can_manage_users_in_own_restaurant(self):
        self.client.force_authenticate(user=self.r1_admin)
        # List users in R1
        response = self.client.get("/api/auth/restaurant/users/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        emails = [m["user"]["email"] for m in response.data]
        self.assertIn("admin1@alpha.com", emails)
        self.assertIn("cashier1@alpha.com", emails)
        self.assertNotIn("admin2@beta.com", emails)

        # Create new user in R1
        response = self.client.post(
            "/api/auth/restaurant/users/",
            {
                "email": "waiter1@alpha.com",
                "first_name": "Waiter",
                "last_name": "One",
                "password": "password123",
                "role_id": self.cashier_role_r1.id,
            },
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(RestaurantMembership.objects.filter(user__email="waiter1@alpha.com", restaurant=self.r1).exists())

    def test_restaurant_admin_cannot_assign_other_restaurant_role(self):
        self.client.force_authenticate(user=self.r1_admin)
        # Try assigning R2's admin role to someone in R1
        response = self.client.post(
            "/api/auth/restaurant/users/",
            {
                "email": "hacker@alpha.com",
                "first_name": "Hacker",
                "last_name": "User",
                "password": "password123",
                "role_id": self.admin_role_r2.id,
            },
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rbac_permission_enforcement_on_category_creation(self):
        # Cashier only has menu.view, NOT menu.create
        self.client.force_authenticate(user=self.r1_cashier)
        response = self.client.post(
            "/api/categories/",
            {"name": "Unauthorized Drinks"},
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        # Admin has menu.create
        self.client.force_authenticate(user=self.r1_admin)
        response = self.client.post(
            "/api/categories/",
            {"name": "Alpha Drinks"},
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["name"], "Alpha Drinks")

    def test_tenant_isolation_on_categories(self):
        # R1 creates category
        self.client.force_authenticate(user=self.r1_admin)
        r1_cat = self.client.post("/api/categories/", {"name": "Alpha Category"}).data

        # R2 admin lists categories
        self.client.force_authenticate(user=self.r2_admin)
        response = self.client.get("/api/categories/")
        results = response.data.get("results", response.data)
        cat_names = [c["name"] for c in results]
        self.assertNotIn("Alpha Category", cat_names)

        # R2 admin attempts to delete R1 category directly by id
        del_response = self.client.delete(f"/api/categories/{r1_cat['id']}/")
        self.assertEqual(del_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_create_role_with_multiple_permissions(self):
        self.client.force_authenticate(user=self.r1_admin)
        perm_codes = ["orders.view", "orders.create", "inventory.view", "inventory.adjust", "reports.view"]

        response = self.client.post(
            "/api/auth/restaurant/roles/",
            {
                "name": "Shift Supervisor",
                "description": "Supervisor with orders, inventory and reports access",
                "permission_codes": perm_codes,
            },
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        assigned_codes = [p["code"] for p in response.data["permissions"]]
        for code in perm_codes:
            self.assertIn(code, assigned_codes)

    def test_update_role_permissions_replace_and_add_remove(self):
        self.client.force_authenticate(user=self.r1_admin)

        # 1. Create role with initial permissions
        role_res = self.client.post(
            "/api/auth/restaurant/roles/",
            {
                "name": "Assistant Manager",
                "permission_codes": ["orders.view", "orders.create"],
            },
        )
        role_id = role_res.data["id"]

        # 2. Update with new multiple permissions via PATCH
        patch_res = self.client.patch(
            f"/api/auth/restaurant/roles/{role_id}/",
            {
                "permission_codes": ["menu.view", "menu.create", "menu.update"],
            },
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)
        new_codes = [p["code"] for p in patch_res.data["permissions"]]
        self.assertIn("menu.view", new_codes)
        self.assertIn("menu.create", new_codes)
        self.assertNotIn("orders.create", new_codes)  # Replaced

        # 3. Use dedicated set_permissions endpoint with incremental add and remove
        action_res = self.client.post(
            f"/api/auth/restaurant/roles/{role_id}/permissions/",
            {
                "add": ["reports.view", "billing.view"],
                "remove": ["menu.create"],
            },
            format="json",
        )
        self.assertEqual(action_res.status_code, status.HTTP_200_OK)
        final_codes = [p["code"] for p in action_res.data["permissions"]]
        self.assertIn("reports.view", final_codes)
        self.assertIn("billing.view", final_codes)
        self.assertIn("menu.view", final_codes)
        self.assertNotIn("menu.create", final_codes)

    def test_cannot_assign_platform_permission_to_restaurant_role(self):
        self.client.force_authenticate(user=self.r1_admin)
        response = self.client.post(
            "/api/auth/restaurant/roles/",
            {
                "name": "Malicious Role",
                "permission_codes": ["platform.restaurants.create", "orders.view"],
            },
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_django_admin_multiple_permissions(self):
        from accounts.admin import RoleAdminForm

        # 1. Create a role via RoleAdminForm with multiple permissions
        perms = list(Permission.objects.filter(code__in=["orders.view", "orders.create", "billing.view", "menu.view"]))
        form = RoleAdminForm(
            data={
                "restaurant": self.r1.id,
                "name": "Captain",
                "description": "Floor Captain",
                "is_system_role": False,
                "permissions": [p.id for p in perms],
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        role = form.save()
        self.assertEqual(role.permissions.count(), 4)
        role_codes = set(role.permissions.values_list("code", flat=True))
        self.assertEqual(role_codes, {"orders.view", "orders.create", "billing.view", "menu.view"})

        # 2. Update permissions via form (replace with 2 different permissions)
        new_perms = list(Permission.objects.filter(code__in=["expenses.view", "expenses.create"]))
        form_update = RoleAdminForm(
            instance=role,
            data={
                "restaurant": self.r1.id,
                "name": "Captain",
                "description": "Floor Captain",
                "is_system_role": False,
                "permissions": [p.id for p in new_perms],
            }
        )
        self.assertTrue(form_update.is_valid(), form_update.errors)
        form_update.save()
        role.refresh_from_db()
        self.assertEqual(role.permissions.count(), 2)
        new_role_codes = set(role.permissions.values_list("code", flat=True))
        self.assertEqual(new_role_codes, {"expenses.view", "expenses.create"})

    def test_create_user_with_email_firstname_lastname_in_admin(self):
        from accounts.admin import CustomUserCreationForm

        form = CustomUserCreationForm(
            data={
                "email": "newchef@alpha.com",
                "first_name": "Sanjeev",
                "last_name": "Kapoor",
                "username": "",  # Auto-derives if blank
                "password1": "SecurePass123!",
                "password2": "SecurePass123!",
                "restaurant": self.r1.id,
                "is_platform_superuser": False,
                "is_staff": False,
                "is_active": True,
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertEqual(user.email, "newchef@alpha.com")
        self.assertEqual(user.first_name, "Sanjeev")
        self.assertEqual(user.last_name, "Kapoor")
        self.assertEqual(user.username, "newchef")
        self.assertTrue(user.check_password("SecurePass123!"))
        self.assertEqual(user.restaurant, self.r1)

    def test_create_and_update_user_with_email_and_name_in_api(self):
        self.client.force_authenticate(user=self.r1_admin)
        # 1. Create user with email, first_name, last_name
        response = self.client.post(
            "/api/auth/restaurant/users/",
            {
                "email": "barista@alpha.com",
                "first_name": "John",
                "last_name": "Doe",
                "password": "password123",
                "role_id": self.cashier_role_r1.id,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user_data = response.data["user"]
        self.assertEqual(user_data["email"], "barista@alpha.com")
        self.assertEqual(user_data["first_name"], "John")
        self.assertEqual(user_data["last_name"], "Doe")

        # 2. Update user's name and email
        membership_id = response.data["id"]
        patch_response = self.client.patch(
            f"/api/auth/restaurant/users/{membership_id}/",
            {
                "first_name": "Johnny",
                "last_name": "Appleseed",
                "email": "johnny@alpha.com",
            },
            format="json",
        )
        self.assertEqual(patch_response.status_code, status.HTTP_200_OK)
        updated_user = patch_response.data["user"]
        self.assertEqual(updated_user["first_name"], "Johnny")
        self.assertEqual(updated_user["last_name"], "Appleseed")
        self.assertEqual(updated_user["email"], "johnny@alpha.com")



