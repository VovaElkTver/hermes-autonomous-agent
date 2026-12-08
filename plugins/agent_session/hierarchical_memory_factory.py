"""Factory for creating hierarchical memory variants.

Supports A/B testing and gradual rollout of different topic boundary detection algorithms.
"""

from typing import Dict, Any
from .hierarchical_memory import AsyncHierarchicalMemory
from .hierarchical_memory_b import HierarchicalMemoryB
from .memory_store import LanceDBMemoryStore


class HierarchicalMemoryFactory:
    """Factory for creating hierarchical memory instances."""

    _variants = {
        "A": AsyncHierarchicalMemory,  # Current: fixed threshold
        "B": HierarchicalMemoryB,       # Proposed: adaptive threshold + TextTiling
    }

    @classmethod
    def create(
        cls,
        config: dict[str, Any],
        memory_store: LanceDBMemoryStore,
        variant: str = "A"
    ) -> AsyncHierarchicalMemory | HierarchicalMemoryB:
        """
        Create hierarchical memory instance for specified variant.

        Args:
            config: Configuration dict (embedding endpoint, threshold, etc.)
            memory_store: LanceDB memory store instance
            variant: "A" (current) or "B" (proposed)

        Returns:
            Hierarchical memory instance

        Raises:
            ValueError: If variant not supported
        """
        if variant not in cls._variants:
            raise ValueError(f"Unknown variant: {variant}. Supported: {list(cls._variants.keys())}")

        memory_class = cls._variants[variant]

        # Variant B needs additional config
        if variant == "B":
            config = {
                **config,
                "fine_window_size": config.get("window_size", 6),
                "medium_block_size": 12,
                "coarse_block_size": 30,
                "threshold_k_sigma": 1.0,
                "similarity_window": 20,
            }

        return memory_class(config, memory_store)

    @classmethod
    def list_variants(cls) -> list[str]:
        """List available variants."""
        return list(cls._variants.keys())