from django.db import models


class PI4User(models.Model):
    id = models.UUIDField(primary_key=True)
    email = models.TextField(unique=True)
    display_name = models.TextField()
    password_hash = models.TextField()
    active = models.BooleanField()
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "users"
        app_label = "accounts"


class AdminUserSummary(models.Model):
    id = models.UUIDField(primary_key=True)
    email = models.TextField()
    display_name = models.TextField()
    active = models.BooleanField()
    created_at = models.DateTimeField()
    role_code = models.TextField(null=True)
    clinic_id = models.UUIDField(null=True)
    clinic_name = models.TextField(null=True)
    can_create_orders = models.BooleanField()
    can_create_works = models.BooleanField()
    active_sessions = models.BigIntegerField()

    class Meta:
        managed = False
        db_table = "v_admin_users"
        app_label = "accounts"


class UserRole(models.Model):
    user = models.OneToOneField(
        "accounts.PI4User",
        on_delete=models.DO_NOTHING,
        primary_key=True,
        db_column="user_id",
        related_name="role",
    )
    role_code = models.TextField()

    class Meta:
        managed = False
        db_table = "user_roles"
        app_label = "accounts"


class ClinicMembership(models.Model):
    user = models.OneToOneField(
        "accounts.PI4User",
        on_delete=models.DO_NOTHING,
        primary_key=True,
        db_column="user_id",
        related_name="clinic_membership",
    )
    clinic = models.ForeignKey(
        "clinics.Clinic",
        on_delete=models.DO_NOTHING,
        db_column="clinic_id",
        related_name="memberships",
    )

    class Meta:
        managed = False
        db_table = "clinic_memberships"
        app_label = "accounts"


class AuthSession(models.Model):
    id = models.UUIDField(primary_key=True)
    user = models.ForeignKey(
        "accounts.PI4User",
        on_delete=models.DO_NOTHING,
        db_column="user_id",
        related_name="sessions",
    )
    token_hash = models.TextField(unique=True)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "auth_sessions"
        app_label = "accounts"
        indexes = [
            models.Index(
                fields=["user", "expires_at"],
                name="auth_sessions_user_active_idx",
                condition=models.Q(revoked_at__isnull=True),
            ),
        ]
