import json
import logging

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from apps.users.models import User

from .models import GroupMessage, StudyGroup

logger = logging.getLogger(__name__)


class ChatConsumer(AsyncWebsocketConsumer):
    """WebSocket consumer for handling real-time chat functionality within study groups."""

    async def connect(self):
        """Extract the group ID, join its channel layer group, and accept the WebSocket."""
        self.group_id = self.scope["url_route"]["kwargs"]["group_id"].strip("/")
        self.room_group_name = f"chat_{self.group_id}"
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        """Leave the channel layer group cleanly on disconnect."""
        room_name = getattr(self, "room_group_name", None)
        if room_name and self.channel_layer is not None:
            await self.channel_layer.group_discard(room_name, self.channel_name)

    async def receive(self, text_data):
        """Handle keepalive pings and incoming chat messages without crashing on malformed frames."""
        try:
            data = json.loads(text_data)
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid JSON frame in group %s", self.group_id)
            return

        if not isinstance(data, dict):
            return

        if data.get("type") == "ping":
            await self.send(text_data=json.dumps({"type": "pong"}))
            return

        message = (data.get("message") or "").strip()
        username = (data.get("username") or "").strip()
        if not message or not username:
            return

        try:
            await self.save_message(username, self.group_id, message)
        except (User.DoesNotExist, StudyGroup.DoesNotExist, ValueError):
            logger.warning("Ignoring message for unknown user/group (%s, %s)", username, self.group_id)
            return

        await self.channel_layer.group_send(
            self.room_group_name, {"type": "chat_message", "message": message, "username": username}
        )

    async def chat_message(self, event):
        """Forward broadcast messages to connected WebSocket clients."""
        await self.send(text_data=json.dumps({"message": event["message"], "username": event["username"]}))

    @sync_to_async
    def save_message(self, username, group_id, message):
        """Persist a chat message for the given user and study group."""
        user = User.objects.get(username=username)
        group = StudyGroup.objects.get(id=group_id)
        GroupMessage.objects.create(user=user, group=group, content=message)
