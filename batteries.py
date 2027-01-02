"""Battery readings for connected headsets, microphones, keyboards and mice. Nothing is paired or written to devices."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass, field, replace
import psutil
import json
import re
import uuid

from winsdk.windows.devices.bluetooth import BluetoothConnectionStatus, BluetoothDevice, BluetoothLEDevice
from winsdk.windows.devices.bluetooth.genericattributeprofile import (
    GattCharacteristicUuids, GattCommunicationStatus, GattServiceUuids,
)
from winsdk.windows.devices.enumeration import DeviceInformation as Devices, DeviceInformationKind as Kind
from winsdk.windows.foundation import IPropertyValue, Uri
from winsdk.windows.media.devices import AudioDeviceRole, MediaDevice
from winsdk.windows.networking.sockets import MessageWebSocket, SocketMessageType
from winsdk.windows.storage.streams import DataReader, DataWriter

CONTAINER = "System.Devices.ContainerId"
BT_CONTAINER = "System.Devices.Aep.ContainerId"
CONNECTED = "System.Devices.Aep.IsConnected"
LIFE = "System.Devices.BatteryLife"
BT_LEVEL = "{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2"
LOW_CHARGE = 20
DEVICE_NAMES = {"headphones": "Наушники", "microphone": "Микрофон",
                "mouse": "Мышь", "keyboard": "Клавиатура"}
REMINDERS = {"headphones": "Пора зарядить наушники", "microphone": "Пора зарядить микрофон",
             "mouse": "Пора зарядить мышь", "keyboard": "Пора зарядить клавиатуру"}
HUB_KINDS = {"HEADSET": "headphones", "MICROPHONE": "microphone", "MIC": "microphone",
             "MOUSE": "mouse", "KEYBOARD": "keyboard"}
INTERFACES = {"mouse": "378DE44C-56EF-11D1-BC8C-00A0C91405DD",
              "keyboard": "884B96C3-56EF-11D1-BC8C-00A0C91405DD"}


@dataclass(frozen=True)
class Battery:
    name: str
    percent: int | None = None
    charging: bool = False
    kind: str = "headphones"
    device_id: str = field(default="", repr=False)

    @property
    def key(self):
        return self.kind, self.device_id or self.name


def level(number):
    return number if type(number) is int and 0 <= number <= 100 else None


class ChargeReminder:
    """One warning per peripheral. Never queue stale readings during quiet mode."""
    def __init__(self):
        self.warned = set()
        self.pending = []
        self.current = None

    def observe(self, items):
        low = []
        for item in items:
            if level(item.percent) is None:
                continue
            # A dropped reading or a 20 -> 21 -> 20 fluctuation isn't a recharge.
            if item.charging or item.percent >= LOW_CHARGE + 5:
                self.warned.discard(item.key)
            elif item.percent <= LOW_CHARGE:
                low.append(item)
        self.pending = sorted((i for i in low if i.key not in self.warned),
                              key=lambda i: i.percent)
        if not any(i.key == self.current for i in low):
            self.current = None

    def take(self):
        if not self.pending:
            return None
        item = self.pending.pop(0)
        self.warned.add(item.key)
        self.current = item.key
        return item


def prop(device, name):
    item = device.properties.get(name)
    if item is not None:
        with suppress(Exception):
            value = IPropertyValue._from(item)
            if name in (CONTAINER, BT_CONTAINER):
                return value.get_guid()
            if name == CONNECTED:
                return value.get_boolean()
            return value.get_uint8()
    return None


def from_hub_state(device_id, state, name, kind):
    if (state.get("deviceId") != device_id or state.get("isBatteryRemoved")
            or state.get("batteryStateOfChargeSupport") == "STATE_OF_CHARGE_NOT_SUPPORTED"):
        return None
    value = level(state.get("percentage"))
    if value is not None:
        return Battery(name, value, state.get("charging") is True and not state.get("fullyCharged"),
                       kind, "hub:" + device_id)


async def hub_readings():
    """Only request status for active peripherals from the local Logitech G HUB agent."""
    ws = MessageWebSocket()
    ws.control.message_type = SocketMessageType.UTF8
    ws.control.supported_protocols.append("json")
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def incoming(_, args):
        with suppress(Exception):
            reader = args.get_data_reader()
            if 0 < reader.unconsumed_buffer_length <= 1024 * 1024:
                reply = json.loads(reader.read_string(reader.unconsumed_buffer_length))
                if isinstance(reply, dict):
                    loop.call_soon_threadsafe(queue.put_nowait, reply)

    async def get(path):
        nonce = uuid.uuid4().hex
        writer.write_string(json.dumps(dict(msgId=nonce, verb="GET", path=path)))
        await writer.store_async()
        while True:
            msg = await queue.get()
            if msg.get("msgId") == nonce and msg.get("path") == path:
                if msg.get("result", {}).get("code") != "SUCCESS":
                    return {}
                return msg.get("payload") or {}

    token = ws.add_message_received(incoming)
    writer = None
    try:
        await ws.connect_async(Uri("ws://127.0.0.1:9010"))
        writer = DataWriter(ws.output_stream)
        result = []
        for device in (await get("/devices/list")).get("deviceInfos", []):
            kind = HUB_KINDS.get(device.get("deviceType"))
            ident = device.get("id", "")
            if not kind or device.get("state") != "ACTIVE":
                continue
            if not isinstance(ident, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", ident):
                continue
            model = device.get("displayName") or device.get("deviceBaseModel") or DEVICE_NAMES[kind]
            name = " ".join(str(model).split())[:65]
            if not name.lower().startswith("logitech"):
                name = "Logitech " + name
            state = await get(f"/battery/{ident}/state")
            item = from_hub_state(ident, state, name, kind)
            if item:
                result.append(item)
        return result
    finally:
        ws.remove_message_received(token)
        if writer:
            with suppress(Exception):
                writer.detach_stream()
        ws.close()


async def ble_level(device):
    """Standard Battery Service 180F, only for a paired, connected device."""
    if not device.pairing.is_paired:
        return None
    client = await BluetoothLEDevice.from_id_async(device.id)
    if client is None:
        return None
    try:
        if client.connection_status != BluetoothConnectionStatus.CONNECTED:
            return None
        services = await client.get_gatt_services_for_uuid_async(GattServiceUuids.battery)
        if services.status != GattCommunicationStatus.SUCCESS:
            return None
        try:
            for service in services.services:
                chars = await service.get_characteristics_for_uuid_async(GattCharacteristicUuids.battery_level)
                if chars.status == GattCommunicationStatus.SUCCESS:
                    for characteristic in chars.characteristics:
                        result = await characteristic.read_value_async()
                        if result.status == GattCommunicationStatus.SUCCESS and result.value.length == 1:
                            return level(DataReader.from_buffer(result.value).read_byte())
        finally:
            for service in services.services:
                service.close()
    finally:
        client.close()


async def bluetooth_peers(outputs):
    """Join Bluetooth endpoints to device interfaces by container, never by enumeration order."""
    containers = {prop(d, CONTAINER) for d in outputs} - {None}
    found = {}
    for api in (BluetoothDevice, BluetoothLEDevice):
        with suppress(Exception):
            selector = api.get_device_selector_from_connection_status(BluetoothConnectionStatus.CONNECTED)
            items = await Devices.find_all_async(
                selector, [BT_CONTAINER, CONNECTED, LIFE, BT_LEVEL], Kind.ASSOCIATION_ENDPOINT)
            for item in items:
                container = prop(item, BT_CONTAINER)
                if container in containers and prop(item, CONNECTED) is True:
                    found.setdefault(container, []).append((api, item))
    return found


async def related_devices(container):
    if not isinstance(container, uuid.UUID):
        return []
    with suppress(Exception):
        return list(await Devices.find_all_async(
            f'{CONTAINER}:="{{{container}}}"', [LIFE, BT_LEVEL], Kind.DEVICE))
    return []


async def device_read(output, container, peers, kind):
    """Match only the relevant device. A wired device without battery data stays hidden."""
    name = next((p.name for _, p in peers if p.name), output.name)
    name = " ".join(name.split())[:80] or DEVICE_NAMES[kind]
    device = Battery(name, kind=kind, device_id=str(container or ""))
    related = await related_devices(container)
    bluetooth = bool(peers) or any(
        d.id.upper().startswith(("BTHENUM\\", "BTHLEDEVICE\\", "BTHHFENUM\\"))
        for d in related)
    items = [output] + [p for _, p in peers] + related
    for source in items:
        for field_name in (BT_LEVEL, LIFE):
            value = level(prop(source, field_name))
            if value is not None:
                return replace(device, percent=value)
    for api, peer in peers:
        if api is BluetoothLEDevice:
            with suppress(Exception):
                result = await asyncio.wait_for(ble_level(peer), 3)
                if result is not None:
                    return replace(device, percent=result)
    if kind == "headphones" and (bluetooth or "g733" in name.lower()):
        return replace(device, name="Logitech G733") if "g733" in name.lower() else device
    return None


async def interfaces():
    selectors = {"headphones": MediaDevice.get_audio_render_selector(),
                 "microphone": MediaDevice.get_audio_capture_selector()}
    for kind, guid in INTERFACES.items():
        selectors[kind] = (f'System.Devices.InterfaceClassGuid:="{{{guid}}}" AND '
                           'System.Devices.InterfaceEnabled:=System.StructuredQueryType.Boolean#True')
    groups = {}
    default = MediaDevice.get_default_audio_render_id(AudioDeviceRole.DEFAULT)
    for kind, selector in selectors.items():
        with suppress(Exception):
            for d in await Devices.find_all_async(selector, [CONTAINER, LIFE, BT_LEVEL]):
                key = prop(d, CONTAINER)
                if key is not None and key.int:
                    group = groups.setdefault(key, {})
                    if kind not in group or d.id == default:
                        group[kind] = d
    return groups, default


def classify(group, peers):
    # A headset exposes both playback and capture. Gaming mice often also
    # expose keyboard interfaces for shortcuts. Use a single icon per container.
    if "headphones" in group:
        return "headphones"
    if "microphone" in group:
        return "microphone"
    if "mouse" in group and "keyboard" in group:
        names = [p.name for _, p in peers] + [d.name for d in group.values()]
        for name in names:
            if re.search(r"mouse|мышь", name, re.I):
                return "mouse"
            if re.search(r"keyboard|клавиатура", name, re.I):
                return "keyboard"
        return None
    return next(iter(group))


async def windows_readings():
    groups, default = await interfaces()
    peers = await bluetooth_peers([next(iter(g.values())) for g in groups.values()])
    pending = []
    ordered = sorted(groups.items(), key=lambda pair: not any(
        d.id == default for d in pair[1].values()))
    for key, group in ordered:
        matches = peers.get(key, [])
        kind = classify(group, matches)
        if kind:
            pending.append(device_read(group[kind], key, matches, kind))
    results = await asyncio.gather(*pending, return_exceptions=True)
    return [item for item in results if isinstance(item, Battery)]


def combine(windows, hub):
    def canonical(name):
        return re.sub(r"[^a-z0-9а-я]", "", name.casefold().replace("logitech", ""))
    def duplicate(item):
        name = canonical(item.name)
        return any(other.kind == item.kind and canonical(other.name)
                   and canonical(other.name) in name for other in hub)
    result = [item for item in windows if not duplicate(item)] + hub
    order = list(DEVICE_NAMES)
    return tuple(sorted(result, key=lambda x: (order.index(x.kind), x.percent is None)))


async def read():
    async def logitech():
        if any((p.info["name"] or "").lower() == "lghub_agent.exe"
               for p in psutil.process_iter(["name"])):
            return await asyncio.wait_for(hub_readings(), 3)
        return []

    win, hub = await asyncio.gather(asyncio.wait_for(windows_readings(), 6),
                                    logitech(), return_exceptions=True)
    return combine(win if isinstance(win, list) else [], hub if isinstance(hub, list) else [])
