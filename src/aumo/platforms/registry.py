"""Default platform registry wiring all 3 aggregators and 9 active ad networks."""

from __future__ import annotations

from aumo.platforms.aggregators.admob import AdMobAdapter
from aumo.platforms.aggregators.max import MaxAdapter
from aumo.platforms.aggregators.topon import TopOnAdapter
from aumo.platforms.base import PlatformRegistry
from aumo.platforms.networks.admob_source import AdMobSourceAdapter
from aumo.platforms.networks.bidmachine import BidMachineAdapter
from aumo.platforms.networks.bigo import BigoAdapter
from aumo.platforms.networks.dt_exchange import DtExchangeAdapter
from aumo.platforms.networks.kwai import KwaiAdapter
from aumo.platforms.networks.liftoff import LiftoffAdapter
from aumo.platforms.networks.mintegral import MintegralAdapter
from aumo.platforms.networks.pangle import PangleAdapter
from aumo.platforms.networks.unity import UnityAdapter


def build_default_registry() -> PlatformRegistry:
    """Register all 3 aggregators + 9 active networks (excluding disabled Meta/Moloco)."""
    registry = PlatformRegistry()
    for adapter_cls in (
        TopOnAdapter,
        AdMobAdapter,
        MaxAdapter,
        MintegralAdapter,
        PangleAdapter,
        BigoAdapter,
        LiftoffAdapter,
        BidMachineAdapter,
        KwaiAdapter,
        UnityAdapter,
        DtExchangeAdapter,
        AdMobSourceAdapter,
    ):
        registry.register(adapter_cls)
    return registry
