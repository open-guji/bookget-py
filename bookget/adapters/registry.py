# Adapter Registry - Auto-discovery and registration of site adapters

from typing import Dict, List, Optional, Type
from urllib.parse import urlparse
import importlib
import pkgutil

from .base import BaseSiteAdapter
from ..logger import logger


class AdapterRegistry:
    """
    Registry for site adapters.
    
    Provides auto-discovery and lookup of adapters by URL or site ID.
    """

    _adapters: Dict[str, Type[BaseSiteAdapter]] = {}
    _initialized: bool = False

    @classmethod
    def register(cls, adapter_class: Type[BaseSiteAdapter]) -> Type[BaseSiteAdapter]:
        """
        Register an adapter class.
        
        Can be used as a class decorator:
            @AdapterRegistry.register
            class MyAdapter(BaseSiteAdapter):
                ...
        """
        site_id = adapter_class.site_id or adapter_class.__name__
        cls._adapters[site_id] = adapter_class
        logger.debug(f"Registered adapter: {site_id} ({adapter_class.site_name})")
        return adapter_class

    @classmethod
    def get_by_id(cls, site_id: str) -> Optional[Type[BaseSiteAdapter]]:
        """Get adapter class by site ID."""
        cls._ensure_initialized()
        return cls._adapters.get(site_id)

    @classmethod
    def get_for_url(cls, url: str) -> Optional[Type[BaseSiteAdapter]]:
        """
        Find an adapter that can handle the given URL.
        
        Args:
            url: The URL to find an adapter for
            
        Returns:
            Adapter class or None if no adapter found
        """
        cls._ensure_initialized()

        # Prefer domain-specific adapters over structural catch-alls.
        # GenericIIIFAdapter (site_domains == []) matches any "*manifest*.json"
        # URL via can_handle; without this priority it would steal manifest
        # URLs that actually belong to a specific site (e.g. a Bodleian or
        # Vatican IIIF manifest), bypassing that site's metadata parsing.
        # Among domain-specific adapters, prefer the most specific domain.
        # can_handle() matches by substring, so "bl.uk" also matches
        # "idp.bl.uk" — returning the first hit would hand IDP's London
        # mirror to the British Library adapter, decided by nothing but
        # registration order.
        try:
            netloc = urlparse(url).netloc.lower()
        except Exception:
            netloc = ""

        fallback = None
        best = None
        best_match = -1
        for adapter_class in cls._adapters.values():
            if not adapter_class.can_handle(url):
                continue
            if not adapter_class.site_domains:
                if fallback is None:
                    fallback = adapter_class
                continue
            specificity = max(
                (len(domain) for domain in adapter_class.site_domains
                 if domain.lower() in netloc),
                default=0,
            )
            if specificity > best_match:
                best, best_match = adapter_class, specificity

        return best or fallback

    @classmethod
    def list_adapters(cls) -> List[Dict[str, str]]:
        """List all registered adapters."""
        cls._ensure_initialized()

        return [
            {
                "id": site_id,
                "name": adapter.site_name,
                "domains": adapter.site_domains,
                "iiif": adapter.supports_iiif,
                "text": adapter.supports_text,
                "search": getattr(adapter, "supports_search", False),
                "match": cls._overrides_match(adapter),
            }
            for site_id, adapter in cls._adapters.items()
        ]

    @staticmethod
    def _overrides_match(adapter) -> bool:
        # BaseSiteAdapter has no match_book; only some adapters define one.
        return callable(getattr(adapter, "match_book", None))

    @classmethod
    def _ensure_initialized(cls):
        """Ensure adapters have been discovered."""
        if not cls._initialized:
            cls._discover_adapters()
            cls._initialized = True

    # Adapter sub-packages to scan. Add a new entry only when introducing
    # a whole new category of adapters; individual modules are auto-discovered.
    _ADAPTER_PACKAGES = ["bookget.adapters.iiif", "bookget.adapters.other"]

    @classmethod
    def _discover_adapters(cls):
        """
        Auto-discover and import every adapter module under the configured
        sub-packages.

        Works in both normal and PyInstaller frozen environments because
        ``pkgutil.iter_modules`` honours each package's ``__path__``,
        which PyInstaller's FrozenImporter populates correctly when the
        modules are bundled (the spec uses ``collect_submodules`` to
        ensure that).
        """
        for pkg_name in cls._ADAPTER_PACKAGES:
            try:
                pkg = importlib.import_module(pkg_name)
            except Exception as e:
                logger.warning(f"Failed to import package {pkg_name}: {e}")
                continue

            for mod_info in pkgutil.iter_modules(pkg.__path__, prefix=pkg.__name__ + "."):
                if mod_info.name.rsplit(".", 1)[-1].startswith("_"):
                    continue
                try:
                    importlib.import_module(mod_info.name)
                    logger.debug(f"Imported adapter module: {mod_info.name}")
                except Exception as e:
                    logger.warning(f"Failed to import {mod_info.name}: {e}")


def get_adapter(url: str, config=None) -> Optional[BaseSiteAdapter]:
    """
    Get an adapter instance for the given URL.
    
    Args:
        url: The URL to get an adapter for
        config: Optional configuration object
        
    Returns:
        Adapter instance or None if no adapter found
    """
    adapter_class = AdapterRegistry.get_for_url(url)
    if adapter_class:
        return adapter_class(config=config)
    return None
