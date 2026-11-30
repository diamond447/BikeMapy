"""Validation for the intentionally tiny anonymous analytics contract."""

# mypy: disable-error-code="import-untyped,misc"

from collections.abc import Mapping

from rest_framework import serializers

from .models import AnalyticsCounter


class AnalyticsEventSerializer(serializers.Serializer):
    """Accept a known event name and, optionally, the route it happened on; nothing else."""

    event = serializers.ChoiceField(choices=AnalyticsCounter.Event.choices)
    route = serializers.UUIDField(required=False)

    def to_internal_value(self, data):  # type: ignore[no-untyped-def]
        if not isinstance(data, Mapping):
            raise serializers.ValidationError({"event": ["An object with an event is required."]})
        if "event" not in data or not set(data) <= {"event", "route"}:
            raise serializers.ValidationError(
                {"event": ["Only the event and route fields are accepted."]}
            )
        return super().to_internal_value(data)
