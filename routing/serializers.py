"""Request validation only; no business rules."""

from collections.abc import Mapping
from decimal import Decimal

from rest_framework import serializers


class StrictSerializer(serializers.Serializer):
    """Rejects unknown fields instead of ignoring them."""

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({k: ["Unknown field."] for k in unknown})
        return super().to_internal_value(data)


class VehicleSerializer(StrictSerializer):
    max_range_miles = serializers.DecimalField(
        max_digits=None, decimal_places=None, required=False, default=Decimal(500),
        min_value=Decimal(50), max_value=Decimal(1500),
    )
    mpg = serializers.DecimalField(
        max_digits=6, decimal_places=2, required=False, default=Decimal(10),
        min_value=Decimal(1), max_value=Decimal(150),
    )


class RouteRequestSerializer(StrictSerializer):
    start = serializers.CharField(max_length=100)
    finish = serializers.CharField(max_length=100)
    vehicle = VehicleSerializer(required=False)
