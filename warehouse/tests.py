"""Comprehensive backend test suite covering RBAC, concurrency/state invariants, 7-day history, and seeding."""

import os
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from warehouse.models import Location, LocationStatus, MovementLog, Pallet, UserProfile, UserRole
from warehouse.services import (
    TOTAL_STORAGE_LOCATIONS,
    create_managed_user,
    ensure_warehouse_initialized,
)

User = get_user_model()


class WarehouseApiTestSuite(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()
        ensure_warehouse_initialized()
        self.admin = create_managed_user(
            username="test_admin",
            password="AdminPassword123!",
            role=UserRole.ADMIN,
        )
        self.auditor = create_managed_user(
            username="test_auditor",
            password="AuditorPassword123!",
            role=UserRole.AUDITOR,
        )
        self.tech = create_managed_user(
            username="test_tech",
            password="TechPassword123!",
            role=UserRole.TECHNICIAN,
        )

    def _login(self, username: str, password: str) -> dict:
        res = self.client.post(
            "/api/auth/login/",
            {"username": username, "password": password},
            format="json",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        return res.data

    def _auth_client(self, username: str, password: str) -> APIClient:
        data = self._login(username, password)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {data['access']}")
        return client

    def test_health_endpoint_unauthenticated(self):
        res = self.client.get("/health/")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data["status"], "ok")
        self.assertEqual(res.data["database"], "ok")

    def test_rbac_matrix_enforced_on_backend(self):
        # Unauthenticated blocked
        self.assertEqual(self.client.get("/api/warehouse/map/").status_code, status.HTTP_401_UNAUTHORIZED)

        auditor_client = self._auth_client("test_auditor", "AuditorPassword123!")
        tech_client = self._auth_client("test_tech", "TechPassword123!")
        admin_client = self._auth_client("test_admin", "AdminPassword123!")

        # All roles can inspect map and shuttle
        for client in (auditor_client, tech_client, admin_client):
            self.assertEqual(client.get("/api/warehouse/map/").status_code, status.HTTP_200_OK)
            self.assertEqual(client.get("/api/shuttle/").status_code, status.HTTP_200_OK)

        # Auditor is strictly read-only
        load_payload = {
            "pallet_number": "PLT-9001",
            "barcode": "990011223344",
            "item_name": "Test Actuator",
            "quantity": 10,
            "destination_location": "B2",
        }
        self.assertEqual(
            auditor_client.post("/api/warehouse/load/", load_payload, format="json").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            auditor_client.post("/api/warehouse/unload/", {"location_code": "B2"}, format="json").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(auditor_client.get("/api/users/").status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(auditor_client.get("/api/auditor/dashboard/").status_code, status.HTTP_200_OK)

        # Technician cannot view auditor dashboard or manage users
        self.assertEqual(tech_client.get("/api/auditor/dashboard/").status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(tech_client.get("/api/users/").status_code, status.HTTP_403_FORBIDDEN)

        # Admin can view auditor dashboard and manage users
        self.assertEqual(admin_client.get("/api/auditor/dashboard/").status_code, status.HTTP_200_OK)
        self.assertEqual(admin_client.get("/api/users/").status_code, status.HTTP_200_OK)

    def test_load_unload_lifecycle_and_constraints(self):
        tech_client = self._auth_client("test_tech", "TechPassword123!")

        # Reject A1 transfer point as destination
        a1_res = tech_client.post(
            "/api/warehouse/load/",
            {
                "pallet_number": "PLT-A1",
                "barcode": "11112222",
                "item_name": "Invalid Target",
                "quantity": 5,
                "destination_location": "A1",
            },
            format="json",
        )
        self.assertEqual(a1_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Reject invalid quantity
        bad_qty = tech_client.post(
            "/api/warehouse/load/",
            {
                "pallet_number": "PLT-000",
                "barcode": "11112222",
                "item_name": "Zero Qty",
                "quantity": 0,
                "destination_location": "B2",
            },
            format="json",
        )
        self.assertEqual(bad_qty.status_code, status.HTTP_400_BAD_REQUEST)

        # Valid Load into B2
        load_res = tech_client.post(
            "/api/warehouse/load/",
            {
                "pallet_number": "PLT-501",
                "barcode": "89000000501",
                "item_name": "Precision Linear Rail",
                "quantity": 12,
                "destination_location": "b2",
            },
            format="json",
        )
        self.assertEqual(load_res.status_code, status.HTTP_201_CREATED, load_res.data)
        self.assertEqual(load_res.data["location"]["code"], "B2")
        self.assertEqual(load_res.data["location"]["status"], LocationStatus.OCCUPIED)
        self.assertEqual(load_res.data["summary"]["occupied_count"], 1)
        self.assertEqual(load_res.data["summary"]["free_count"], 23)

        # Double-load into occupied B2 fails with 409
        double_res = tech_client.post(
            "/api/warehouse/load/",
            {
                "pallet_number": "PLT-502",
                "barcode": "89000000502",
                "item_name": "Duplicate Slot Test",
                "quantity": 3,
                "destination_location": "B2",
            },
            format="json",
        )
        self.assertEqual(double_res.status_code, status.HTTP_409_CONFLICT)

        # Duplicate active pallet number into different slot C3 fails with 409
        dup_pallet = tech_client.post(
            "/api/warehouse/load/",
            {
                "pallet_number": "PLT-501",
                "barcode": "89000000503",
                "item_name": "Duplicate Pallet ID",
                "quantity": 4,
                "destination_location": "C3",
            },
            format="json",
        )
        self.assertEqual(dup_pallet.status_code, status.HTTP_409_CONFLICT)

        # Unload B2 succeeds
        unload_res = tech_client.post(
            "/api/warehouse/unload/",
            {"location_code": "B2"},
            format="json",
        )
        self.assertEqual(unload_res.status_code, status.HTTP_200_OK)
        self.assertEqual(unload_res.data["location"]["status"], LocationStatus.FREE)
        self.assertEqual(unload_res.data["summary"]["occupied_count"], 0)

        # Double-unload on free B2 fails with 409
        double_unload = tech_client.post(
            "/api/warehouse/unload/",
            {"location_code": "B2"},
            format="json",
        )
        self.assertEqual(double_unload.status_code, status.HTTP_409_CONFLICT)

        # Re-loading previously unloaded pallet number PLT-501 is now permitted
        reload_res = tech_client.post(
            "/api/warehouse/load/",
            {
                "pallet_number": "PLT-501",
                "barcode": "89000000501",
                "item_name": "Precision Linear Rail",
                "quantity": 8,
                "destination_location": "C3",
            },
            format="json",
        )
        self.assertEqual(reload_res.status_code, status.HTTP_201_CREATED)

    def test_auditor_seven_day_history_syncs_with_live_state(self):
        tech_client = self._auth_client("test_tech", "TechPassword123!")
        auditor_client = self._auth_client("test_auditor", "AuditorPassword123!")

        tech_client.post(
            "/api/warehouse/load/",
            {
                "pallet_number": "PLT-HIST-1",
                "barcode": "770011",
                "item_name": "Optical Sensor",
                "quantity": 15,
                "destination_location": "E4",
            },
            format="json",
        )

        dash = auditor_client.get("/api/auditor/dashboard/")
        self.assertEqual(dash.status_code, status.HTTP_200_OK)
        history = dash.data["history_7_days"]
        self.assertEqual(len(history), 7)
        for day in history:
            self.assertEqual(day["occupied_count"] + day["free_count"], TOTAL_STORAGE_LOCATIONS)

        today_entry = history[-1]
        self.assertTrue(today_entry["is_today"])
        self.assertEqual(today_entry["occupied_count"], 1)
        self.assertEqual(today_entry["free_count"], 23)

    def test_admin_user_management_and_immediate_token_revocation(self):
        admin_client = self._auth_client("test_admin", "AdminPassword123!")

        # Create new technician
        create_res = admin_client.post(
            "/api/users/",
            {
                "username": "new_operator",
                "password": "OperatorPass123!",
                "role": UserRole.TECHNICIAN,
                "first_name": "Neha",
                "last_name": "Patel",
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED)
        user_id = create_res.data["user"]["id"]

        # New operator logs in
        op_client = self._auth_client("new_operator", "OperatorPass123!")
        self.assertEqual(op_client.get("/api/auth/me/").status_code, status.HTTP_200_OK)

        # Admin resets password -> previous JWT must immediately fail with 401
        reset_res = admin_client.post(
            f"/api/users/{user_id}/reset-password/",
            {"new_password": "BrandNewPassword123!"},
            format="json",
        )
        self.assertEqual(reset_res.status_code, status.HTTP_200_OK)
        self.assertEqual(op_client.get("/api/auth/me/").status_code, status.HTTP_401_UNAUTHORIZED)

        # Operator logs in with new password
        op_client2 = self._auth_client("new_operator", "BrandNewPassword123!")
        self.assertEqual(op_client2.get("/api/warehouse/map/").status_code, status.HTTP_200_OK)

        # Admin revokes access -> immediate 401 on active session & login rejected
        revoke_res = admin_client.patch(
            f"/api/users/{user_id}/",
            {"is_active": False},
            format="json",
        )
        self.assertEqual(revoke_res.status_code, status.HTTP_200_OK)
        self.assertEqual(op_client2.get("/api/auth/me/").status_code, status.HTTP_401_UNAUTHORIZED)

        login_revoked = self.client.post(
            "/api/auth/login/",
            {"username": "new_operator", "password": "BrandNewPassword123!"},
            format="json",
        )
        self.assertEqual(login_revoked.status_code, status.HTTP_400_BAD_REQUEST)

        # Admin cannot demote or disable self or delete last active admin
        self_disable = admin_client.patch(
            f"/api/users/{self.admin.id}/",
            {"is_active": False},
            format="json",
        )
        self.assertEqual(self_disable.status_code, status.HTTP_400_BAD_REQUEST)
        self_delete = admin_client.delete(f"/api/users/{self.admin.id}/")
        self.assertEqual(self_delete.status_code, status.HTTP_400_BAD_REQUEST)

    def test_seed_demo_requires_env_and_is_idempotent(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(CommandError):
                call_command("seed_demo")

        env_vars = {
            "EVAL_ADMIN_USERNAME": "eval_admin",
            "EVAL_ADMIN_PASSWORD": "EvalAdminPassword123",
            "EVAL_AUDITOR_USERNAME": "eval_auditor",
            "EVAL_AUDITOR_PASSWORD": "EvalAuditorPassword123",
            "EVAL_TECHNICIAN_USERNAME": "eval_tech",
            "EVAL_TECHNICIAN_PASSWORD": "EvalTechPassword123",
        }
        with patch.dict(os.environ, env_vars):
            call_command("seed_demo")
            pallet_count_after_first = Pallet.objects.count()
            movement_count_after_first = MovementLog.objects.count()
            self.assertEqual(pallet_count_after_first, 9)
            self.assertEqual(Location.objects.count(), 25)

            # Mutate stock + add non-demo user, then re-run seed_demo
            create_managed_user(
                username="custom_non_demo",
                password="CustomPassword123!",
                role=UserRole.AUDITOR,
            )
            tech_client = self._auth_client("eval_tech", "EvalTechPassword123")
            tech_client.post(
                "/api/warehouse/load/",
                {
                    "pallet_number": "PLT-CUSTOM",
                    "barcode": "555555",
                    "item_name": "Custom Non-Demo Load",
                    "quantity": 5,
                    "destination_location": "C4",
                },
                format="json",
            )

            call_command("seed_demo")
            # Non-demo user and live load preserved, no duplicate pallets or demo users
            self.assertTrue(User.objects.filter(username="custom_non_demo").exists())
            self.assertEqual(User.objects.filter(username="eval_admin").count(), 1)
            self.assertEqual(Pallet.objects.filter(in_stock=True).count(), 10)
            self.assertEqual(MovementLog.objects.count(), movement_count_after_first + 1)
