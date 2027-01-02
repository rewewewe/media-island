import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch, AsyncMock
import uuid

from winsdk.windows.foundation import PropertyValue

import headset
from headset import Headset, level, from_hub_state


class BatteryTest(unittest.IsolatedAsyncioTestCase):
    def test_explicit_level_and_zero(self):
        for number in (-1, 101, 255, None, False, "99", 30.1):
            self.assertIsNone(level(number))
        self.assertEqual(level(0), 0)
        self.assertEqual(level(100), 100)

    def test_hub_identity_charging_and_removed(self):
        device = dict(deviceId="headset", percentage=65, charging=True)
        self.assertIsNone(from_hub_state("mouse", device))
        self.assertIsNone(from_hub_state("headset", dict(device, isBatteryRemoved=True)))
        self.assertEqual(from_hub_state("headset", device), Headset("Logitech G733", 65, True))
        self.assertFalse(from_hub_state("headset", dict(device, fullyCharged=True)).charging)

    async def test_native_bluetooth_pnp_property(self):
        device = NS(id="BTHENUM\\Audio", properties={
            headset.BT_LEVEL: PropertyValue.create_uint8(78)})
        with patch("headset.related_devices", AsyncMock(return_value=[device])):
            reading = await headset.bluetooth_read(NS(name="Stereo", properties={}), uuid.uuid4(), [])
        self.assertEqual(reading, Headset("Stereo", 78))

    async def test_current_audio_endpoint_excludes_unrelated_battery(self):
        a, b = uuid.uuid4(), uuid.uuid4()
        def render(name, key):
            return NS(id=name, name=name, properties={
                headset.CONTAINER: PropertyValue.create_guid(key)})
        mouse = render("Mouse", b)
        audio = render("Buds", a)
        for obj in (mouse, audio):
            obj.properties.update({headset.BT_CONTAINER: obj.properties[headset.CONTAINER],
                                   headset.CONNECTED: PropertyValue.create_boolean(True)})
        with patch("headset.Devices") as api:
            api.find_all_async = AsyncMock(return_value=[mouse, audio])
            peers = await headset.bluetooth_outputs([audio])
        self.assertEqual(set(peers), {a})

    async def test_unknown_level_and_ble_fallback(self):
        audio = NS(name="Buds", properties={})
        peers = [(headset.BluetoothLEDevice, audio)]
        with patch("headset.related_devices", AsyncMock(return_value=[])):
            with patch("headset.ble_level", AsyncMock(return_value=None)):
                self.assertEqual(await headset.bluetooth_read(audio, None, peers), Headset("Buds"))
            with patch("headset.ble_level", AsyncMock(return_value=33)):
                self.assertEqual(await headset.bluetooth_read(audio, None, peers), Headset("Buds", 33))
            self.assertIsNone(await headset.bluetooth_read(audio, None, []))
