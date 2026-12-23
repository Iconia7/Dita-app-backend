import asyncio
from datetime import timedelta
from unittest import mock

from asgiref.sync import async_to_sync
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from apps.users.models import User

from .consumers import ChatConsumer
from .models import ChatPresence, GroupMessage, StudyGroup
from .routing import websocket_urlpatterns


@override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
class PresenceTests(TransactionTestCase):
    def setUp(self):
        self.amina = User.objects.create(username="amina")
        self.brian = User.objects.create(username="brian")
        self.group = StudyGroup.objects.create(
            name="Algorithms", course_code="ACS 201", description="", creator=self.amina
        )
        self.group.members.add(self.amina, self.brian)
        self.tokens = {u.username: str(AccessToken.for_user(u)) for u in (self.amina, self.brian)}

    async def open(self, token):
        socket = WebsocketCommunicator(
            URLRouter(websocket_urlpatterns), f"/ws/chat/{self.group.id}/?token={token}"
        )
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        return socket

    def online(self, count):
        return {"type": "presence", "online": count}

    def test_count_follows_people_joining_and_leaving(self):
        async def run():
            first = await self.open(self.tokens["amina"])
            self.assertEqual(await first.receive_json_from(), self.online(1))
            second = await self.open(self.tokens["brian"])
            self.assertEqual(await first.receive_json_from(), self.online(2))
            self.assertEqual(await second.receive_json_from(), self.online(2))
            await second.disconnect()
            self.assertEqual(await first.receive_json_from(), self.online(1))
            await first.disconnect()

        async_to_sync(run)()
        self.assertEqual(ChatPresence.objects.count(), 0)

    def test_two_phones_count_once(self):
        async def run():
            first = await self.open(self.tokens["amina"])
            await first.receive_json_from()
            second = await self.open(self.tokens["amina"])
            self.assertEqual(await first.receive_json_from(), self.online(1))
            await second.disconnect()
            await first.disconnect()

        async_to_sync(run)()

    def test_bad_token_cannot_connect(self):
        bad = ("nonsense", str(RefreshToken.for_user(self.amina)), self.tokens["amina"][:-4] + "abcd")

        async def run():
            for token in bad:
                socket = WebsocketCommunicator(
                    URLRouter(websocket_urlpatterns), f"/ws/chat/{self.group.id}/?token={token}"
                )
                self.assertFalse((await socket.connect())[0])

        async_to_sync(run)()

    def test_messages_carry_the_real_sender(self):
        async def run():
            socket = await self.open(self.tokens["amina"])
            await socket.receive_json_from()
            await socket.send_json_to({"message": "hello", "username": "brian"})
            self.assertEqual(await socket.receive_json_from(), {"message": "hello", "username": "amina"})
            await socket.disconnect()

        async_to_sync(run)()
        self.assertEqual(GroupMessage.objects.get().user, self.amina)

    def test_expired_token_can_still_chat(self):
        async def run():
            old = AccessToken.for_user(self.amina)
            old.set_exp(lifetime=-timedelta(days=1))
            socket = await self.open(str(old))
            await socket.disconnect()

        async_to_sync(run)()

    def test_only_the_creator_can_change_or_delete_a_group(self):
        client = APIClient()
        url = f"/api/study-groups/{self.group.id}/"
        client.force_authenticate(self.brian)
        self.assertEqual(client.patch(url, {"name": "Mine"}, format="json").status_code, 403)
        self.assertEqual(client.delete(url).status_code, 403)
        client.force_authenticate(self.amina)
        self.assertEqual(client.delete(url).status_code, 204)

    def test_chat_works_when_presence_fails(self):
        async def run():
            socket = await self.open(self.tokens["amina"])
            await socket.send_json_to({"message": "hello", "username": "amina"})
            self.assertEqual(await socket.receive_json_from(), {"message": "hello", "username": "amina"})
            await socket.disconnect()

        with mock.patch.object(ChatPresence.objects, "create", side_effect=RuntimeError("no table")):
            async_to_sync(run)()

    def test_heartbeat_keeps_the_connection_fresh(self):
        async def run():
            socket = await self.open(self.tokens["amina"])
            await socket.receive_json_from()
            before = await ChatPresence.objects.aget()
            await asyncio.sleep(0.1)
            self.assertEqual(await socket.receive_json_from(), self.online(1))
            after = await ChatPresence.objects.aget()
            self.assertGreater(after.last_seen, before.last_seen)
            await socket.disconnect()

        with mock.patch.object(ChatConsumer, "heartbeat_seconds", 0.05):
            async_to_sync(run)()

    def test_crashed_connections_expire(self):
        ChatPresence.objects.create(
            group=self.group, user=self.brian, channel_name="old", last_seen=timezone.now() - timedelta(minutes=5)
        )
        self.assertEqual(ChatPresence.online_count(self.group.id), 0)
