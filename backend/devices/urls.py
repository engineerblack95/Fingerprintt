from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    DeviceViewSet,
    device_event,
    device_commands,
    device_command_result,
)

router = DefaultRouter()
router.register("devices", DeviceViewSet, basename="device")

urlpatterns = [
    path("", include(router.urls)),
    path("event/", device_event, name="device-event"),
    path("commands/", device_commands, name="device-commands"),
    path("commands/result/", device_command_result, name="device-command-result"),
]