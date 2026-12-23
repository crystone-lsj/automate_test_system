"""Phase-one test execution skeleton.

The runner owns lifecycle, events and result reporting. Device actions are
delegated to the official Tapwright command surface in :mod:`device.tapwright_mcp`.
"""

__all__ = ["cases", "engine", "events", "model", "orchestrator"]
