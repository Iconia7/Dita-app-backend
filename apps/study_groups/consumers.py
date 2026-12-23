import asyncio
import json
import logging
from urllib.parse import parse_qs

import jwt
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.utils import timezone
from rest_framework_simplejwt.settings import api_settings

from apps.users.models import User

from .models import ChatPresence, GroupMessage, StudyGroup

logger = logging.getLogger(__name__)


class ChatConsumer(AsyncWebsocketConsumer):
    """WebSocket consumer for handling real-time chat functionality within study groups."""

    heartbeat_seconds = 30
    heartbeat = None

    async def connect(self):
        """Check who is connecting, join the group's channel layer, and accept the WebSocket."""
        self.group_id = self.scope["url_route"]["kwargs"]["group_id"].strip("/")
        self.user = await self.identify()
        if self.user is None:
            await self.close()
            return
        self.room_group_name = f"chat_{self.group_id}"
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()
        try:
            if await self.enter():
                self.heartbeat = asyncio.create_task(self.keep_present())
                await self.announce_presence()
        except Exception:
            # The online count is a nicety; chat must keep working without it.
            logger.exception("Could not record presence in group %s", self.group_id)

    async def disconnect(self, close_code):
        """Leave the channel layer group cleanly on disconnect."""
        room_name = getattr(self, "room_group_name", None)
        if room_name and self.channel_layer is not None:
            await self.channel_layer.group_discard(room_name, self.channel_name)
        if self.heartbeat:
            self.heartbeat.cancel()
            try:
                await self.leave()
                await self.announce_presence()
            except Exception:
                logger.exception("Could not clear presence in group %s", self.group_id)

    async def keep_present(self):
        """Mark this connection as open every so often and pass on the latest count."""
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            try:
                await self.send_presence(await self.touch())
            except Exception:
                logger.exception("Presence update failed in group %s", self.group_id)

    async def announce_presence(self):
        """Tell everyone in the chat how many people are online."""
        online = await self.count_online()
        await self.channel_layer.group_send(self.room_group_name, {"type": "presence", "online": online})

    async def presence(self, event):
        """Forward a new online count to this client."""
        await self.send_presence(event["online"])

    async def send_presence(self, online):
        await self.send(text_data=json.dumps({"type": "presence", "online": online}))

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

        message = str(data.get("message") or "").strip()
        if not message:
            return

        # The sender is whoever the token belongs to, never a name sent by the app
        username = self.user.username
        try:
            await self.save_message(self.group_id, message)
        except (StudyGroup.DoesNotExist, ValueError):
            logger.warning("Ignoring message for unknown group %s", self.group_id)
            return

        await self.channel_layer.group_send(
            self.room_group_name, {"type": "chat_message", "message": message, "username": username}
        )

    async def chat_message(self, event):
        """Forward broadcast messages to connected WebSocket clients."""
        await self.send(text_data=json.dumps({"message": event["message"], "username": event["username"]}))

    @database_sync_to_async
    def identify(self):
        """
        The student whose token this is, or None. An expired token still proves who it was given to,
        and the app has no way to renew one, so chat keeps working until they sign in again.
        """
        token = parse_qs(self.scope.get("query_string", b"").decode()).get("token", [""])[0]
        try:
            claims = jwt.decode(
                token,
                api_settings.VERIFYING_KEY or api_settings.SIGNING_KEY,
                algorithms=[api_settings.ALGORITHM],
                options={"verify_exp": False, "verify_aud": False},
            )
        except jwt.PyJWTError:
            return None
        if claims.get("token_type") != "access":
            return None
        return User.objects.filter(pk=claims.get("user_id"), is_active=True).first()

    @database_sync_to_async
    def save_message(self, group_id, message):
        """Persist a chat message from the connected student."""
        group = StudyGroup.objects.get(id=group_id)
        GroupMessage.objects.create(user=self.user, group=group, content=message)

    @database_sync_to_async
    def enter(self):
        """Record this connection. Returns False unless the student is a member of the group."""
        try:
            group_id = int(self.group_id)
        except ValueError:
            return False
        if not StudyGroup.objects.filter(id=group_id, members=self.user).exists():
            return False
        ChatPresence.objects.filter(last_seen__lt=timezone.now() - ChatPresence.STALE_AFTER).delete()
        ChatPresence.objects.create(group_id=group_id, user=self.user, channel_name=self.channel_name)
        return True

    @database_sync_to_async
    def touch(self):
        ChatPresence.objects.filter(channel_name=self.channel_name).update(last_seen=timezone.now())
        return ChatPresence.online_count(self.group_id)

    @database_sync_to_async
    def leave(self):
        ChatPresence.objects.filter(channel_name=self.channel_name).delete()

    @database_sync_to_async
    def count_online(self):
        return ChatPresence.online_count(self.group_id)
