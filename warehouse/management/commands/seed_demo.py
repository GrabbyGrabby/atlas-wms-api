"""
Idempotent management command to seed evaluation demo accounts, 5x5 warehouse floor,
shuttle telemetry, initial sample pallets, and 7-day occupancy history.

Reads credentials strictly from EVAL_* environment variables so no hosted passwords
live in source control.
"""

from datetime import timedelta
import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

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
from warehouse.services import (
    TOTAL_STORAGE_LOCATIONS,
    ensure_warehouse_initialized,
    sync_today_snapshot,
)

User = get_user_model()

INITIAL_SAMPLE_PALLETS = [
    {
        "location": "B1",
        "pallet_number": "PLT-1001",
        "barcode": "8901425001014",
        "item_name": "Servo Drive Assembly",
        "quantity": 24,
    },
    {
        "location": "D1",
        "pallet_number": "PLT-1002",
        "barcode": "8901425001021",
        "item_name": "Optical Barcode Scanners",
        "quantity": 60,
    },
    {
        "location": "A2",
        "pallet_number": "PLT-1003",
        "barcode": "8901425001038",
        "item_name": "LiFePO4 Battery Modules",
        "quantity": 16,
    },
    {
        "location": "C2",
        "pallet_number": "PLT-1004",
        "barcode": "8901425001045",
        "item_name": "CNC Aluminum Brackets",
        "quantity": 120,
    },
    {
        "location": "E2",
        "pallet_number": "PLT-1005",
        "barcode": "8901425001052",
        "item_name": "Stepper Motor Kits",
        "quantity": 40,
    },
    {
        "location": "B3",
        "pallet_number": "PLT-1006",
        "barcode": "8901425001069",
        "item_name": "Industrial PLC Controllers",
        "quantity": 18,
    },
    {
        "location": "D4",
        "pallet_number": "PLT-1007",
        "barcode": "8901425001076",
        "item_name": "Safety Light Curtains",
        "quantity": 30,
    },
    {
        "location": "A5",
        "pallet_number": "PLT-1008",
        "barcode": "8901425001083",
        "item_name": "Conveyor Roller Packs",
        "quantity": 48,
    },
    {
        "location": "E5",
        "pallet_number": "PLT-1009",
        "barcode": "8901425001090",
        "item_name": "Pneumatic Valve Manifolds",
        "quantity": 32,
    },
]

# Past 6 days (T-6 .. T-1) end-of-day sample occupancy counts out of 24 storage slots.
SAMPLE_HISTORY_6_DAYS = [
    {"days_ago": 6, "occupied": 11, "loads": 4, "unloads": 2},
    {"days_ago": 5, "occupied": 13, "loads": 5, "unloads": 3},
    {"days_ago": 4, "occupied": 10, "loads": 2, "unloads": 5},
    {"days_ago": 3, "occupied": 14, "loads": 6, "unloads": 2},
    {"days_ago": 2, "occupied": 12, "loads": 3, "unloads": 5},
    {"days_ago": 1, "occupied": 8, "loads": 2, "unloads": 6},
]


class Command(BaseCommand):
    help = "Idempotently seed demo accounts (via EVAL_* env vars), 5x5 warehouse floor, shuttle, and 7-day history."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset-demo",
            action="store_true",
            help="Reset demo warehouse stock & synthetic snapshots (requires ALLOW_DEMO_RESET=1).",
        )

    def _read_demo_accounts(self) -> list[dict[str, str]]:
        specs = [
            ("ADMIN", "EVAL_ADMIN_USERNAME", "EVAL_ADMIN_PASSWORD", "demo_admin", UserRole.ADMIN, "Warehouse", "Admin"),
            ("AUDITOR", "EVAL_AUDITOR_USERNAME", "EVAL_AUDITOR_PASSWORD", "demo_auditor", UserRole.AUDITOR, "Inventory", "Auditor"),
            ("TECHNICIAN", "EVAL_TECHNICIAN_USERNAME", "EVAL_TECHNICIAN_PASSWORD", "demo_technician", UserRole.TECHNICIAN, "Floor", "Technician"),
        ]
        missing = [pw_var for _, _, pw_var, _, _, _, _ in specs if not os.environ.get(pw_var, "").strip()]
        if missing:
            raise CommandError(
                "Missing required demo password environment variable(s): "
                + ", ".join(missing)
                + ". Supply disposable credentials via environment variables before running seed_demo."
            )
        accounts = []
        for _, user_var, pw_var, default_user, role, first_name, last_name in specs:
            accounts.append(
                {
                    "username": os.environ.get(user_var, default_user).strip() or default_user,
                    "password": os.environ[pw_var],
                    "role": role,
                    "first_name": first_name,
                    "last_name": last_name,
                }
            )
        return accounts

    @transaction.atomic
    def handle(self, *args, **options):
        reset_demo = bool(options.get("reset_demo"))
        if reset_demo:
            if os.environ.get("ALLOW_DEMO_RESET", "").strip() != "1":
                raise CommandError(
                    "--reset-demo requires ALLOW_DEMO_RESET=1 to protect existing non-demo data."
                )

        accounts = self._read_demo_accounts()
        shuttle = ensure_warehouse_initialized()

        # 1. Upsert demo accounts cleanly without touching non-demo accounts.
        demo_users: dict[str, User] = {}
        for spec in accounts:
            user, created = User.objects.get_or_create(
                username=spec["username"],
                defaults={
                    "first_name": spec["first_name"],
                    "last_name": spec["last_name"],
                    "is_active": True,
                },
            )
            user.first_name = spec["first_name"]
            user.last_name = spec["last_name"]
            user.is_active = True
            user.set_password(spec["password"])
            user.save()

            profile, p_created = UserProfile.objects.get_or_create(
                user=user,
                defaults={"role": spec["role"], "is_demo": True, "token_version": 1},
            )
            if not p_created:
                profile.role = spec["role"]
                profile.is_demo = True
                profile.save(update_fields=["role", "is_demo", "updated_at"])

            demo_users[spec["role"]] = user
            action_label = "Created" if created else "Updated"
            self.stdout.write(f"  {action_label} demo user '{user.username}' [{spec['role']}]")

        # 2. Optional guarded reset of warehouse stock + synthetic snapshots only.
        if reset_demo:
            MovementLog.objects.all().delete()
            Pallet.objects.all().delete()
            Location.objects.filter(location_type=LocationType.STORAGE).update(
                status=LocationStatus.FREE
            )
            DailyOccupancySnapshot.objects.filter(is_synthetic=True).delete()
            Shuttle.objects.filter(pk=shuttle.pk).update(
                status=ShuttleStatus.ACTIVE,
                battery_percent=91,
                current_location="A1",
                total_transfers=0,
                last_transfer_at=None,
            )

        # 3. Seed initial warehouse pallets ONLY on a clean warehouse database.
        seeded_pallets = 0
        if Pallet.objects.count() == 0 and MovementLog.objects.count() == 0:
            tech_user = demo_users[UserRole.TECHNICIAN]
            now = timezone.now()
            for idx, item in enumerate(INITIAL_SAMPLE_PALLETS):
                loc = Location.objects.get(code=item["location"])
                loc.status = LocationStatus.OCCUPIED
                loc.save(update_fields=["status", "updated_at"])
                pallet = Pallet.objects.create(
                    pallet_number=item["pallet_number"],
                    barcode=item["barcode"],
                    item_name=item["item_name"],
                    quantity=item["quantity"],
                    location=loc,
                    in_stock=True,
                    loaded_by=tech_user,
                    loaded_by_username=tech_user.username,
                )
                MovementLog.objects.create(
                    action=MovementAction.LOAD,
                    location_code=loc.code,
                    from_location="A1",
                    to_location=loc.code,
                    pallet=pallet,
                    pallet_number=pallet.pallet_number,
                    barcode=pallet.barcode,
                    item_name=pallet.item_name,
                    quantity=pallet.quantity,
                    shuttle_code=shuttle.code,
                    actor=tech_user,
                    actor_username=tech_user.username,
                )
                seeded_pallets += 1

            Shuttle.objects.filter(pk=shuttle.pk).update(
                total_transfers=seeded_pallets,
                last_transfer_at=now,
                current_location="A1",
            )
            self.stdout.write(f"  Seeded {seeded_pallets} initial pallets across the 5x5 floor.")
        else:
            self.stdout.write("  Existing warehouse pallets/movements detected; preserved live stock state.")

        # 4. Idempotently ensure the past 6 days of historical snapshots exist.
        today = timezone.localdate()
        created_snapshots = 0
        for row in SAMPLE_HISTORY_6_DAYS:
            day = today - timedelta(days=row["days_ago"])
            occ = row["occupied"]
            _, snap_created = DailyOccupancySnapshot.objects.get_or_create(
                date=day,
                defaults={
                    "occupied_count": occ,
                    "free_count": TOTAL_STORAGE_LOCATIONS - occ,
                    "loads_count": row["loads"],
                    "unloads_count": row["unloads"],
                    "is_synthetic": True,
                    "notes": "Seeded reproducible end-of-day historical warehouse snapshot.",
                },
            )
            if snap_created:
                created_snapshots += 1

        sync_today_snapshot()
        self.stdout.write(
            self.style.SUCCESS(
                f"Seed complete (added {created_snapshots} missing historical snapshots; synced today's live state)."
            )
        )
