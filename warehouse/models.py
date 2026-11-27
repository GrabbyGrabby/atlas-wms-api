"""Domain models for the 5x5 automated shuttle warehouse."""

import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class UserRole(models.TextChoices):
    ADMIN = "ADMIN", "Admin"
    AUDITOR = "AUDITOR", "Auditor"
    TECHNICIAN = "TECHNICIAN", "Technician"


class LocationType(models.TextChoices):
    TRANSFER = "TRANSFER", "Transfer Point"
    STORAGE = "STORAGE", "Storage Location"


class LocationStatus(models.TextChoices):
    TRANSFER = "TRANSFER", "Transfer Point"
    FREE = "FREE", "Free"
    OCCUPIED = "OCCUPIED", "Occupied"


class ShuttleStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    IDLE = "IDLE", "Idle"
    MAINTENANCE = "MAINTENANCE", "Maintenance"


class MovementAction(models.TextChoices):
    LOAD = "LOAD", "Load"
    UNLOAD = "UNLOAD", "Unload"


class UserProfile(models.Model):
    """Stores application role and token revocation version per Django User."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    role = models.CharField(
        max_length=16,
        choices=UserRole.choices,
        default=UserRole.AUDITOR,
    )
    token_version = models.PositiveIntegerField(
        default=1,
        help_text="Incremented on password reset, role change, or access revocation to invalidate issued JWTs immediately.",
    )
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user.username} ({self.role})"


class Shuttle(models.Model):
    """Represents the automated aisle shuttle servicing A1 <-> storage bays."""

    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=80)
    status = models.CharField(
        max_length=20,
        choices=ShuttleStatus.choices,
        default=ShuttleStatus.ACTIVE,
    )
    battery_percent = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        default=92,
    )
    current_location = models.CharField(max_length=4, default="A1")
    total_transfers = models.PositiveIntegerField(default=0)
    last_transfer_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} ({self.status}, {self.battery_percent}%)"


class Location(models.Model):
    """One coordinate on the 5x5 warehouse grid (A1..E5)."""

    code = models.CharField(max_length=4, unique=True)
    column = models.CharField(max_length=1)
    row = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    location_type = models.CharField(
        max_length=16,
        choices=LocationType.choices,
        default=LocationType.STORAGE,
    )
    status = models.CharField(
        max_length=16,
        choices=LocationStatus.choices,
        default=LocationStatus.FREE,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["row", "column"]
        constraints = [
            models.UniqueConstraint(fields=["column", "row"], name="unique_grid_coordinate"),
        ]

    def __str__(self) -> str:
        return f"{self.code} [{self.status}]"


class Pallet(models.Model):
    """Pallet currently in stock or previously unloaded from stock."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pallet_number = models.CharField(max_length=64)
    barcode = models.CharField(max_length=64)
    item_name = models.CharField(max_length=120)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    location = models.OneToOneField(
        Location,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="current_pallet",
    )
    in_stock = models.BooleanField(default=True, db_index=True)
    loaded_at = models.DateTimeField(auto_now_add=True)
    loaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loaded_pallets",
    )
    loaded_by_username = models.CharField(max_length=150, blank=True)
    unloaded_at = models.DateTimeField(null=True, blank=True)
    unloaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="unloaded_pallets",
    )
    unloaded_by_username = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["-loaded_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["pallet_number"],
                condition=Q(in_stock=True),
                name="unique_active_pallet_number",
            ),
        ]

    def __str__(self) -> str:
        loc = self.location.code if self.location else "UNLOADED"
        return f"{self.pallet_number} @ {loc}"


class MovementLog(models.Model):
    """Immutable audit log of shuttle pallet transfers."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    action = models.CharField(max_length=16, choices=MovementAction.choices)
    location_code = models.CharField(max_length=4)
    from_location = models.CharField(max_length=4)
    to_location = models.CharField(max_length=4)
    pallet = models.ForeignKey(
        Pallet,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movements",
    )
    pallet_number = models.CharField(max_length=64)
    barcode = models.CharField(max_length=64)
    item_name = models.CharField(max_length=120)
    quantity = models.PositiveIntegerField()
    shuttle_code = models.CharField(max_length=32, default="SH-01")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="warehouse_movements",
    )
    actor_username = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.action} {self.pallet_number} ({self.from_location} -> {self.to_location})"


class DailyOccupancySnapshot(models.Model):
    """Daily warehouse storage occupancy (out of 24 storage bays) for 7-day trend reporting."""

    date = models.DateField(unique=True)
    occupied_count = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(24)],
    )
    free_count = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(24)],
    )
    loads_count = models.PositiveIntegerField(default=0)
    unloads_count = models.PositiveIntegerField(default=0)
    is_synthetic = models.BooleanField(default=False)
    notes = models.CharField(max_length=255, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date"]

    def __str__(self) -> str:
        return f"{self.date}: {self.occupied_count}/24 occupied"
