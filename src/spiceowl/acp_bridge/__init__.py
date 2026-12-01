"""Universal Agent Client Protocol (ACP) bridge and multi-backend Agent router for SpiceOwl."""

from .bridge import AcpBridge, AcpError
from .mcp_connector import (
    build_mcp_setup_payload,
    ensure_mcp_token,
    install_mcp_config,
    open_spiceowl_ui,
    uninstall_mcp_config,
)
from .presets import ACP_PRESETS, discover_agent_backends, resolve_acp_command
from .router import UnifiedAgentBridge

__all__ = [
    "ACP_PRESETS",
    "AcpBridge",
    "AcpError",
    "UnifiedAgentBridge",
    "build_mcp_setup_payload",
    "discover_agent_backends",
    "ensure_mcp_token",
    "install_mcp_config",
    "open_spiceowl_ui",
    "resolve_acp_command",
    "uninstall_mcp_config",
]
