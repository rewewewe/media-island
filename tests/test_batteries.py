import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch, AsyncMock
import uuid

from winsdk.windows.foundation import PropertyValue

import batteries
from batteries import Battery, level, from_hub_state


class ChargeReminderTest(unittest.TestCase):
    def test_once_even_if_meter_fluctuates_and_connection_drops(self):
        state = batteries.ChargeReminder()
        for value in (100, 25, 21, None, False, -1):
            state.observe((Battery("A", value),))
            self.assertIsNone(state.take())
        state.observe((Battery("A", 20),))
        self.assertEqual(state.take().percent, 20)
        for item in (Battery("A", 20), None, Battery("A"), Battery("A", 21),
                     Battery("A", 20), Battery("A", 0)):
            state.observe((item,) if item else ())
            self.assertIsNone(state.take())
        state.observe((Battery("A", 25),))
        state.observe((Battery("A", 19),))
        self.assertEqual(state.take().percent, 19)

    def test_pending_tracks_latest_reading_and_charging(self):
        state = batteries.ChargeReminder()
        for item in (None, Battery("A"), Battery("A", 12, True), Battery("A", 23)):
            state.observe((Battery("A", 12),))
            state.observe((item,) if item else ())
            self.assertIsNone(state.take())
        state.observe((Battery("A", 15),))
        state.observe((Battery("A", 10),))
        self.assertEqual(state.take(), Battery("A", 10))
        state.observe((Battery("A", 12, True),))
        self.assertIsNone(state.take())
        state.observe((Battery("A", 13),))
        self.assertEqual(state.take().percent, 13)

    def test_separate_devices_and_zero_charge(self):
        state = batteries.ChargeReminder()
        for name in ("Air", "Buds"):
            state.observe((Battery(name, 0),))
            self.assertEqual(state.take(), Battery(name, 0))
        state.observe((Battery("Air", 0),))
        self.assertIsNone(state.take())


class BatteryTest(unittest.IsolatedAsyncioTestCase):
    def test_explicit_level_and_zero(self):
        for number in (-1, 101, 255, None, False, "99", 30.1):
            self.assertIsNone(level(number))
        self.assertEqual(level(0), 0)
        self.assertEqual(level(100), 100)

    def test_hub_identity_charging_and_removed(self):
        device = dict(deviceId="headset", percentage=65, charging=True)
        def read(ident, state):
            return from_hub_state(ident, state, "Logitech G733", "headphones")
        self.assertIsNone(read("mouse", device))
        self.assertIsNone(read("headset", dict(device, isBatteryRemoved=True)))
        self.assertEqual(read("headset", device), Battery("Logitech G733", 65, True,
                                                          "headphones", "hub:headset"))
        self.assertFalse(read("headset", dict(device, fullyCharged=True)).charging)

    async def test_native_bluetooth_pnp_property(self):
        device = NS(id="BTHENUM\\Audio", properties={
            batteries.BT_LEVEL: PropertyValue.create_uint8(78)})
        with patch("batteries.related_devices", AsyncMock(return_value=[device])):
            reading = await batteries.device_read(NS(name="Stereo", properties={}), None, [], 'headphones')
        self.assertEqual(reading, Battery("Stereo", 78, device_id=""))

    async def test_current_audio_endpoint_excludes_unrelated_battery(self):
        a, b = uuid.uuid4(), uuid.uuid4()
        def render(name, key):
            return NS(id=name, name=name, properties={
                batteries.CONTAINER: PropertyValue.create_guid(key)})
        mouse = render("Mouse", b)
        audio = render("Buds", a)
        for obj in (mouse, audio):
            obj.properties.update({batteries.BT_CONTAINER: obj.properties[batteries.CONTAINER],
                                   batteries.CONNECTED: PropertyValue.create_boolean(True)})
        with patch("batteries.Devices") as api:
            api.find_all_async = AsyncMock(return_value=[mouse, audio])
            peers = await batteries.bluetooth_peers([audio])
        self.assertEqual(set(peers), {a})

    async def test_unknown_level_and_ble_fallback(self):
        audio = NS(name="Buds", properties={})
        peers = [(batteries.BluetoothLEDevice, audio)]
        with patch("batteries.related_devices", AsyncMock(return_value=[])):
            with patch("batteries.ble_level", AsyncMock(return_value=None)):
                self.assertEqual(await batteries.device_read(audio, None, peers, "headphones"), Battery("Buds", device_id=""))
            with patch("batteries.ble_level", AsyncMock(return_value=33)):
                self.assertEqual(await batteries.device_read(audio, None, peers, "headphones"), Battery("Buds", 33, device_id=""))
            self.assertIsNone(await batteries.device_read(audio, None, [], "headphones"))

    def test_composite_devices_and_hub_duplicates(self):
        audio = NS(name="G733 headset")
        self.assertEqual(batteries.classify({"headphones": audio, "microphone": audio}, []),
                         "headphones")
        combo = {"keyboard": NS(name="HID"), "mouse": NS(name="HID")}
        self.assertEqual(batteries.classify(combo, [(None, NS(name="BT Keyboard"))]), "keyboard")
        self.assertEqual(batteries.classify(combo, [(None, NS(name="BT Mouse"))]), "mouse")
        self.assertIsNone(batteries.classify(combo, []))
        hub = Battery("Logitech G733", 50)
        self.assertEqual(batteries.combine([Battery("Logitech G733")], [hub]), (hub,))

    async def test_matching_mic_keyboard_and_mouse_never_shows_a_wired_device(self):
        groups, peers = {}, {}
        for i, kind in enumerate(("microphone", "keyboard", "mouse")):
            key = uuid.uuid4()
            groups[key] = {kind: NS(name=kind, id=kind, properties={})}
            peers[key] = [(None, NS(name=kind, properties={
                batteries.LIFE: PropertyValue.create_uint8(25 + i)}))]
        groups[uuid.uuid4()] = {"keyboard": NS(name="Wired", id="hid", properties={})}
        with patch("batteries.interfaces", AsyncMock(return_value=(groups, "default"))), \
             patch("batteries.bluetooth_peers", AsyncMock(return_value=peers)), \
             patch("batteries.related_devices", AsyncMock(return_value=[])):
            result = await batteries.windows_readings()
            self.assertEqual({i.kind: i.percent for i in result},
                             {"mouse": 27, "keyboard": 26, "microphone": 25})
