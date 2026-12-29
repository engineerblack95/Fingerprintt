from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from accounts.permissions import is_administrator

from .realtime import AUDIT_GROUP


class AuditConsumer(AsyncJsonWebsocketConsumer):
    """Administrator-only WebSocket feed for the audit trail page."""

    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close(code=4401)
            return
        if not is_administrator(user):
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(AUDIT_GROUP, self.channel_name)
        await self.accept()
        await self.send_json(
            {
                "type": "connection_established",
                "user": {"username": user.username},
                "timestamp": timezone.now().isoformat(),
            }
        )

    async def disconnect(self, code):
        await self.channel_layer.group_discard(AUDIT_GROUP, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if isinstance(content, dict) and content.get("type") == "ping":
            await self.send_json(
                {"type": "pong", "timestamp": timezone.now().isoformat()}
            )

    async def audit_event(self, event):
        await self.send_json(event["payload"])
