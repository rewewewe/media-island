"""Battery readings for active sound outputs. Nothing is paired or written to devices."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Headset:
    name: str
    percent: int | None = None
    charging: bool = False


def level(number):
    return number if type(number) is int and 0 <= number <= 100 else None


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


def from_hub_state(device_id, state):
    if (state.get("deviceId") != device_id or state.get("isBatteryRemoved")
            or state.get("batteryStateOfChargeSupport") == "STATE_OF_CHARGE_NOT_SUPPORTED"):
        return None
    value = level(state.get("percentage"))
    if value is not None:
        return Headset("Logitech G733", value,
                       state.get("charging") is True and not state.get("fullyCharged"))


async def g733():
    """Only GET the known headset's state from the local Logitech G HUB agent."""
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
        for device in (await get("/devices/list")).get("deviceInfos", []):
            if device.get("state") != "ACTIVE" or device.get("deviceType") != "HEADSET":
                continue
            model = device.get("deviceBaseModel") or device.get("deviceModel", "")
            if str(model).lower().split("_")[0] != "g733":
                continue
            ident = device.get("id", "")
            if isinstance(ident, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", ident):
                return from_hub_state(ident, await get(f"/battery/{ident}/state"))
    finally:
        ws.remove_message_received(token)
        if writer:
            with suppress(Exception):
                writer.detach_stream()
        ws.close()


async def ble_level(device):
    """Standard Battery Service 180F, only for a paired, connected audio device."""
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


async def bluetooth_outputs(outputs):
    """Join Bluetooth endpoints to audio renderers by container, never by enumeration order."""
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


async def bluetooth_read(output, container, peers):
    name = next((p.name for _, p in peers if p.name), output.name)
    name = " ".join(name.split())[:80] or "Bluetooth"
    related = await related_devices(container)
    if not peers and not any(d.id.upper().startswith(("BTHENUM\\", "BTHLEDEVICE\\", "BTHHFENUM\\"))
                             for d in related):
        return None
    items = [output] + [p for _, p in peers] + related
    for device in items:
        for field in (BT_LEVEL, LIFE):
            value = level(prop(device, field))
            if value is not None:
                return Headset(name, value)
    for api, peer in peers:
        if api is BluetoothLEDevice:
            with suppress(Exception):
                result = await asyncio.wait_for(ble_level(peer), 3)
                if result is not None:
                    return Headset(name, result)
    return Headset(name)


async def read():
    outputs = list(await Devices.find_all_async(MediaDevice.get_audio_render_selector(),
                                                 [CONTAINER, LIFE, BT_LEVEL]))
    default = MediaDevice.get_default_audio_render_id(AudioDeviceRole.DEFAULT)
    primary = next((d for d in outputs if d.id.casefold() == (default or "").casefold()), None)
    logitech = next((d for d in outputs if "g733" in d.name.lower()), None)
    if primary is not None and primary is logitech:
        with suppress(Exception):
            return await asyncio.wait_for(g733(), 3) or Headset("Logitech G733")
        return Headset("Logitech G733")
    devices = await bluetooth_outputs(outputs)
    if primary is not None:
        key = prop(primary, CONTAINER)
        reading = await bluetooth_read(primary, key, devices.get(key, []))
        if reading:
            return reading
    if len(devices) == 1:
        key, peers = next(iter(devices.items()))
        output = next(d for d in outputs if prop(d, CONTAINER) == key)
        return await bluetooth_read(output, key, peers)
    if logitech is not None and not devices:
        return await asyncio.wait_for(g733(), 3)
    return None
