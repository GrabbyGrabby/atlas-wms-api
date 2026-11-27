"""Transactional warehouse, history, and user administration services."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import F, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from warehouse.authentication import get_or_create_profile
from warehouse.exceptions import ConflictError
from warehouse.models import (
    DailyOccupancySnapshot,
    Location,
    LocationStatus,
    LocationType,
    MovementAction,
    MovementLog,
    Pallet,
    Shuttle,
    ShuttleStatus,
    UserProfile,
    UserRole,
)

User = get_user_model()

GRID_COLUMNS = ("A", "B", "C", "D", "E")
GRID_ROWS = (1, 2, 3, 4, 5)
TOTAL_STORAGE_LOCATIONS = 24
TRANSFER_POINT_CODE = "A1"
DEFAULT_SHUTTLE_CODE = "SH-01"

VALID_STORAGE_CODES = {
    f"{col}{row}"
    for row in GRID_ROWS
    for col in GRID_COLUMNS
    if f"{col}{row}" != TRANSFER_POINT_CODE
}


def ensure_warehouse_initialized() -> Shuttle:
    """Idempotently ensure all 25 grid coordinates and the primary shuttle exist."""
    existing_codes = set(Location.objects.values_list("code", flat=True))
    missing_locations: list[Location] = []
    for row in GRID_ROWS:
        for col in GRID_COLUMNS:
            code = f"{col}{row}"
            if code in existing_codes:
                continue
            is_transfer = code == TRANSFER_POINT_CODE
            missing_locations.append(
                Location(
                    code=code,
                    column=col,
                    row=row,
                    location_type=LocationType.TRANSFER if is_transfer else LocationType.STORAGE,
                    status=LocationStatus.TRANSFER if is_transfer else LocationStatus.FREE,
                )
            )
    if missing_locations:
        Location.objects.bulk_create(missing_locations, ignore_conflicts=True)

    shuttle, _ = Shuttle.objects.get_or_create(
        code=DEFAULT_SHUTTLE_CODE,
        defaults={
            "name": "Atlas Shuttle Alpha",
            "status": ShuttleStatus.ACTIVE,
            "battery_percent": 91,
            "current_location": TRANSFER_POINT_CODE,
        },
    )
    return shuttle


def get_storage_counts() -> dict[str, int | float]:
    """Return live occupied/free storage counts across the 24 storage bays."""
    occupied = Location.objects.filter(
        location_type=LocationType.STORAGE,
        status=LocationStatus.OCCUPIED,
    ).count()
    free = max(0, TOTAL_STORAGE_LOCATIONS - occupied)
    occupancy_percent = round((occupied / TOTAL_STORAGE_LOCATIONS) * 100, 1)
    return {
        "total_storage": TOTAL_STORAGE_LOCATIONS,
        "occupied_count": occupied,
        "free_count": free,
        "occupancy_percent": occupancy_percent,
    }


def sync_today_snapshot(*, load_delta: int = 0, unload_delta: int = 0) -> DailyOccupancySnapshot:
    """Synchronize today's DailyOccupancySnapshot with current storage occupancy."""
    today = timezone.localdate()
    counts = get_storage_counts()
    snapshot, created = DailyOccupancySnapshot.objects.get_or_create(
        date=today,
        defaults={
            "occupied_count": int(counts["occupied_count"]),
            "free_count": int(counts["free_count"]),
            "loads_count": max(0, load_delta),
            "unloads_count": max(0, unload_delta),
            "is_synthetic": False,
            "notes": "Live warehouse occupancy synchronized from active operations.",
        },
    )
    if not created:
        snapshot.occupied_count = int(counts["occupied_count"])
        snapshot.free_count = int(counts["free_count"])
        snapshot.is_synthetic = False
        if load_delta:
            snapshot.loads_count = snapshot.loads_count + load_delta
        if unload_delta:
            snapshot.unloads_count = snapshot.unloads_count + unload_delta
        snapshot.notes = "Live warehouse occupancy synchronized from active operations."
        snapshot.save(
            update_fields=[
                "occupied_count",
                "free_count",
                "loads_count",
                "unloads_count",
                "is_synthetic",
                "notes",
                "updated_at",
            ]
        )
    return snapshot


@transaction.atomic
def load_pallet_to_location(
    *,
    pallet_number: str,
    barcode: str,
    item_name: str,
    quantity: int,
    destination_location: str,
    actor: User,
) -> dict[str, Any]:
    """
    Palletize cargo at A1 and transfer it atomically to a free storage location.
    Enforces single-pallet-per-location and active-pallet-number uniqueness.
    """
    shuttle = ensure_warehouse_initialized()
    code = destination_location.strip().upper()
    clean_pallet = pallet_number.strip()
    clean_barcode = barcode.strip()
    clean_item = item_name.strip()

    if code == TRANSFER_POINT_CODE:
        raise ValidationError(
            {"destination_location": ["A1 is the transfer point and cannot hold long-term stock."]}
        )
    if code not in VALID_STORAGE_CODES:
        raise ValidationError(
            {"destination_location": [f"'{code}' is not a valid warehouse storage bay (A2-E5)."]}
        )
    if shuttle.status == ShuttleStatus.MAINTENANCE:
        raise ConflictError(f"Shuttle {shuttle.code} is currently under maintenance.")

    location = Location.objects.select_for_update().get(code=code)

    existing_active = (
        Pallet.objects.select_related("location")
        .filter(pallet_number__iexact=clean_pallet, in_stock=True)
        .first()
    )
    if existing_active:
        existing_code = existing_active.location.code if existing_active.location else "warehouse stock"
        raise ConflictError(
            f"Pallet '{clean_pallet}' is already in warehouse stock at {existing_code}."
        )

    # Conditional atomic update prevents double-occupancy race conditions even on SQLite.
    claimed = Location.objects.filter(
        pk=location.pk,
        location_type=LocationType.STORAGE,
        status=LocationStatus.FREE,
    ).update(status=LocationStatus.OCCUPIED, updated_at=timezone.now())
    if claimed != 1:
        raise ConflictError(f"Location {code} is already occupied.")

    location.refresh_from_db()

    try:
        pallet = Pallet.objects.create(
            pallet_number=clean_pallet,
            barcode=clean_barcode,
            item_name=clean_item,
            quantity=quantity,
            location=location,
            in_stock=True,
            loaded_by=actor,
            loaded_by_username=actor.username,
        )
    except IntegrityError as exc:
        raise ConflictError(
            f"Unable to place pallet '{clean_pallet}' into {code}; slot or pallet number conflicted."
        ) from exc

    now = timezone.now()
    Shuttle.objects.filter(pk=shuttle.pk).update(
        total_transfers=F("total_transfers") + 1,
        current_location=TRANSFER_POINT_CODE,
        last_transfer_at=now,
        updated_at=now,
    )
    shuttle.refresh_from_db()

    movement = MovementLog.objects.create(
        action=MovementAction.LOAD,
        location_code=code,
        from_location=TRANSFER_POINT_CODE,
        to_location=code,
        pallet=pallet,
        pallet_number=pallet.pallet_number,
        barcode=pallet.barcode,
        item_name=pallet.item_name,
        quantity=pallet.quantity,
        shuttle_code=shuttle.code,
        actor=actor,
        actor_username=actor.username,
    )

    sync_today_snapshot(load_delta=1)

    return {
        "location": location,
        "pallet": pallet,
        "movement": movement,
        "shuttle": shuttle,
        "summary": get_storage_counts(),
    }


@transaction.atomic
def unload_pallet_from_location(
    *,
    location_code: str,
    actor: User,
) -> dict[str, Any]:
    """
    Return the pallet from a storage location to transfer point A1 and remove it from stock.
    """
    shuttle = ensure_warehouse_initialized()
    code = location_code.strip().upper()

    if code == TRANSFER_POINT_CODE:
        raise ValidationError(
            {"location_code": ["A1 is a transient transfer point and cannot be unloaded."]}
        )
    if code not in VALID_STORAGE_CODES:
        raise ValidationError(
            {"location_code": [f"'{code}' is not a valid warehouse storage bay (A2-E5)."]}
        )
    if shuttle.status == ShuttleStatus.MAINTENANCE:
        raise ConflictError(f"Shuttle {shuttle.code} is currently under maintenance.")

    location = Location.objects.select_for_update().get(code=code)
    pallet = Pallet.objects.select_for_update().filter(location=location, in_stock=True).first()

    released = Location.objects.filter(
        pk=location.pk,
        location_type=LocationType.STORAGE,
        status=LocationStatus.OCCUPIED,
    ).update(status=LocationStatus.FREE, updated_at=timezone.now())
    if released != 1 or pallet is None:
        raise ConflictError(f"Location {code} is already free and has no pallet to unload.")

    now = timezone.now()
    pallet.in_stock = False
    pallet.location = None
    pallet.unloaded_at = now
    pallet.unloaded_by = actor
    pallet.unloaded_by_username = actor.username
    pallet.save(
        update_fields=[
            "in_stock",
            "location",
            "unloaded_at",
            "unloaded_by",
            "unloaded_by_username",
        ]
    )

    location.refresh_from_db()

    Shuttle.objects.filter(pk=shuttle.pk).update(
        total_transfers=F("total_transfers") + 1,
        current_location=TRANSFER_POINT_CODE,
        last_transfer_at=now,
        updated_at=now,
    )
    shuttle.refresh_from_db()

    movement = MovementLog.objects.create(
        action=MovementAction.UNLOAD,
        location_code=code,
        from_location=code,
        to_location=TRANSFER_POINT_CODE,
        pallet=pallet,
        pallet_number=pallet.pallet_number,
        barcode=pallet.barcode,
        item_name=pallet.item_name,
        quantity=pallet.quantity,
        shuttle_code=shuttle.code,
        actor=actor,
        actor_username=actor.username,
    )

    sync_today_snapshot(unload_delta=1)

    return {
        "location": location,
        "unloaded_pallet": pallet,
        "movement": movement,
        "shuttle": shuttle,
        "summary": get_storage_counts(),
    }


def build_seven_day_history() -> list[dict[str, Any]]:
    """
    Build the 7-day occupancy & free capacity series ending today.

    Definition:
    - Days T-6 through T-1 represent recorded end-of-day storage bay occupancy
      (occupied_count + free_count = 24).
    - Today (T-0) is always synchronized live against the current storage bay state
      so operator loads and unloads immediately appear on the Auditor chart.
    """
    today = timezone.localdate()
    start_day = today - timedelta(days=6)
    counts = get_storage_counts()

    snapshots_by_date = {
        snap.date: snap
        for snap in DailyOccupancySnapshot.objects.filter(date__gte=start_day, date__lte=today)
    }

    today_loads = MovementLog.objects.filter(
        action=MovementAction.LOAD,
        created_at__date=today,
    ).count()
    today_unloads = MovementLog.objects.filter(
        action=MovementAction.UNLOAD,
        created_at__date=today,
    ).count()

    series: list[dict[str, Any]] = []
    for offset in range(7):
        day = start_day + timedelta(days=offset)
        is_today = day == today
        snap = snapshots_by_date.get(day)
        if is_today:
            occ = int(counts["occupied_count"])
            free = int(counts["free_count"])
            loads = max(today_loads, snap.loads_count if snap else 0)
            unloads = max(today_unloads, snap.unloads_count if snap else 0)
            source = "live_state"
        elif snap is not None:
            occ = snap.occupied_count
            free = snap.free_count
            loads = snap.loads_count
            unloads = snap.unloads_count
            source = "synthetic_history" if snap.is_synthetic else "recorded_eod"
        else:
            occ = int(counts["occupied_count"])
            free = int(counts["free_count"])
            loads = 0
            unloads = 0
            source = "baseline_carry"

        series.append(
            {
                "date": day.isoformat(),
                "label": "Today" if is_today else day.strftime("%d %b"),
                "occupied_count": occ,
                "free_count": free,
                "total_storage": TOTAL_STORAGE_LOCATIONS,
                "occupancy_percent": round((occ / TOTAL_STORAGE_LOCATIONS) * 100, 1),
                "loads_count": loads,
                "unloads_count": unloads,
                "is_today": is_today,
                "source": source,
            }
        )
    return series


def get_auditor_dashboard_data() -> dict[str, Any]:
    """Assemble current counts, 7-day history, active pallets, and movement ledger."""
    ensure_warehouse_initialized()
    counts = get_storage_counts()
    history = build_seven_day_history()
    avg_occ = round(
        sum(day["occupancy_percent"] for day in history) / len(history),
        1,
    )
    active_pallets = list(
        Pallet.objects.select_related("location")
        .filter(in_stock=True)
        .order_by("location__row", "location__column")
    )
    total_units = Pallet.objects.filter(in_stock=True).aggregate(total=Sum("quantity"))["total"] or 0
    recent_movements = list(MovementLog.objects.all()[:50])

    return {
        "summary": {
            **counts,
            "seven_day_avg_occupancy_percent": avg_occ,
            "total_units_in_stock": total_units,
            "active_pallet_count": len(active_pallets),
        },
        "history_7_days": history,
        "history_definition": (
            "Each prior day (T-6 to T-1) represents the end-of-day snapshot of occupied vs. free "
            "storage bays across all 24 storage locations (excluding transfer point A1). "
            "Today (T-0) reflects live storage occupancy synchronized with real-time Load and Unload actions."
        ),
        "active_pallets": active_pallets,
        "recent_movements": recent_movements,
    }


def _active_admin_count(exclude_user_id: int | None = None) -> int:
    qs = UserProfile.objects.filter(role=UserRole.ADMIN, user__is_active=True)
    if exclude_user_id is not None:
        qs = qs.exclude(user_id=exclude_user_id)
    return qs.count()


@transaction.atomic
def create_managed_user(
    *,
    username: str,
    password: str,
    role: str,
    first_name: str = "",
    last_name: str = "",
    email: str = "",
) -> User:
    clean_username = username.strip()
    if User.objects.filter(username__iexact=clean_username).exists():
        raise ValidationError({"username": [f"Username '{clean_username}' is already taken."]})

    user = User.objects.create_user(
        username=clean_username,
        password=password,
        first_name=first_name.strip(),
        last_name=last_name.strip(),
        email=email.strip(),
        is_active=True,
    )
    UserProfile.objects.create(
        user=user,
        role=role,
        token_version=1,
        is_demo=False,
    )
    return user


@transaction.atomic
def update_managed_user(
    *,
    target_user: User,
    acting_user: User,
    role: str | None = None,
    is_active: bool | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    email: str | None = None,
) -> User:
    profile = get_or_create_profile(target_user)
    should_revoke_tokens = False

    if target_user.pk == acting_user.pk:
        if is_active is False:
            raise ValidationError({"is_active": ["You cannot revoke your own administrator access."]})
        if role is not None and role != UserRole.ADMIN:
            raise ValidationError({"role": ["You cannot demote your own administrator role."]})

    new_role = role if role is not None else profile.role
    new_active = is_active if is_active is not None else target_user.is_active

    # Prevent locking out the system by removing/demoting the final active admin.
    was_active_admin = profile.role == UserRole.ADMIN and target_user.is_active
    will_be_active_admin = new_role == UserRole.ADMIN and new_active
    if was_active_admin and not will_be_active_admin:
        if _active_admin_count(exclude_user_id=target_user.pk) == 0:
            raise ValidationError(
                {"role": ["Cannot remove or demote the last active administrator."]}
            )

    if role is not None and role != profile.role:
        profile.role = role
        should_revoke_tokens = True
    if is_active is not None and is_active != target_user.is_active:
        target_user.is_active = is_active
        if not is_active:
            should_revoke_tokens = True

    if first_name is not None:
        target_user.first_name = first_name.strip()
    if last_name is not None:
        target_user.last_name = last_name.strip()
    if email is not None:
        target_user.email = email.strip()

    target_user.save()
    if should_revoke_tokens:
        profile.token_version += 1
    profile.save()
    return target_user


@transaction.atomic
def reset_managed_user_password(*, target_user: User, new_password: str) -> User:
    target_user.set_password(new_password)
    target_user.save(update_fields=["password"])
    profile = get_or_create_profile(target_user)
    profile.token_version += 1
    profile.save(update_fields=["token_version", "updated_at"])
    return target_user


@transaction.atomic
def delete_managed_user(*, target_user: User, acting_user: User) -> None:
    if target_user.pk == acting_user.pk:
        raise ValidationError({"detail": ["You cannot delete your own active account."]})
    profile = get_or_create_profile(target_user)
    if profile.role == UserRole.ADMIN and target_user.is_active:
        if _active_admin_count(exclude_user_id=target_user.pk) == 0:
            raise ValidationError({"detail": ["Cannot delete the last active administrator."]})
    target_user.delete()
