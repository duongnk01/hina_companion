"""Shared Home Assistant test stubs and WS dispatcher for Hina Companion unit tests."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from typing import Any

COMPONENT_ROOT = Path(__file__).resolve().parents[1]
if str(COMPONENT_ROOT) not in sys.path:
    sys.path.insert(0, str(COMPONENT_ROOT))


def _install_aiohttp_stub() -> None:
    """Install a lightweight aiohttp.web stub when aiohttp is not installed."""
    if "aiohttp" in sys.modules or importlib.util.find_spec("aiohttp") is not None:
        return

    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.__path__ = []
    web_mod = types.ModuleType("aiohttp.web")

    class StreamResponse:
        def __init__(
            self,
            *,
            status: int = 200,
            headers: dict[str, str] | None = None,
        ) -> None:
            self.status = status
            self.headers = dict(headers or {})

    class Response(StreamResponse):
        def __init__(
            self,
            *,
            status: int = 200,
            headers: dict[str, str] | None = None,
            body: bytes = b"",
            text: str | None = None,
            content_type: str | None = None,
        ) -> None:
            merged_headers = dict(headers or {})
            if content_type is not None:
                if any(k.lower() == "content-type" for k in merged_headers):
                    raise ValueError(
                        "Cannot specify both content_type and Content-Type in headers"
                    )
                merged_headers["Content-Type"] = content_type
            super().__init__(status=status, headers=merged_headers)
            self.body = text.encode("utf-8") if text is not None else body

    class FileResponse(StreamResponse):
        def __init__(
            self,
            path: str | Path,
            *,
            status: int = 200,
            headers: dict[str, str] | None = None,
        ) -> None:
            super().__init__(status=status, headers=headers)
            self.path = Path(path)
            self._path = self.path

    class Request:
        def __init__(
            self,
            *,
            app: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
        ) -> None:
            self.app = app or {}
            self.headers = headers or {}

    def json_response(
        data: Any,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> Response:
        merged_headers = {"Content-Type": "application/json", **dict(headers or {})}
        return Response(
            status=status,
            headers=merged_headers,
            body=json.dumps(data, ensure_ascii=False).encode("utf-8"),
        )

    web_mod.StreamResponse = StreamResponse
    web_mod.Response = Response
    web_mod.FileResponse = FileResponse
    web_mod.Request = Request
    web_mod.json_response = json_response
    aiohttp_mod.web = web_mod

    sys.modules["aiohttp"] = aiohttp_mod
    sys.modules["aiohttp.web"] = web_mod


def _install_voluptuous_stub() -> None:
    """Install a lightweight voluptuous stub when voluptuous is not installed."""
    if "voluptuous" in sys.modules or importlib.util.find_spec("voluptuous") is not None:
        return

    vol_mod = types.ModuleType("voluptuous")

    class Invalid(Exception):
        """Validation error."""

    class _Marker:
        def __init__(self, key: str, default: Any = ...) -> None:
            self.schema = key
            self.default = default

    class Required(_Marker):
        pass

    class Optional(_Marker):
        pass

    class _AnyValidator:
        def __init__(self, *validators: Any) -> None:
            self.validators = validators

        def matches(self, value: Any) -> bool:
            for v in self.validators:
                if v is None and value is None:
                    return True
                if isinstance(v, type) and isinstance(value, v):
                    return True
                if isinstance(v, str) and value == v:
                    return True
            return False

    def AnyValidator(*validators: Any) -> _AnyValidator:
        return _AnyValidator(*validators)

    class _InValidator:
        def __init__(self, container: Any) -> None:
            self.container = container

        def matches(self, value: Any) -> bool:
            return value in self.container

    def InValidator(container: Any) -> _InValidator:
        return _InValidator(container)

    class Schema:
        def __init__(self, schema: dict[Any, Any]) -> None:
            self.schema = schema

        def __call__(self, data: dict[str, Any]) -> dict[str, Any]:
            if not isinstance(data, dict):
                raise Invalid("Expected dict")
            validated = dict(data)
            for marker, expected_type in self.schema.items():
                key = marker.schema if isinstance(marker, _Marker) else marker
                if key not in validated:
                    if isinstance(marker, Required):
                        raise Invalid(f"Missing required key: {key}")
                    if isinstance(marker, Optional) and marker.default is not ...:
                        validated[key] = marker.default() if callable(marker.default) else marker.default
                    continue

                value = validated[key]
                if isinstance(expected_type, _AnyValidator):
                    if not expected_type.matches(value):
                        raise Invalid(f"Key {key} failed Any validation")
                elif isinstance(expected_type, _InValidator):
                    if not expected_type.matches(value):
                        raise Invalid(f"Key {key} failed In validation")
                elif isinstance(expected_type, list):
                    if not isinstance(value, list):
                        raise Invalid(f"Key {key} expected list, got {type(value).__name__}")
                elif isinstance(expected_type, type) and not isinstance(value, expected_type):
                    raise Invalid(
                        f"Key {key} expected {expected_type.__name__}, got {type(value).__name__}"
                    )
                elif isinstance(expected_type, str) and value != expected_type:
                    raise Invalid(f"Key {key} expected {expected_type!r}, got {value!r}")
            return validated

    vol_mod.Invalid = Invalid
    vol_mod.Required = Required
    vol_mod.Optional = Optional
    vol_mod.Any = AnyValidator
    vol_mod.In = InValidator
    vol_mod.Schema = Schema
    sys.modules["voluptuous"] = vol_mod


def _install_cryptography_stub() -> None:
    """Install a lightweight cryptography stub when cryptography is not installed."""
    if "cryptography" in sys.modules or importlib.util.find_spec("cryptography") is not None:
        return

    crypto_mod = types.ModuleType("cryptography")
    hazmat = types.ModuleType("cryptography.hazmat")
    prims = types.ModuleType("cryptography.hazmat.primitives")
    hashes_mod = types.ModuleType("cryptography.hazmat.primitives.hashes")
    ser_mod = types.ModuleType("cryptography.hazmat.primitives.serialization")
    asym = types.ModuleType("cryptography.hazmat.primitives.asymmetric")
    pad_mod = types.ModuleType("cryptography.hazmat.primitives.asymmetric.padding")

    class _FakePrivKey:
        def sign(self, data: bytes, pad: Any, hash_alg: Any) -> bytes:
            return b"fake-rsa-signature"

    hashes_mod.SHA256 = lambda: "sha256"
    ser_mod.load_pem_private_key = lambda data, password=None: _FakePrivKey()
    pad_mod.PKCS1v15 = lambda: "pkcs1v15"

    prims.hashes = hashes_mod
    prims.serialization = ser_mod
    asym.padding = pad_mod
    prims.asymmetric = asym
    hazmat.primitives = prims
    crypto_mod.hazmat = hazmat

    sys.modules["cryptography"] = crypto_mod
    sys.modules["cryptography.hazmat"] = hazmat
    sys.modules["cryptography.hazmat.primitives"] = prims
    sys.modules["cryptography.hazmat.primitives.hashes"] = hashes_mod
    sys.modules["cryptography.hazmat.primitives.serialization"] = ser_mod
    sys.modules["cryptography.hazmat.primitives.asymmetric"] = asym
    sys.modules["cryptography.hazmat.primitives.asymmetric.padding"] = pad_mod


def _install_homeassistant_stubs() -> None:
    """Install lightweight Home Assistant stubs when homeassistant is not installed."""
    if "homeassistant" in sys.modules or importlib.util.find_spec("homeassistant") is not None:
        return

    import voluptuous as vol

    ha_mod = types.ModuleType("homeassistant")
    ha_mod.__path__ = []

    # homeassistant.core
    core_mod = types.ModuleType("homeassistant.core")

    class _ConfigStub:
        def __init__(
            self,
            location_name: str = "Sora Test Home",
            config_dir: str | Path | None = None,
        ) -> None:
            self.location_name = location_name
            self._temp_dir = (
                tempfile.TemporaryDirectory() if config_dir is None else None
            )
            self.config_dir = (
                Path(self._temp_dir.name)
                if self._temp_dir is not None
                else Path(config_dir)
            )

        def path(self, *parts: str) -> str:
            return str(self.config_dir.joinpath(*parts))

    class _HttpStub:
        def __init__(self) -> None:
            self.views: list[Any] = []

        def register_view(self, view: Any) -> None:
            self.views.append(view)

    @dataclass
    class _StateObjStub:
        entity_id: str
        state: str
        attributes: dict[str, Any] = field(default_factory=dict)

    class _StatesStub:
        def __init__(self) -> None:
            self._states: dict[str, _StateObjStub] = {}

        def get(self, entity_id: str) -> _StateObjStub | None:
            return self._states.get(entity_id)

        def async_set(
            self,
            entity_id: str,
            state: str,
            attributes: dict[str, Any] | None = None,
        ) -> None:
            self._states[entity_id] = _StateObjStub(
                entity_id=entity_id,
                state=state,
                attributes=dict(attributes or {}),
            )

        def async_all(self, domain_filter: str | list[str] | None = None) -> list[_StateObjStub]:
            if domain_filter is None:
                return list(self._states.values())
            domains = {domain_filter} if isinstance(domain_filter, str) else set(domain_filter)
            return [
                state
                for eid, state in self._states.items()
                if eid.split(".", 1)[0] in domains
            ]

        def set(
            self,
            entity_id: str,
            state: str,
            attributes: dict[str, Any] | None = None,
        ) -> _StateObjStub:
            self.async_set(entity_id, state, attributes)
            return self._states[entity_id]

    @dataclass
    class Event:
        event_type: str
        data: dict[str, Any] = field(default_factory=dict)
        context: Any = None

    @dataclass
    class ServiceCall:
        data: dict[str, Any] = field(default_factory=dict)

    class _BusStub:
        def __init__(self) -> None:
            self.listeners: dict[str, list[Any]] = {}
            self.events: list[tuple[str, dict[str, Any]]] = []

        def async_listen(self, event_type: str, cb: Any):
            listeners = self.listeners.setdefault(event_type, [])
            listeners.append(cb)

            def _unsub() -> None:
                if cb in listeners:
                    listeners.remove(cb)

            return _unsub

        def async_fire(
            self,
            event_type: str,
            event_data: dict[str, Any] | None = None,
            context: Any = None,
        ) -> None:
            payload = dict(event_data or {})
            self.events.append((event_type, payload))
            event = Event(event_type=event_type, data=payload, context=context)
            for cb in list(self.listeners.get(event_type, [])):
                res = cb(event)
                if asyncio.iscoroutine(res):
                    asyncio.create_task(res)

    class _ServicesStub:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict[str, Any]]] = []
            self.registered: dict[tuple[str, str], Any] = {}
            self.responses: dict[tuple[str, str], Any] = {}

        def async_register(
            self,
            domain: str,
            service: str,
            handler: Any,
            schema: Any = None,
        ) -> None:
            self.registered[(domain, service)] = handler

        def async_remove(self, domain: str, service: str) -> None:
            self.registered.pop((domain, service), None)

        async def async_call(
            self,
            domain: str,
            service: str,
            service_data: dict[str, Any] | None = None,
            blocking: bool = False,
            target: dict[str, Any] | None = None,
            return_response: bool = False,
        ) -> Any:
            data = dict(service_data or {})
            self.calls.append((domain, service, data))
            if return_response:
                responder = self.responses.get((domain, service))
                if callable(responder):
                    return responder(data)
                return responder
            return None

    class _ConfigEntriesStub:
        def __init__(self, hass: HomeAssistant) -> None:
            self._hass = hass
            self.loaded_platforms: set[str] = set()

        async def async_forward_entry_setups(
            self,
            entry: ConfigEntry,
            platforms: Any,
        ) -> None:
            dr_stub = sys.modules["homeassistant.helpers.device_registry"].async_get(self._hass)
            er_stub = sys.modules["homeassistant.helpers.entity_registry"].async_get(self._hass)
            for platform in platforms:
                if platform in self.loaded_platforms:
                    continue
                self.loaded_platforms.add(platform)
                mod = importlib.import_module(f"custom_components.{entry.domain}.{platform}")

                def _make_add_entities(plat_name: str):
                    def _add_entities(new_entities: Any) -> None:
                        for ent in new_entities:
                            ent.hass = self._hass
                            ent.platform = plat_name
                            if not getattr(ent, "entity_id", None):
                                raw_uid = getattr(ent, "_attr_unique_id", None) or f"{id(ent)}"
                                ent.entity_id = f"{plat_name}.{raw_uid.lower()}"
                            dev_info = getattr(ent, "device_info", None) or getattr(
                                ent, "_attr_device_info", None
                            )
                            dev_id = None
                            if isinstance(dev_info, dict) and dev_info.get("identifiers"):
                                dev_entry = dr_stub.async_get_or_create(
                                    config_entry_id=entry.entry_id,
                                    **dev_info,
                                )
                                dev_id = dev_entry.id
                            er_stub.async_get_or_create(
                                plat_name,
                                entry.domain,
                                getattr(ent, "_attr_unique_id", ent.entity_id),
                                device_id=dev_id,
                                suggested_entity_id=ent.entity_id,
                            )
                            self._hass._entities[ent.entity_id] = ent
                            self._hass.async_create_task(ent.async_added_to_hass())

                    return _add_entities

                await mod.async_setup_entry(
                    self._hass, entry, _make_add_entities(platform)
                )

        async def async_unload_platforms(
            self,
            entry: ConfigEntry,
            platforms: Any,
        ) -> bool:
            for cb in list(getattr(entry, "_unload_callbacks", [])):
                cb()
            entry._unload_callbacks.clear()
            for platform in platforms:
                self.loaded_platforms.discard(platform)
            return True

    class HomeAssistant:
        def __init__(
            self,
            *,
            location_name: str = "Sora Test Home",
            instance_id: str = "test-instance-1234",
            config_dir: str | Path | None = None,
        ) -> None:
            self.data: dict[str, Any] = {}
            self.config = _ConfigStub(
                location_name=location_name,
                config_dir=config_dir,
            )
            self.http = _HttpStub()
            self.bus = _BusStub()
            self.services = _ServicesStub()
            self.states = _StatesStub()
            self.config_entries = _ConfigEntriesStub(self)
            self._storage: dict[str, Any] = {}
            self._instance_id = instance_id
            self._entries: list[Any] = []
            self._entities: dict[str, Any] = {}
            self._dispatchers: dict[str, list[Any]] = {}
            self._area_registry: Any = None
            self._device_registry: Any = None
            self._entity_registry: Any = None
            self._scheduled_timers: list[tuple[Any, Any]] = []
            self._time_change_listeners: list[tuple[dict[str, Any], Any]] = []

        async def async_add_executor_job(self, target: Any, *args: Any) -> Any:
            return target(*args)

        def async_create_task(self, coro: Any) -> Any:
            try:
                loop = asyncio.get_running_loop()
                return loop.create_task(coro)
            except RuntimeError:
                return None

    core_mod.HomeAssistant = HomeAssistant
    core_mod.State = _StateObjStub
    core_mod.Event = Event
    core_mod.ServiceCall = ServiceCall
    core_mod.callback = lambda func: func

    # homeassistant.config_entries
    ce_mod = types.ModuleType("homeassistant.config_entries")
    ce_mod.ConfigFlowResult = dict[str, Any]

    class AbortFlow(Exception):
        def __init__(self, reason: str) -> None:
            self.reason = reason
            super().__init__(reason)

    class ConfigEntry:
        def __init__(
            self,
            *,
            entry_id: str = "entry-1",
            domain: str = "hina_companion",
            title: str = "Hina Companion",
            data: dict[str, Any] | None = None,
            unique_id: str | None = "hina_companion",
        ) -> None:
            self.entry_id = entry_id
            self.domain = domain
            self.title = title
            self.data = data or {}
            self.unique_id = unique_id
            self._unload_callbacks: list[Any] = []

        def async_on_unload(self, func: Any) -> None:
            self._unload_callbacks.append(func)

    class ConfigFlow:
        _flow_domain: str = ""

        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            if domain is not None:
                cls._flow_domain = domain

        def __init__(self) -> None:
            self.hass: HomeAssistant | None = None
            self._unique_id: str | None = None

        def _async_current_entries(self) -> list[ConfigEntry]:
            if self.hass is None:
                return []
            return [
                entry
                for entry in self.hass._entries
                if entry.domain == self._flow_domain
            ]

        async def async_set_unique_id(self, unique_id: str) -> None:
            self._unique_id = unique_id

        def _abort_if_unique_id_configured(self) -> None:
            for entry in self._async_current_entries():
                if entry.unique_id == self._unique_id:
                    raise AbortFlow("already_configured")

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": "abort", "reason": reason}

        def async_create_entry(
            self, *, title: str, data: dict[str, Any]
        ) -> dict[str, Any]:
            entry = ConfigEntry(
                entry_id=f"entry-{len(self.hass._entries) + 1}" if self.hass else "entry-1",
                domain=self._flow_domain,
                title=title,
                data=data,
                unique_id=self._unique_id,
            )
            if self.hass is not None:
                self.hass._entries.append(entry)
            return {
                "type": "create_entry",
                "title": title,
                "data": data,
                "result": entry,
            }

        def async_show_form(self, *, step_id: str) -> dict[str, Any]:
            return {"type": "form", "step_id": step_id}

    ce_mod.AbortFlow = AbortFlow
    ce_mod.ConfigEntry = ConfigEntry
    ce_mod.ConfigFlow = ConfigFlow

    # homeassistant.helpers
    helpers_mod = types.ModuleType("homeassistant.helpers")
    helpers_mod.__path__ = []

    instance_id_mod = types.ModuleType("homeassistant.helpers.instance_id")

    async def async_get_instance_id(hass: HomeAssistant) -> str:
        return hass._instance_id

    instance_id_mod.async_get = async_get_instance_id

    storage_mod = types.ModuleType("homeassistant.helpers.storage")

    class Store:
        def __init__(self, hass: HomeAssistant, version: int, key: str) -> None:
            self._hass = hass
            self._version = version
            self._key = key

        async def async_load(self) -> Any:
            raw = self._hass._storage.get(self._key)
            if raw is None:
                return None
            return json.loads(raw)

        async def async_save(self, data: Any) -> None:
            self._hass._storage[self._key] = json.dumps(data, ensure_ascii=False)

        async def async_remove(self) -> None:
            self._hass._storage.pop(self._key, None)

    storage_mod.Store = Store

    # homeassistant.components.websocket_api
    components_mod = types.ModuleType("homeassistant.components")
    components_mod.__path__ = []

    ws_mod = types.ModuleType("homeassistant.components.websocket_api")
    ws_mod.DOMAIN = "websocket_api"

    class ActiveConnection:
        def __init__(self, user_id: str = "ha_user_1", *, is_admin: bool = True) -> None:
            self.user = types.SimpleNamespace(id=user_id, name="Test Admin", is_admin=is_admin)
            self.responses: list[dict[str, Any]] = []
            self.results: list[tuple[int, Any]] = []
            self.errors: list[tuple[int, str, str]] = []

        def send_result(self, msg_id: int, payload: Any = None) -> None:
            self.results.append((msg_id, payload))
            self.responses.append(
                {"id": msg_id, "type": "result", "success": True, "result": payload}
            )

        def send_error(self, msg_id: int, code: str, message: str) -> None:
            self.errors.append((msg_id, code, message))
            self.responses.append(
                {
                    "id": msg_id,
                    "type": "result",
                    "success": False,
                    "error": {"code": code, "message": message},
                }
            )

    def websocket_command(schema: dict[Any, Any]):
        def decorator(func):
            cmd_type = None
            for key, value in schema.items():
                key_name = getattr(key, "schema", key)
                if key_name == "type" and isinstance(value, str):
                    cmd_type = value
                    break
            func._ws_schema = vol.Schema(schema)
            func._ws_command = cmd_type
            return func

        return decorator

    def async_response(func):
        return func

    def async_register_command(hass: HomeAssistant, handler: Any) -> None:
        handlers = hass.data.setdefault(ws_mod.DOMAIN, {})
        handlers[handler._ws_command] = handler

    ws_mod.ActiveConnection = ActiveConnection
    ws_mod.websocket_command = websocket_command
    ws_mod.async_response = async_response
    ws_mod.require_admin = lambda func: func
    ws_mod.async_register_command = async_register_command

    http_mod = types.ModuleType("homeassistant.components.http")
    KEY_HASS = object()

    class HomeAssistantView:
        url: str = ""
        name: str = ""
        requires_auth: bool = True

    http_mod.HomeAssistantView = HomeAssistantView
    http_mod.KEY_HASS = KEY_HASS

    # homeassistant.const
    const_mod = types.ModuleType("homeassistant.const")
    const_mod.ATTR_TEMPERATURE = "temperature"
    const_mod.EVENT_STATE_CHANGED = "state_changed"
    const_mod.PERCENTAGE = "%"

    class EntityCategory:
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    const_mod.EntityCategory = EntityCategory

    class UnitOfTemperature:
        CELSIUS = "°C"

    const_mod.UnitOfTemperature = UnitOfTemperature

    # homeassistant.helpers.device_registry
    dr_mod = types.ModuleType("homeassistant.helpers.device_registry")

    @dataclass
    class DeviceEntry:
        id: str
        identifiers: set[tuple[str, str]]
        name: str | None = None
        name_by_user: str | None = None
        manufacturer: str | None = None
        model: str | None = None
        via_device_id: str | None = None
        area_id: str | None = None
        config_entries: set[str] = field(default_factory=set)

    def DeviceInfo(**kwargs: Any) -> dict[str, Any]:
        return dict(kwargs)

    class _DeviceRegistryStub:
        def __init__(self) -> None:
            self.devices: dict[str, DeviceEntry] = {}
            self._seq = 0

        def async_get(self, device_id: str) -> DeviceEntry | None:
            return self.devices.get(device_id)

        def async_get_device(
            self,
            *,
            identifiers: set[tuple[str, str]] | None = None,
        ) -> DeviceEntry | None:
            if not identifiers:
                return None
            for dev in self.devices.values():
                if dev.identifiers & identifiers:
                    return dev
            return None

        def async_get_or_create(
            self,
            *,
            config_entry_id: str | None = None,
            identifiers: set[tuple[str, str]],
            name: str | None = None,
            manufacturer: str | None = None,
            model: str | None = None,
            via_device: tuple[str, str] | None = None,
            **kwargs: Any,
        ) -> DeviceEntry:
            existing = self.async_get_device(identifiers=identifiers)
            via_id = None
            if via_device is not None:
                parent = self.async_get_device(identifiers={via_device})
                if parent is not None:
                    via_id = parent.id
            if existing is not None:
                if name is not None:
                    existing.name = name
                if manufacturer is not None:
                    existing.manufacturer = manufacturer
                if model is not None:
                    existing.model = model
                if via_id is not None:
                    existing.via_device_id = via_id
                if config_entry_id:
                    existing.config_entries.add(config_entry_id)
                return existing

            self._seq += 1
            dev_id = f"ha_dev_{self._seq}"
            entry = DeviceEntry(
                id=dev_id,
                identifiers=set(identifiers),
                name=name,
                manufacturer=manufacturer,
                model=model,
                via_device_id=via_id,
                config_entries={config_entry_id} if config_entry_id else set(),
            )
            self.devices[dev_id] = entry
            return entry

        def async_update_device(
            self,
            device_id: str,
            *,
            area_id: str | None = None,
        ) -> DeviceEntry | None:
            dev = self.devices.get(device_id)
            if dev is not None:
                dev.area_id = area_id
            return dev

        def async_remove_device(self, device_id: str) -> None:
            self.devices.pop(device_id, None)

    def dr_async_get(hass: HomeAssistant) -> _DeviceRegistryStub:
        if hass._device_registry is None:
            hass._device_registry = _DeviceRegistryStub()
        return hass._device_registry

    dr_mod.DeviceEntry = DeviceEntry
    dr_mod.DeviceInfo = DeviceInfo
    dr_mod.async_get = dr_async_get

    # homeassistant.helpers.entity_registry
    er_mod = types.ModuleType("homeassistant.helpers.entity_registry")

    @dataclass
    class _EntityEntryStub:
        entity_id: str
        platform: str
        domain: str
        unique_id: str
        device_id: str | None = None
        area_id: str | None = None
        device_class: str | None = None
        original_device_class: str | None = None
        translation_key: str | None = None

    class _EntityRegistryStub:
        def __init__(self) -> None:
            self.entities: dict[str, _EntityEntryStub] = {}

        def async_get(self, entity_id: str) -> _EntityEntryStub | None:
            return self.entities.get(entity_id)

        def async_get_or_create(
            self,
            domain: str,
            platform: str,
            unique_id: str,
            *,
            device_id: str | None = None,
            suggested_entity_id: str | None = None,
            suggested_object_id: str | None = None,
            area_id: str | None = None,
            device_class: str | None = None,
            original_device_class: str | None = None,
            translation_key: str | None = None,
        ) -> _EntityEntryStub:
            eid = suggested_entity_id or (
                f"{domain}.{suggested_object_id.lower()}"
                if suggested_object_id
                else f"{domain}.{unique_id.lower()}"
            )
            entry = _EntityEntryStub(
                entity_id=eid,
                platform=platform,
                domain=domain,
                unique_id=unique_id,
                device_id=device_id,
                area_id=area_id,
                device_class=device_class,
                original_device_class=original_device_class,
                translation_key=translation_key,
            )
            self.entities[eid] = entry
            return entry

        def async_remove(self, entity_id: str) -> None:
            self.entities.pop(entity_id, None)

    def er_async_get(hass: HomeAssistant) -> _EntityRegistryStub:
        if hass._entity_registry is None:
            hass._entity_registry = _EntityRegistryStub()
        return hass._entity_registry

    def er_async_entries_for_device(
        reg: _EntityRegistryStub,
        device_id: str,
        include_disabled_entities: bool = False,
    ) -> list[_EntityEntryStub]:
        return [e for e in reg.entities.values() if e.device_id == device_id]

    er_mod.async_get = er_async_get
    er_mod.async_entries_for_device = er_async_entries_for_device

    # homeassistant.helpers.area_registry
    ar_mod = types.ModuleType("homeassistant.helpers.area_registry")

    @dataclass
    class AreaEntry:
        id: str
        name: str

    class _AreaRegistryStub:
        def __init__(self) -> None:
            self.areas: dict[str, AreaEntry] = {}

        def async_get_area(self, area_id: str) -> AreaEntry | None:
            return self.areas.get(area_id)

        def async_get_or_create(self, name: str) -> AreaEntry:
            clean_name = name.strip()
            for area in self.areas.values():
                if area.name.strip().lower() == clean_name.lower():
                    return area
            slug = clean_name.lower().replace(" ", "_") or "area"
            candidate = slug
            suffix = 2
            while candidate in self.areas:
                candidate = f"{slug}_{suffix}"
                suffix += 1
            entry = AreaEntry(id=candidate, name=clean_name)
            self.areas[candidate] = entry
            return entry

    def ar_async_get(hass: HomeAssistant) -> _AreaRegistryStub:
        if hass._area_registry is None:
            hass._area_registry = _AreaRegistryStub()
        return hass._area_registry

    ar_mod.AreaEntry = AreaEntry
    ar_mod.async_get = ar_async_get

    # homeassistant.helpers.event
    ev_mod = types.ModuleType("homeassistant.helpers.event")

    def async_call_later(hass: HomeAssistant, delay: Any, action: Any):
        item = (delay, action)
        hass._scheduled_timers.append(item)

        def _cancel() -> None:
            if item in hass._scheduled_timers:
                hass._scheduled_timers.remove(item)

        return _cancel

    ev_mod.async_call_later = async_call_later

    def async_track_time_change(
        hass: HomeAssistant,
        action: Any,
        hour: Any = None,
        minute: Any = None,
        second: Any = None,
    ):
        item = ({"hour": hour, "minute": minute, "second": second}, action)
        hass._time_change_listeners.append(item)

        def _cancel() -> None:
            if item in hass._time_change_listeners:
                hass._time_change_listeners.remove(item)

        return _cancel

    ev_mod.async_track_time_change = async_track_time_change

    # homeassistant.util.dt
    util_mod = types.ModuleType("homeassistant.util")
    dt_mod = types.ModuleType("homeassistant.util.dt")

    def _dt_now() -> Any:
        from datetime import datetime
        return datetime.now().astimezone()

    dt_mod.now = _dt_now
    util_mod.dt = dt_mod

    # homeassistant.helpers.dispatcher
    disp_mod = types.ModuleType("homeassistant.helpers.dispatcher")

    def async_dispatcher_connect(hass: HomeAssistant, signal: str, target: Any):
        listeners = hass._dispatchers.setdefault(signal, [])
        listeners.append(target)

        def _unsub() -> None:
            if target in listeners:
                listeners.remove(target)

        return _unsub

    def async_dispatcher_send(hass: HomeAssistant, signal: str, *args: Any) -> None:
        for target in list(hass._dispatchers.get(signal, [])):
            target(*args)

    disp_mod.async_dispatcher_connect = async_dispatcher_connect
    disp_mod.async_dispatcher_send = async_dispatcher_send

    # homeassistant.helpers.entity_platform
    ep_mod = types.ModuleType("homeassistant.helpers.entity_platform")
    ep_mod.AddEntitiesCallback = Any

    # homeassistant.helpers.restore_state
    rs_mod = types.ModuleType("homeassistant.helpers.restore_state")

    class _EntityBaseStub:
        hass: HomeAssistant | None = None
        entity_id: str | None = None

        def async_on_remove(self, func: Any) -> None:
            callbacks = getattr(self, "_remove_callbacks", None)
            if callbacks is None:
                callbacks = []
                self._remove_callbacks = callbacks
            callbacks.append(func)

        async def async_added_to_hass(self) -> None:
            return None

        async def async_remove(self, *, force_remove: bool = False) -> None:
            for cb in list(getattr(self, "_remove_callbacks", [])):
                cb()
            if self.hass is not None and self.entity_id:
                self.hass._entities.pop(self.entity_id, None)
                er_async_get(self.hass).async_remove(self.entity_id)

        def async_write_ha_state(self) -> None:
            return None

        @property
        def name(self) -> str | None:
            return getattr(self, "_attr_name", None)

        @property
        def unique_id(self) -> str | None:
            return getattr(self, "_attr_unique_id", None)

        @property
        def device_info(self) -> Any:
            return getattr(self, "_attr_device_info", None)

        @property
        def supported_features(self) -> int:
            return getattr(self, "_attr_supported_features", 0)

    class RestoreEntity(_EntityBaseStub):
        async def async_get_last_state(self) -> Any:
            return None

    rs_mod.RestoreEntity = RestoreEntity

    # Platform entity stubs
    climate_mod = types.ModuleType("homeassistant.components.climate")

    class HVACMode:
        OFF = "off"
        HEAT = "heat"
        COOL = "cool"
        HEAT_COOL = "heat_cool"
        AUTO = "auto"
        DRY = "dry"
        FAN_ONLY = "fan_only"

    class ClimateEntityFeature:
        TARGET_TEMPERATURE = 1
        FAN_MODE = 8
        SWING_MODE = 32
        TURN_OFF = 128
        TURN_ON = 256

    class ClimateEntity(_EntityBaseStub):
        @property
        def hvac_modes(self) -> list[Any]:
            return getattr(self, "_attr_hvac_modes", [])

        @property
        def hvac_mode(self) -> Any:
            return getattr(self, "_attr_hvac_mode", None)

        @property
        def fan_modes(self) -> list[str] | None:
            return getattr(self, "_attr_fan_modes", None)

        @property
        def swing_modes(self) -> list[str] | None:
            return getattr(self, "_attr_swing_modes", None)

        @property
        def target_temperature(self) -> float | None:
            return getattr(self, "_attr_target_temperature", None)

    climate_mod.HVACMode = HVACMode
    climate_mod.ClimateEntityFeature = ClimateEntityFeature
    climate_mod.ClimateEntity = ClimateEntity

    fan_mod = types.ModuleType("homeassistant.components.fan")

    class FanEntityFeature:
        SET_SPEED = 1
        OSCILLATE = 2
        TURN_OFF = 16
        TURN_ON = 32

    class FanEntity(_EntityBaseStub):
        @property
        def is_on(self) -> bool | None:
            return getattr(self, "_attr_is_on", None)

        @property
        def percentage(self) -> int | None:
            return getattr(self, "_attr_percentage", None)

        @property
        def oscillating(self) -> bool | None:
            return getattr(self, "_attr_oscillating", None)

    fan_mod.FanEntityFeature = FanEntityFeature
    fan_mod.FanEntity = FanEntity

    light_mod = types.ModuleType("homeassistant.components.light")

    class ColorMode:
        ONOFF = "onoff"

    class LightEntity(_EntityBaseStub):
        @property
        def is_on(self) -> bool | None:
            return getattr(self, "_attr_is_on", None)

    light_mod.ColorMode = ColorMode
    light_mod.LightEntity = LightEntity

    mp_mod = types.ModuleType("homeassistant.components.media_player")

    class MediaPlayerState:
        OFF = "off"
        ON = "on"
        PLAYING = "playing"
        PAUSED = "paused"

    class MediaPlayerEntityFeature:
        PAUSE = 1
        VOLUME_STEP = 1024
        VOLUME_MUTE = 8
        PREVIOUS_TRACK = 16
        NEXT_TRACK = 32
        TURN_ON = 128
        TURN_OFF = 256
        PLAY = 16384

    class MediaPlayerEntity(_EntityBaseStub):
        @property
        def state(self) -> Any:
            return getattr(self, "_attr_state", None)

    mp_mod.MediaPlayerState = MediaPlayerState
    mp_mod.MediaPlayerEntityFeature = MediaPlayerEntityFeature
    mp_mod.MediaPlayerEntity = MediaPlayerEntity

    cover_mod = types.ModuleType("homeassistant.components.cover")

    class CoverEntityFeature:
        OPEN = 1
        CLOSE = 2
        STOP = 8

    class CoverEntity(_EntityBaseStub):
        @property
        def is_closed(self) -> bool | None:
            return getattr(self, "_attr_is_closed", None)

    cover_mod.CoverEntityFeature = CoverEntityFeature
    cover_mod.CoverEntity = CoverEntity

    button_mod = types.ModuleType("homeassistant.components.button")

    class ButtonEntity(_EntityBaseStub):
        pass

    button_mod.ButtonEntity = ButtonEntity

    device_tracker_mod = types.ModuleType("homeassistant.components.device_tracker")

    class SourceType:
        GPS = "gps"
        ROUTER = "router"
        BLUETOOTH = "bluetooth"
        BLUETOOTH_LE = "bluetooth_le"

    class TrackerEntity(_EntityBaseStub):
        @property
        def source_type(self) -> Any:
            return SourceType.GPS

        @property
        def latitude(self) -> float | None:
            return None

        @property
        def longitude(self) -> float | None:
            return None

        @property
        def location_accuracy(self) -> int:
            return 0

        @property
        def location_name(self) -> str | None:
            return None

    device_tracker_mod.SourceType = SourceType
    device_tracker_mod.TrackerEntity = TrackerEntity

    sensor_mod = types.ModuleType("homeassistant.components.sensor")

    class SensorDeviceClass:
        BATTERY = "battery"

    class SensorStateClass:
        MEASUREMENT = "measurement"

    class SensorEntity(_EntityBaseStub):
        @property
        def native_value(self) -> Any:
            return None

    sensor_mod.SensorDeviceClass = SensorDeviceClass
    sensor_mod.SensorStateClass = SensorStateClass
    sensor_mod.SensorEntity = SensorEntity

    binary_sensor_mod = types.ModuleType("homeassistant.components.binary_sensor")

    class BinarySensorDeviceClass:
        BATTERY_CHARGING = "battery_charging"

    class BinarySensorEntity(_EntityBaseStub):
        @property
        def is_on(self) -> bool | None:
            return None

    binary_sensor_mod.BinarySensorDeviceClass = BinarySensorDeviceClass
    binary_sensor_mod.BinarySensorEntity = BinarySensorEntity

    helpers_mod.storage = storage_mod
    helpers_mod.area_registry = ar_mod
    helpers_mod.device_registry = dr_mod
    helpers_mod.entity_registry = er_mod
    helpers_mod.event = ev_mod

    ha_mod.util = util_mod

    sys.modules["homeassistant"] = ha_mod
    sys.modules["homeassistant.core"] = core_mod
    sys.modules["homeassistant.const"] = const_mod
    sys.modules["homeassistant.config_entries"] = ce_mod
    sys.modules["homeassistant.helpers"] = helpers_mod
    sys.modules["homeassistant.helpers.instance_id"] = instance_id_mod
    sys.modules["homeassistant.helpers.storage"] = storage_mod
    sys.modules["homeassistant.helpers.area_registry"] = ar_mod
    sys.modules["homeassistant.helpers.device_registry"] = dr_mod
    sys.modules["homeassistant.helpers.entity_registry"] = er_mod
    sys.modules["homeassistant.helpers.event"] = ev_mod
    sys.modules["homeassistant.helpers.dispatcher"] = disp_mod
    sys.modules["homeassistant.helpers.entity_platform"] = ep_mod
    sys.modules["homeassistant.helpers.restore_state"] = rs_mod
    sys.modules["homeassistant.util"] = util_mod
    sys.modules["homeassistant.util.dt"] = dt_mod
    sys.modules["homeassistant.components"] = components_mod
    sys.modules["homeassistant.components.websocket_api"] = ws_mod
    sys.modules["homeassistant.components.http"] = http_mod
    sys.modules["homeassistant.components.climate"] = climate_mod
    sys.modules["homeassistant.components.fan"] = fan_mod
    sys.modules["homeassistant.components.light"] = light_mod
    sys.modules["homeassistant.components.media_player"] = mp_mod
    sys.modules["homeassistant.components.cover"] = cover_mod
    sys.modules["homeassistant.components.button"] = button_mod
    sys.modules["homeassistant.components.device_tracker"] = device_tracker_mod
    sys.modules["homeassistant.components.sensor"] = sensor_mod
    sys.modules["homeassistant.components.binary_sensor"] = binary_sensor_mod


_install_aiohttp_stub()
_install_voluptuous_stub()
_install_cryptography_stub()
_install_homeassistant_stubs()

from homeassistant.components import websocket_api  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.hina_companion import (  # noqa: E402
    async_setup_entry,
    async_unload_entry,
)
from custom_components.hina_companion.config_flow import HinaCompanionConfigFlow  # noqa: E402
from custom_components.hina_companion.const import (  # noqa: E402
    API_VERSION,
    CLOUD_SYNC_SCHEMA_VERSION,
    DOMAIN,
    MAX_HOME_CONFIG_BYTES,
    MAX_USER_PROFILE_BYTES,
    PUSH_SCHEMA_VERSION,
    PUSH_VALID_ALERT_TYPES,
    VERSION,
)


async def dispatch_ws(
    hass: HomeAssistant,
    msg: dict[str, Any],
    connection: websocket_api.ActiveConnection | None = None,
) -> dict[str, Any]:
    """Dispatch a WebSocket command against registered Hina Companion handlers."""
    msg_id = msg["id"]
    cmd_type = msg.get("type")
    handlers = hass.data.get(websocket_api.DOMAIN, {})
    handler = handlers.get(cmd_type) if isinstance(handlers, dict) else None

    if handler is None:
        return {
            "id": msg_id,
            "type": "result",
            "success": False,
            "error": {
                "code": "unknown_command",
                "message": f"Unknown command: {cmd_type}",
            },
        }

    conn = connection if connection is not None else websocket_api.ActiveConnection()
    payload = {k: v for k, v in msg.items() if k != "id"}
    validated = handler._ws_schema(payload)
    validated["id"] = msg_id
    await handler(hass, conn, validated)
    return conn.responses[-1]

