"""Button platform for Hina Companion standalone and auxiliary IR/RF remote buttons."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_REMOTE_ADDED
from .remotes.helpers import (
    HinaRemoteEntityMixin,
    async_send_remote_command,
    resolve_button_specs,
)


def _create_buttons_for_record(
    hass: HomeAssistant,
    record: dict[str, Any],
) -> list[HinaRemoteButton]:
    return [
        HinaRemoteButton(hass, record, spec)
        for spec in resolve_button_specs(record)
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Hina Companion button entities."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = domain_data.get("remotes_manager") if isinstance(domain_data, dict) else None
    if manager is None:
        return

    entities: list[HinaRemoteButton] = []
    for record in manager.list_remotes():
        entities.extend(_create_buttons_for_record(hass, record))
    if entities:
        async_add_entities(entities)

    @callback
    def _on_remote_added(record: dict[str, Any]) -> None:
        new_buttons = _create_buttons_for_record(hass, record)
        if new_buttons:
            async_add_entities(new_buttons)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_REMOTE_ADDED, _on_remote_added)
    )


class HinaRemoteButton(HinaRemoteEntityMixin, ButtonEntity):
    """Virtual IR/RF push-button entity for standalone or custom remote buttons."""

    def __init__(
        self,
        hass: HomeAssistant,
        record: dict[str, Any],
        spec: dict[str, str],
    ) -> None:
        self._btn_id = spec["id"]
        self._init_remote_entity(
            hass,
            record,
            unique_suffix=f"btn_{self._btn_id}",
            entity_name=spec["label"],
        )

    async def async_press(self) -> None:
        """Transmit the button's learned or catalog IR/RF command."""
        await async_send_remote_command(
            self.hass,
            self._remote_record,
            self._btn_id,
        )
