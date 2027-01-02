"""Synthetic Windows notifications only. No access to personal messages."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS
import time
import unittest
from unittest.mock import Mock, AsyncMock, PropertyMock, patch

from alerts import Access, Alert, AlertFeed, LIMIT, MAX_AGE, extract, request_access


def toast(idx, age=0):
    display = NS(display_name=" Тест ", get_logo=lambda size: None)
    content = NS(get_text_elements=lambda: [NS(text=t) for t in
                 ("Заголовок " + str(idx), " Тело\nсообщения ", "  ", "Проверка")])
    stamp = datetime.fromtimestamp(time.time() - age, timezone.utc)
    return NS(id=idx, creation_time=stamp, app_info=NS(display_info=display),
              notification=NS(visual=NS(get_binding=lambda name: content)))


class FeedTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.feed = AlertFeed()
        self.feed.configure(True, False)
        self.listener = Mock()
        self.listener.get_access_status.return_value = Access.ALLOWED
        self.listener.get_notifications_async = AsyncMock()
        self.load = AsyncMock(return_value=b"logo")

    async def poll(self, *items):
        self.listener.get_notifications_async.return_value = items
        await self.feed.poll(self.listener, self.load, self.feed._generation)

    def take(self):
        return self.feed.take(time.monotonic())

    async def test_history_deduplication_order_and_read_only(self):
        old = toast(0)
        await self.poll(old)
        self.assertIsNone(self.take())
        one, two = toast(1, 2), toast(2, 1)
        await self.poll(two, old, one)
        self.assertEqual(self.take(), Alert("Тест", "Заголовок 1", "Тело сообщения · Проверка"))
        self.assertEqual(self.take().title, "Заголовок 2")
        await self.poll(old, two, one)
        await self.poll(old)
        self.assertIsNone(self.take())
        self.listener.clear_notifications.assert_not_called()
        self.listener.remove_notification.assert_not_called()

    async def test_burst_is_bounded_and_expires(self):
        await self.poll()
        await self.poll(*[toast(i, LIMIT+5-i) for i in range(LIMIT+5)])
        self.assertEqual(self.feed.duration(), 2)
        self.assertEqual(self.take().title, "Заголовок 5")
        self.assertIsNone(self.feed.take(time.monotonic() + MAX_AGE + 1))
        await self.poll(toast(21, MAX_AGE + 5))
        self.assertIsNone(self.take())

    async def test_private_mode_does_not_read_text(self):
        item = Mock(app_info=toast(1).app_info)
        secret = PropertyMock(side_effect=AssertionError("Read text in private mode"))
        type(item).notification = secret
        self.assertEqual(await extract(item, True, self.load), Alert("Тест"))
        secret.assert_not_called()
        self.assertNotIn("секрет", repr(Alert("Тест", "секрет", "секрет")))

    async def test_windows_classic_notification_without_app_info(self):
        t = toast(1)
        item = Mock(notification=t.notification)
        type(item).app_info = PropertyMock(side_effect=OSError("Not supported"))
        self.assertEqual(await extract(item, False, self.load),
                         Alert("Windows", "Заголовок 1", "Тело сообщения · Проверка"))

    async def test_revocation_removes_queue_and_resets_history(self):
        await self.poll()
        item = toast(8)
        await self.poll(item)
        self.listener.get_access_status.return_value = Access.DENIED
        await self.poll(item)
        self.assertEqual(self.feed.status, "denied")
        self.assertIsNone(self.take())
        self.listener.get_access_status.return_value = Access.ALLOWED
        await self.poll(item)
        self.assertIsNone(self.take())

    async def test_disabling_mid_read_drops_inflight_payload(self):
        await self.poll()
        item = toast(1)
        item.app_info.display_info.get_logo = lambda size: object()

        async def disable(ref):
            self.feed.configure(False, True)
            return b"icon"
        self.load.side_effect = disable
        await self.poll(item)
        self.assertEqual(self.feed.status, "off")
        self.assertIsNone(self.take())

    async def test_disabled_listener_does_not_touch_windows(self):
        self.feed.configure(False, False)
        with patch("alerts.UserNotificationListener") as api:
            job = asyncio.create_task(self.feed.listen(self.load))
            await asyncio.sleep(.01)
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            api.current.get_access_status.assert_not_called()

    async def test_permission_dialog_only_for_unspecified_access(self):
        with patch("alerts.UserNotificationListener") as api:
            current = api.current
            for status in (Access.DENIED, Access.ALLOWED):
                current.get_access_status.return_value = status
                self.assertIsNone(request_access())
            current.request_access_async.assert_not_called()
            current.get_access_status.return_value = Access.UNSPECIFIED
            self.assertIs(request_access(), current.request_access_async.return_value)
