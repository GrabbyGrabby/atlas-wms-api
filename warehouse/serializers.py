"""DRF serializers with strict input validation."""

from django.contrib.auth import authenticate, get_user_model
from rest_framework import serializers
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from warehouse.authentication import get_or_create_profile, issue_tokens_for_user
from warehouse.models import Location, MovementLog, Pallet, Shuttle, UserRole
from warehouse.services import TRANSFER_POINT_CODE, VALID_STORAGE_CODES

User = get_user_model()


class UserSummarySerializer(serializers.ModelSerializer):
    role = serializers.SerializerMethodField()
    is_demo = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "first_name",
            "last_name",
            "email",
            "role",
            "is_active",
            "is_demo",
            "date_joined",
            "last_login",
        ]

    def get_role(self, obj) -> str:
        return get_or_create_profile(obj).role

    def get_is_demo(self, obj) -> bool:
        return get_or_create_profile(obj).is_demo


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(trim_whitespace=True)
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        username = attrs["username"]
        password = attrs["password"]

        existing_user = User.objects.filter(username=username).first()
        if existing_user is not None and not existing_user.is_active:
            raise serializers.ValidationError(
                {"detail": "Account access has been revoked. Contact an administrator."}
            )

        user = authenticate(username=username, password=password)
        if user is None:
            raise serializers.ValidationError(
                {"detail": "Invalid username or password."}
            )
        if not user.is_active:
            raise serializers.ValidationError(
                {"detail": "Account access has been revoked. Contact an administrator."}
            )

        tokens = issue_tokens_for_user(user)
        return {
            "user": user,
            **tokens,
        }


class RefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField(write_only=True)

    def validate(self, attrs):
        try:
            token = RefreshToken(attrs["refresh"])
            user_id = token.get("user_id")
            user = User.objects.get(pk=user_id)
        except (TokenError, User.DoesNotExist) as exc:
            raise serializers.ValidationError({"detail": "Refresh token is invalid or expired."}) from exc

        profile = get_or_create_profile(user)
        if not user.is_active or token.get("token_version") != profile.token_version:
            raise serializers.ValidationError({"detail": "Session has been revoked. Please sign in again."})

        access = token.access_token
        access["token_version"] = profile.token_version
        access["role"] = profile.role
        return {"access": str(access)}


class PalletSerializer(serializers.ModelSerializer):
    location_code = serializers.SerializerMethodField()

    class Meta:
        model = Pallet
        fields = [
            "id",
            "pallet_number",
            "barcode",
            "item_name",
            "quantity",
            "location_code",
            "in_stock",
            "loaded_at",
            "loaded_by_username",
            "unloaded_at",
            "unloaded_by_username",
        ]

    def get_location_code(self, obj) -> str | None:
        return obj.location.code if obj.location else None


class LocationSerializer(serializers.ModelSerializer):
    pallet = serializers.SerializerMethodField()

    class Meta:
        model = Location
        fields = [
            "code",
            "column",
            "row",
            "location_type",
            "status",
            "updated_at",
            "pallet",
        ]

    def get_pallet(self, obj):
        pallet = getattr(obj, "current_pallet", None)
        if pallet is None or not pallet.in_stock:
            return None
        return PalletSerializer(pallet).data


class ShuttleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shuttle
        fields = [
            "code",
            "name",
            "status",
            "battery_percent",
            "current_location",
            "total_transfers",
            "last_transfer_at",
            "updated_at",
        ]


class MovementLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = MovementLog
        fields = [
            "id",
            "action",
            "location_code",
            "from_location",
            "to_location",
            "pallet_number",
            "barcode",
            "item_name",
            "quantity",
            "shuttle_code",
            "actor_username",
            "created_at",
        ]


class LoadPalletSerializer(serializers.Serializer):
    pallet_number = serializers.CharField(max_length=64, trim_whitespace=True)
    barcode = serializers.CharField(max_length=64, trim_whitespace=True)
    item_name = serializers.CharField(max_length=120, trim_whitespace=True)
    quantity = serializers.IntegerField(min_value=1, max_value=100000)
    destination_location = serializers.CharField(max_length=4, trim_whitespace=True)

    def validate_pallet_number(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("Pallet number is required.")
        return value

    def validate_barcode(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("Barcode is required.")
        return value

    def validate_item_name(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("Item/product name is required.")
        return value

    def validate_destination_location(self, value: str) -> str:
        code = value.upper()
        if code == TRANSFER_POINT_CODE:
            raise serializers.ValidationError("A1 is the transfer point; select a storage location (A2-E5).")
        if code not in VALID_STORAGE_CODES:
            raise serializers.ValidationError("Destination must be a valid storage bay (A2-E5).")
        return code


class UnloadPalletSerializer(serializers.Serializer):
    location_code = serializers.CharField(max_length=4, trim_whitespace=True)

    def validate_location_code(self, value: str) -> str:
        code = value.upper()
        if code == TRANSFER_POINT_CODE:
            raise serializers.ValidationError("A1 is the transfer point and cannot be unloaded.")
        if code not in VALID_STORAGE_CODES:
            raise serializers.ValidationError("Select a valid storage location (A2-E5).")
        return code


def _validate_clean_password(value: str) -> str:
    if len(value) < 8 or len(value) > 128:
        raise serializers.ValidationError("Password must be between 8 and 128 characters.")
    if any(ch.isspace() for ch in value):
        raise serializers.ValidationError("Password cannot contain whitespace.")
    return value


class AdminCreateUserSerializer(serializers.Serializer):
    username = serializers.RegexField(
        regex=r"^[a-zA-Z0-9_.-]{3,40}$",
        trim_whitespace=True,
        error_messages={
            "invalid": "Username must be 3-40 characters using letters, numbers, '.', '-', or '_'."
        },
    )
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    role = serializers.ChoiceField(choices=UserRole.choices)
    first_name = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    last_name = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    email = serializers.EmailField(required=False, allow_blank=True, default="")

    def validate_password(self, value: str) -> str:
        return _validate_clean_password(value)


class AdminUpdateUserSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=UserRole.choices, required=False)
    is_active = serializers.BooleanField(required=False)
    first_name = serializers.CharField(max_length=60, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=60, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)


class AdminResetPasswordSerializer(serializers.Serializer):
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_new_password(self, value: str) -> str:
        return _validate_clean_password(value)
