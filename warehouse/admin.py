"""Django admin registrations for inspection during development."""

from django.contrib import admin

from warehouse.models import DailyOccupancySnapshot, Location, MovementLog, Pallet, Shuttle, UserProfile

admin.site.register(UserProfile)
admin.site.register(Shuttle)
admin.site.register(Location)
admin.site.register(Pallet)
admin.site.register(MovementLog)
admin.site.register(DailyOccupancySnapshot)
