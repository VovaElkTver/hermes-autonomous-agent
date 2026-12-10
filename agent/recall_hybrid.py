"""Hybrid RAG merge layer using Reciprocal Rank Fusion (RRF).

Implements B3: closes intent 1.11 from fork-unimplemented-intents registry.
Combines results from multiple sources:
1. SQLite L1 (memory.sqlite facts) — vector search + FTS5 full-text search
2. LanceDB L4 (episodes) — semantic vector search (float16, 2048d)
3. Ladybug graph — text-based search (vector extensions broken upstream)

RRF formula: score = Σ 1/(k + rank_i) where k=60 (standard), rank_i = rank in each source

Sources are configurable via agent.hybrid_recall.sources config.
"""

from __future__ import annotations

import logging
from typing import Any, Optional
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# Standard RRF constant
RRF_K = 60


@dataclass
class HybridSearchResult:
    """A single result from hybrid search."""
    id: str
    text: str
    source: str  # 'sqlite_vector', 'sqlite_fts', 'lancedb', 'graph'
    score: float
    rrf_score: float
    metadata: dict[str, Any] = field(default_factory=dict)


def reciprocal_rank_fusion(
    rankings: list[list[dict]],
    k: int = RRF_K,
) -> dict[str, float]:
    """Compute RRF scores for items appearing in multiple rankings.
    
    Args:
        rankings: List of ranked lists, each containing dicts with 'id' key
        k: RRF constant (default 60)
    
    Returns:
        Dictionary mapping item_id -> rrf_score
    """
    scores: dict[str, float] = {}
    
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            item_id = item.get('id')
            if item_id:
                scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    
    return scores


class HybridSearchEngine:
    """Orchestrates hybrid search across multiple memory sources."""
    
    def __init__(self, config: dict | None = None):
        self._config = config or {}
        self._sources_enabled = self._config.get('sources', ['sqlite', 'lancedb', 'graph'])
        
        # Lazy-load providers
        self._sqlite_provider = None
        self._lancedb_store = None
        self._graph_db = None
    
    def _load_sqlite_provider(self):
        """Load SQLite memory provider."""
        if 'sqlite' not in self._sources_enabled:
            return None
        
        if self._sqlite_provider is None:
            try:
                from plugins.memory.sqlite import SqliteMemoryProvider
                self._sqlite_provider = SqliteMemoryProvider()
                logger.debug("SQLite provider loaded")
            except Exception as e:
                logger.warning("SQLite provider unavailable: %s", e)
        
        return self._sqlite_provider
    
    def _load_lancedb_store(self):
        """Load LanceDB episodes store."""
        if 'lancedb' not in self._sources_enabled:
            return None
        
        if self._lancedb_store is None:
            try:
                from plugins.agent_session.memory_store import LanceDBMemoryStore
                from pathlib import Path
                from hermes_constants import get_hermes_home
                
                lancedb_path = get_hermes_home() / "agent_session_lancedb"
                if (lancedb_path / "episodes.lance").exists():
                    self._lancedb_store = LanceDBMemoryStore(lancedb_path)
                    logger.debug("LanceDB store loaded")
                else:
                    logger.debug("LanceDB store not found at %s", lancedb_path)
            except Exception as e:
                logger.warning("LanceDB store unavailable: %s", e)
        
        return self._lancedb_store
    
    def _load_graph_db(self):
        """Load Ladybug graph database."""
        if 'graph' not in self._sources_enabled:
            return None
        
        if self._graph_db is None:
            try:
                from gateway.ladybug_graph_db import LadybugGraphDB, LADYBUG_AVAILABLE
                
                if LADYBUG_AVAILABLE:
                    self._graph_db = LadybugGraphDB()
                    logger.debug("Ladybug graph loaded")
                else:
                    logger.debug("Ladybug not available")
            except Exception as e:
                logger.warning("Graph DB unavailable: %s", e)
        
        return self._graph_db
    
    def _search_sqlite(self, query_text: str, query_vector: Optional[list[float]], 
                      limit: int = 10) -> list[dict]:
        """Search SQLite memory (vector + FTS fallback)."""
        provider = self._load_sqlite_provider()
        if provider is None or provider._conn is None:
            return []
        
        try:
            # Use existing search which does vector+FTS fallback
            results = provider._search(query_text, limit=limit)
            return [
                {
                    'id': r['id'],
                    'text': r['text'],
                    'source': 'sqlite',
                    'score': r.get('score', 0.0),
                    'metadata': {'kind': r.get('kind', 'fact')}
                }
                for r in results
            ]
        except Exception as e:
            logger.warning("SQLite search failed: %s", e)
            return []
    
    def _search_lancedb(self, query_vector: Optional[list[float]], 
                        limit: int = 10) -> list[dict]:
        """Search LanceDB episodes."""
        store = self._load_lancedb_store()
        if store is None:
            return []
        
        try:
            import numpy as np
            
            if query_vector is None:
                logger.debug("LanceDB search requires query vector")
                return []
            
            vec = np.array(query_vector, dtype=np.float16)
            results = store.search_similar(vec, limit=limit, threshold=0.3)
            
            return [
                {
                    'id': r['id'],
                    'text': r['text'],
                    'source': 'lancedb',
                    'score': r.get('_cosine_similarity', 0.0),
                    'metadata': {
                        'layer': r.get('layer'),
                        'session_id': r.get('session_id')
                    }
                }
                for r in results
            ]
        except Exception as e:
            logger.warning("LanceDB search failed: %s", e)
            return []
    
    def _search_graph(self, query_text: str, limit: int = 10) -> list[dict]:
        """Search Ladybug graph (text-based only)."""
        graph = self._load_graph_db()
        if graph is None:
            return []
        
        try:
            # Text-based search only (vector extensions broken)
            results = graph.cross_context_search(query_text, limit=limit)
            
            return [
                {
                    'id': r['id'],
                    'text': r['text'],
                    'source': 'graph',
                    'score': 1.0,  # Text search doesn't have similarity score
                    'metadata': {
                        'room_id': r.get('room_id'),
                        'role': r.get('role'),
                        'identity': r.get('identity')
                    }
                }
                for r in results
            ]
        except Exception as e:
            logger.warning("Graph search failed: %s", e)
            return []
    
    def hybrid_search(
        self,
        query_text: str,
        query_vector: Optional[list[float]] = None,
        top_k: int = 10,
    ) -> list[HybridSearchResult]:
        """Perform hybrid search across all enabled sources using RRF.
        
        Args:
            query_text: Text query for search
            query_vector: Optional embedding vector for semantic search
            top_k: Number of results to return
        
        Returns:
            List of HybridSearchResult sorted by RRF score (descending)
        """
        logger.debug("Hybrid search: query=%s, top_k=%d", query_text[:50], top_k)
        
        # Search each source
        sqlite_results = self._search_sqlite(query_text, query_vector, limit=top_k * 2)
        lancedb_results = self._search_lancedb(query_vector, limit=top_k * 2)
        graph_results = self._search_graph(query_text, limit=top_k * 2)
        
        logger.debug(
            "Source results: sqlite=%d, lancedb=%d, graph=%d",
            len(sqlite_results), len(lancedb_results), len(graph_results)
        )
        
        # Build rankings for RRF
        rankings = []
        all_items: dict[str, dict] = {}  # id -> item data
        
        if sqlite_results:
            rankings.append(sqlite_results)
            for item in sqlite_results:
                all_items[item['id']] = item
        
        if lancedb_results:
            rankings.append(lancedb_results)
            for item in lancedb_results:
                if item['id'] not in all_items:
                    all_items[item['id']] = item
        
        if graph_results:
            rankings.append(graph_results)
            for item in graph_results:
                if item['id'] not in all_items:
                    all_items[item['id']] = item
        
        # Compute RRF scores
        rrf_scores = reciprocal_rank_fusion(rankings)
        
        # Build final results
        results = []
        for item_id, rrf_score in rrf_scores.items():
            item = all_items[item_id]
            results.append(HybridSearchResult(
                id=item['id'],
                text=item['text'],
                source=item['source'],
                score=item['score'],
                rrf_score=rrf_score,
                metadata=item.get('metadata', {})
            ))
        
        # Sort by RRF score (descending)
        results.sort(key=lambda r: r.rrf_score, reverse=True)
        
        logger.debug("Hybrid search complete: %d results", len(results))
        return results[:top_k]


def hybrid_search(
    query_text: str,
    query_vector: Optional[list[float]] = None,
    top_k: int = 10,
    config: dict | None = None,
) -> list[HybridSearchResult]:
    """Convenience function for hybrid search.
    
    Args:
        query_text: Text query
        query_vector: Optional embedding vector
        top_k: Number of results
        config: Optional config dict (loads from config.yaml if None)
    
    Returns:
        List of HybridSearchResult
    """
    if config is None:
        try:
            from hermes_cli.config import load_config_readonly
            full_config = load_config_readonly()
            config = full_config.get('agent', {}).get('hybrid_recall', {})
        except Exception:
            config = {}
    
    engine = HybridSearchEngine(config)
    return engine.hybrid_search(query_text, query_vector=query_vector, top_k=top_k)
