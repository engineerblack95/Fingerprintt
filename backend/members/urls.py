from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    FingerprintSlotDeleteView,
    FingerprintSlotListView,
    MemberViewSet,
    SlotDeleteStatusView,
)

router = DefaultRouter()
router.register("members", MemberViewSet, basename="member")

urlpatterns = [
    path("", include(router.urls)),
    path("fingerprint-slots/", FingerprintSlotListView.as_view(), name="fingerprint-slots"),
    path(
        "fingerprint-slots/delete-commands/<int:pk>/",
        SlotDeleteStatusView.as_view(),
        name="fingerprint-slot-delete-status",
    ),
    path(
        "fingerprint-slots/<int:slot_number>/delete/",
        FingerprintSlotDeleteView.as_view(),
        name="fingerprint-slot-delete",
    ),
]
