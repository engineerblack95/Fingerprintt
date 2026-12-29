from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import FingerprintSlotListView, MemberViewSet

router = DefaultRouter()
router.register("members", MemberViewSet, basename="member")

urlpatterns = [
    path("", include(router.urls)),
    path("fingerprint-slots/", FingerprintSlotListView.as_view(), name="fingerprint-slots"),
]
