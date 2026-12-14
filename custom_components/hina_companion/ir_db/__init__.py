"""IR database catalog and file serving for Hina Companion."""

from __future__ import annotations

from .catalog import InvalidBrandIdError, IrDbBrandFileRecord, IrDbCatalog
from .http_view import HinaCompanionIrDbBrandView, async_register_ir_db_http_views
from .websocket import (
    IR_DB_WS_COMMANDS,
    WS_TYPE_IR_DB_INDEX,
    WS_TYPE_IR_DB_MATCH,
    async_register_ir_db_commands,
)

__all__ = [
    "IR_DB_WS_COMMANDS",
    "InvalidBrandIdError",
    "IrDbBrandFileRecord",
    "IrDbCatalog",
    "HinaCompanionIrDbBrandView",
    "WS_TYPE_IR_DB_INDEX",
    "WS_TYPE_IR_DB_MATCH",
    "async_register_ir_db_commands",
    "async_register_ir_db_http_views",
]
