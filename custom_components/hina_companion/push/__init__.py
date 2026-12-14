"""Push notifications module setup and lifecycle for Hina Companion."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from .alert_engine import PushAlertEngine
from .control_failure_monitor import ControlFailureMonitor
from .fcm_client import FcmHttpV1Client
from .history_store import PushHistoryStoreManager
from .service import async_register_push_service, async_unregister_push_service
from .store import PushStoreManager
from .system_events_collector import SystemEventsCollector
from .websocket import PUSH_WS_COMMANDS, async_register_push_commands

__all__ = [
    "PUSH_WS_COMMANDS",
    "ControlFailureMonitor",
    "PushAlertEngine",
    "PushHistoryStoreManager",
    "PushStoreManager",
    "SystemEventsCollector",
    "FcmHttpV1Client",
    "async_setup_push",
    "async_unload_push",
]


async def async_setup_push(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Initialize push store, history store, FCM client, alert engine, collector, and WS commands."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    store = PushStoreManager(hass)
    await store.async_load()
    history_store = PushHistoryStoreManager(hass)
    await history_store.async_load()
    fcm_client = FcmHttpV1Client(hass)
    engine = PushAlertEngine(hass, store, fcm_client, history_store=history_store)
    system_collector = SystemEventsCollector(hass, history_store)
    control_failure_monitor = ControlFailureMonitor(hass, engine)

    domain_data["push_store"] = store
    domain_data["push_history_store"] = history_store
    domain_data["push_fcm_client"] = fcm_client
    domain_data["push_engine"] = engine
    domain_data["push_system_collector"] = system_collector
    domain_data["push_control_failure_monitor"] = control_failure_monitor

    async_register_push_commands(hass)
    async_register_push_service(hass, engine)
    engine.start()
    system_collector.start()
    control_failure_monitor.start()


async def async_unload_push(hass: HomeAssistant) -> None:
    """Stop push alert engine, system events collector, and unregister service."""
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        monitor = domain_data.get("push_control_failure_monitor")
        if isinstance(monitor, ControlFailureMonitor):
            monitor.stop()
        collector = domain_data.get("push_system_collector")
        if isinstance(collector, SystemEventsCollector):
            collector.stop()
        engine = domain_data.get("push_engine")
        if isinstance(engine, PushAlertEngine):
            engine.stop()
    async_unregister_push_service(hass)
