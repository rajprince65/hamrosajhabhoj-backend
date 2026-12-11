from django import forms
from django.contrib import admin
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import Permission, RestaurantMembership, Role, RolePermission, User
from .services.rbac import RESTAURANT_ADMIN_PERMISSIONS


class CustomUserCreationForm(forms.ModelForm):
    """
    Form used when adding a new User in Django Admin.
    Prominently includes email, first_name, last_name, username, and passwords.
    """
    email = forms.EmailField(
        required=True,
        help_text="Required. Used for login across the platform.",
    )
    first_name = forms.CharField(
        max_length=150,
        required=True,
        help_text="User's first name.",
    )
    last_name = forms.CharField(
        max_length=150,
        required=True,
        help_text="User's last name.",
    )
    username = forms.CharField(
        max_length=150,
        required=False,
        help_text="Optional. If left blank, it will be automatically derived from the email.",
    )
    password1 = forms.CharField(
        label="Password",
        widget=forms.PasswordInput,
        strip=False,
        help_text="Enter a secure password.",
    )
    password2 = forms.CharField(
        label="Password confirmation",
        widget=forms.PasswordInput,
        strip=False,
        help_text="Enter the same password as before, for verification.",
    )

    class Meta:
        model = User
        fields = [
            "email",
            "first_name",
            "last_name",
            "username",
            "restaurant",
            "is_platform_superuser",
            "is_staff",
            "is_active",
        ]

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if email and User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("A user with this email already exists.")
        return email.lower()

    def clean(self):
        cleaned_data = super().clean()
        p1 = cleaned_data.get("password1")
        p2 = cleaned_data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two password fields didn't match.")

        # Auto-generate username from email if not provided
        if not cleaned_data.get("username") and cleaned_data.get("email"):
            base_username = cleaned_data.get("email").split("@")[0]
            username = base_username
            i = 1
            while User.objects.filter(username=username).exists():
                username = f"{base_username}_{i}"
                i += 1
            cleaned_data["username"] = username

        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    add_form = CustomUserCreationForm
    list_display = [
        "username",
        "email",
        "first_name",
        "last_name",
        "is_platform_superuser",
        "is_staff",
        "is_active",
    ]
    list_filter = ["is_platform_superuser", "is_staff", "is_active"]
    search_fields = ["username", "email", "first_name", "last_name"]
    
    # Form used when adding a new user
    add_fieldsets = (
        (
            "Account Details",
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "first_name",
                    "last_name",
                    "username",
                    "password1",
                    "password2",
                ),
            },
        ),
        (
            "SaaS & Organization",
            {
                "classes": ("wide",),
                "fields": (
                    "restaurant",
                    "is_platform_superuser",
                    "is_staff",
                    "is_active",
                ),
            },
        ),
    )

    # Form used when editing an existing user
    fieldsets = (
        (
            None,
            {
                "fields": ("username", "password"),
            },
        ),
        (
            "Personal info",
            {
                "fields": ("first_name", "last_name", "email"),
            },
        ),
        (
            "SaaS RBAC",
            {
                "fields": (
                    "is_platform_superuser",
                    "restaurant",
                ),
            },
        ),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (
            "Important dates",
            {
                "fields": ("last_login", "date_joined"),
            },
        ),
    )


class RoleAdminForm(forms.ModelForm):
    """
    Form that provides Django's dual-column FilteredSelectMultiple widget
    for selecting multiple permissions at once with live filtering,
    'Choose all', and 'Remove all' controls.
    """
    permissions = forms.ModelMultipleChoiceField(
        queryset=Permission.objects.all(),
        required=False,
        widget=FilteredSelectMultiple("Permissions", is_stacked=False),
        help_text="Use the search box or click 'Choose all' to assign multiple permissions at once.",
    )

    class Meta:
        model = Role
        fields = ["restaurant", "name", "description", "is_system_role", "permissions"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields["permissions"].initial = self.instance.permissions.all()

    def save_permissions(self, role):
        new_perms = set(self.cleaned_data.get("permissions", []))
        current_perms = set(role.permissions.all())

        to_add = new_perms - current_perms
        to_remove = current_perms - new_perms

        for perm in to_add:
            RolePermission.objects.get_or_create(role=role, permission=perm)

        if to_remove:
            RolePermission.objects.filter(role=role, permission__in=to_remove).delete()

    def save(self, commit=True):
        role = super().save(commit=commit)
        if commit:
            self.save_permissions(role)
        return role


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    form = RoleAdminForm
    list_display = ["name", "restaurant", "is_system_role", "permissions_count", "created_at"]
    list_filter = ["is_system_role", "restaurant"]
    search_fields = ["name", "description"]
    actions = [
        "grant_all_restaurant_admin_permissions",
        "grant_all_permissions",
        "clear_all_permissions",
    ]

    def permissions_count(self, obj):
        return obj.permissions.count()

    permissions_count.short_description = "Permissions"

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        form.save_permissions(obj)

    @admin.action(description="Grant all standard Restaurant Admin permissions")
    def grant_all_restaurant_admin_permissions(self, request, queryset):
        perms = Permission.objects.filter(code__in=RESTAURANT_ADMIN_PERMISSIONS)
        count = 0
        for role in queryset:
            for perm in perms:
                RolePermission.objects.get_or_create(role=role, permission=perm)
            count += 1
        self.message_user(request, f"Granted restaurant admin permissions to {count} role(s).")

    @admin.action(description="Grant ALL permissions to selected roles")
    def grant_all_permissions(self, request, queryset):
        all_perms = Permission.objects.all()
        count = 0
        for role in queryset:
            for perm in all_perms:
                RolePermission.objects.get_or_create(role=role, permission=perm)
            count += 1
        self.message_user(request, f"Granted all permissions to {count} role(s).")

    @admin.action(description="Clear all permissions from selected roles")
    def clear_all_permissions(self, request, queryset):
        deleted, _ = RolePermission.objects.filter(role__in=queryset).delete()
        self.message_user(request, f"Cleared permissions from selected role(s) ({deleted} links removed).")


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "description"]
    search_fields = ["code", "name"]


@admin.register(RestaurantMembership)
class RestaurantMembershipAdmin(admin.ModelAdmin):
    list_display = ["user", "restaurant", "role", "is_active", "created_at"]
    list_filter = ["is_active", "restaurant", "role"]
    search_fields = ["user__email", "user__username", "restaurant__name"]
