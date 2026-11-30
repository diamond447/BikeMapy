"""Owner-only read view for the aggregate launch counters."""

from django.contrib import admin

from apps.accounts.admin import owner_admin_site
from apps.catalogue.admin import OwnerModelAdmin

from .models import AnalyticsCounter, RouteEventCounter


@admin.register(AnalyticsCounter, site=owner_admin_site)
class AnalyticsCounterAdmin(OwnerModelAdmin):
    list_display = ("day", "event", "count")
    list_filter = ("event", "day")
    ordering = ("-day", "event")
    readonly_fields = ("day", "event", "count")

    def has_add_permission(self, request):  # type: ignore[no-untyped-def]
        return False

    def has_change_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False

    def has_delete_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False


@admin.register(RouteEventCounter, site=owner_admin_site)
class RouteEventCounterAdmin(OwnerModelAdmin):
    list_display = ("day", "route", "event", "count")
    list_filter = ("event", "day")
    search_fields = ("route__display_title", "route__thread_title")
    ordering = ("-day", "-count")
    list_select_related = ("route",)
    readonly_fields = ("day", "route", "event", "count")

    def has_add_permission(self, request):  # type: ignore[no-untyped-def]
        return False

    def has_change_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False

    def has_delete_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False
