"""DRF API views for authentication, warehouse map, shuttle, auditor, and user admin."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from warehouse.models import Location, MovementLog
from warehouse.permissions import IsAdminRole, IsAuditorOrAdmin, IsTechnicianOrAdmin
from warehouse.serializers import (
    AdminCreateUserSerializer,
    AdminResetPasswordSerializer,
    AdminUpdateUserSerializer,
    LoadPalletSerializer,
    LocationSerializer,
    LoginSerializer,
    MovementLogSerializer,
    PalletSerializer,
    RefreshSerializer,
    ShuttleSerializer,
    UnloadPalletSerializer,
    UserSummarySerializer,
)
from warehouse.services import (
    create_managed_user,
    delete_managed_user,
    ensure_warehouse_initialized,
    get_auditor_dashboard_data,
    get_storage_counts,
    load_pallet_to_location,
    reset_managed_user_password,
    unload_pallet_from_location,
    update_managed_user,
)

User = get_user_model()


class HealthCheckView(APIView):
    """Unauthenticated health probe verifying process and database connectivity."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1;")
            cursor.fetchone()
        return Response(
            {"status": "ok", "database": "ok", "timestamp": timezone.now().isoformat()},
            status=status.HTTP_200_OK,
        )


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = data["user"]
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
        return Response(
            {
                "access": data["access"],
                "refresh": data["refresh"],
                "user": UserSummarySerializer(user).data,
            },
            status=status.HTTP_200_OK,
        )


class RefreshTokenView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(serializer.validated_data, status=status.HTTP_200_OK)


class CurrentUserView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(UserSummarySerializer(request.user).data, status=status.HTTP_200_OK)


class WarehouseMapView(APIView):
    """Returns the 5x5 warehouse floor state, occupancy counts, and shuttle summary."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        shuttle = ensure_warehouse_initialized()
        locations = Location.objects.select_related("current_pallet").order_by("row", "column")
        recent_movements = MovementLog.objects.all()[:8]
        return Response(
            {
                "grid": LocationSerializer(locations, many=True).data,
                "summary": get_storage_counts(),
                "shuttle": ShuttleSerializer(shuttle).data,
                "recent_movements": MovementLogSerializer(recent_movements, many=True).data,
                "server_time": timezone.now().isoformat(),
            },
            status=status.HTTP_200_OK,
        )


class LoadPalletView(APIView):
    """Technician & Admin operation: palletize at A1 and transfer to a free storage bay."""

    permission_classes = [IsTechnicianOrAdmin]

    def post(self, request):
        serializer = LoadPalletSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = load_pallet_to_location(
            **serializer.validated_data,
            actor=request.user,
        )
        return Response(
            {
                "message": (
                    f"Pallet {result['pallet'].pallet_number} palletized at A1 and "
                    f"transferred to {result['location'].code}."
                ),
                "location": LocationSerializer(result["location"]).data,
                "pallet": PalletSerializer(result["pallet"]).data,
                "movement": MovementLogSerializer(result["movement"]).data,
                "shuttle": ShuttleSerializer(result["shuttle"]).data,
                "summary": result["summary"],
            },
            status=status.HTTP_201_CREATED,
        )


class UnloadPalletView(APIView):
    """Technician & Admin operation: return pallet from bay to A1 and exit stock."""

    permission_classes = [IsTechnicianOrAdmin]

    def post(self, request):
        serializer = UnloadPalletSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = unload_pallet_from_location(
            location_code=serializer.validated_data["location_code"],
            actor=request.user,
        )
        return Response(
            {
                "message": (
                    f"Pallet {result['unloaded_pallet'].pallet_number} returned from "
                    f"{result['location'].code} to A1 and removed from stock."
                ),
                "location": LocationSerializer(result["location"]).data,
                "unloaded_pallet": PalletSerializer(result["unloaded_pallet"]).data,
                "movement": MovementLogSerializer(result["movement"]).data,
                "shuttle": ShuttleSerializer(result["shuttle"]).data,
                "summary": result["summary"],
            },
            status=status.HTTP_200_OK,
        )


class ShuttleStatusView(APIView):
    """Read-only shuttle telemetry accessible to all authenticated roles."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        shuttle = ensure_warehouse_initialized()
        recent_transfers = MovementLog.objects.filter(shuttle_code=shuttle.code)[:15]
        return Response(
            {
                "shuttle": ShuttleSerializer(shuttle).data,
                "recent_transfers": MovementLogSerializer(recent_transfers, many=True).data,
                "server_time": timezone.now().isoformat(),
            },
            status=status.HTTP_200_OK,
        )


class AuditorDashboardView(APIView):
    """Read-only analytics & pallet ledger accessible to Auditors and Admins."""

    permission_classes = [IsAuditorOrAdmin]

    def get(self, request):
        data = get_auditor_dashboard_data()
        return Response(
            {
                "summary": data["summary"],
                "history_7_days": data["history_7_days"],
                "history_definition": data["history_definition"],
                "active_pallets": PalletSerializer(data["active_pallets"], many=True).data,
                "recent_movements": MovementLogSerializer(data["recent_movements"], many=True).data,
                "server_time": timezone.now().isoformat(),
            },
            status=status.HTTP_200_OK,
        )


class AdminUserListCreateView(APIView):
    """Admin-only user listing and user creation."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        users = User.objects.select_related("profile").order_by("id")
        return Response(
            {"users": UserSummarySerializer(users, many=True).data},
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        serializer = AdminCreateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = create_managed_user(**serializer.validated_data)
        return Response(
            {
                "message": f"User '{user.username}' created with {user.profile.role} access.",
                "user": UserSummarySerializer(user).data,
            },
            status=status.HTTP_201_CREATED,
        )


class AdminUserDetailView(APIView):
    """Admin-only role assignment, access revocation/restoration, and user deletion."""

    permission_classes = [IsAdminRole]

    def patch(self, request, user_id: int):
        target_user = get_object_or_404(User, pk=user_id)
        serializer = AdminUpdateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        updated = update_managed_user(
            target_user=target_user,
            acting_user=request.user,
            **serializer.validated_data,
        )
        return Response(
            {
                "message": f"Updated account settings for '{updated.username}'.",
                "user": UserSummarySerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )

    def delete(self, request, user_id: int):
        target_user = get_object_or_404(User, pk=user_id)
        username = target_user.username
        delete_managed_user(target_user=target_user, acting_user=request.user)
        return Response(
            {"message": f"User '{username}' has been permanently removed."},
            status=status.HTTP_200_OK,
        )


class AdminResetPasswordView(APIView):
    """Admin-only password reset with immediate active-session invalidation."""

    permission_classes = [IsAdminRole]

    def post(self, request, user_id: int):
        target_user = get_object_or_404(User, pk=user_id)
        serializer = AdminResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reset_managed_user_password(
            target_user=target_user,
            new_password=serializer.validated_data["new_password"],
        )
        return Response(
            {
                "message": f"Password updated for '{target_user.username}'. Previous sessions invalidated.",
                "user": UserSummarySerializer(target_user).data,
            },
            status=status.HTTP_200_OK,
        )
