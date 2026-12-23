from django.test import TestCase
from django.urls import reverse


class RootEndpointTests(TestCase):
    def test_root_returns_service_status(self):
        response = self.client.get(reverse("root"))

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["health"], "/api/health/")
