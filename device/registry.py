from collections.abc import Callable

from .contract import AdapterError, Capability, DeviceAdapter, ErrorCode


class Registry:
    """Only the selected factory loads its platform SDK."""

    def __init__(self):
        self._factories: dict[str, Callable[[], DeviceAdapter]] = {}

    def register(self, platform: str, factory: Callable[[], DeviceAdapter]):
        if platform in self._factories:
            raise ValueError(f"duplicate adapter: {platform}")
        self._factories[platform] = factory

    def prepare(self, platform: str, app_id: str, build: str,
                required: frozenset[Capability]) -> DeviceAdapter:
        if platform not in self._factories:
            raise AdapterError(ErrorCode.MISSING, platform)
        adapter = self._factories[platform]()
        adapter.preflight(app_id, build)
        missing = required - adapter.capabilities()
        if missing:
            raise AdapterError(ErrorCode.MISSING, ", ".join(sorted(missing)))
        return adapter
