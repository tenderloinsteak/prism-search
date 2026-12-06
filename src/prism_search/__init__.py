"""Prism Search — Zero-API-key Adaptive Progressive Frontier web search."""

from typing import Any

__all__ = [
    "CLIENT_USER_AGENT",
    "PROJECT_URL",
    "PrismClient",
    "__version__",
    "extract",
    "search",
    "verify",
]
__version__ = "0.2.0"

# Public APIs such as Wikimedia reject automated clients without contact information.
PROJECT_URL = "https://github.com/tenderloinsteak/prism-search"
CLIENT_USER_AGENT = f"prism-search/{__version__} ({PROJECT_URL})"


def __getattr__(name: str) -> Any:
    if name in {"PrismClient", "extract", "search", "verify"}:
        from prism_search import sdk

        return getattr(sdk, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
