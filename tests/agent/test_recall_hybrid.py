"""Unit tests for hybrid RAG merge layer."""

import pytest
from unittest.mock import Mock, patch, MagicMock
from agent.recall_hybrid import (
    reciprocal_rank_fusion,
    HybridSearchEngine,
    hybrid_search,
    HybridSearchResult,
    RRF_K,
)


class TestReciprocalRankFusion:
    """Test the core RRF algorithm."""
    
    def test_rrf_single_ranking(self):
        """RRF with single source should preserve order."""
        rankings = [
            [{'id': 'a'}, {'id': 'b'}, {'id': 'c'}]
        ]
        
        scores = reciprocal_rank_fusion(rankings, k=60)
        
        # a=1/(60+1), b=1/(60+2), c=1/(60+3)
        assert scores['a'] == pytest.approx(1.0 / 61.0)
        assert scores['b'] == pytest.approx(1.0 / 62.0)
        assert scores['c'] == pytest.approx(1.0 / 63.0)
        assert scores['a'] > scores['b'] > scores['c']
    
    def test_rrf_multiple_sources_overlap(self):
        """Items appearing in multiple sources should get higher scores."""
        rankings = [
            [{'id': 'a'}, {'id': 'b'}, {'id': 'c'}],
            [{'id': 'b'}, {'id': 'a'}, {'id': 'd'}],
        ]
        
        scores = reciprocal_rank_fusion(rankings, k=60)
        
        # 'a' appears in rank 1 and rank 2: 1/61 + 1/62
        # 'b' appears in rank 2 and rank 1: 1/62 + 1/61
        # They should have equal scores (both sum the same)
        assert scores['a'] == pytest.approx(scores['b'])
        assert scores['a'] == pytest.approx(1.0/61 + 1.0/62)
        
        # 'c' appears only once: 1/63
        # 'd' appears only once: 1/63
        assert scores['c'] == pytest.approx(1.0 / 63.0)
        assert scores['d'] == pytest.approx(1.0 / 63.0)
        
        # Multi-source items should beat single-source
        assert scores['a'] > scores['c']
    
    def test_rrf_three_sources(self):
        """Test RRF across three sources."""
        rankings = [
            [{'id': 'x'}, {'id': 'y'}],
            [{'id': 'y'}, {'id': 'z'}],
            [{'id': 'z'}, {'id': 'x'}],
        ]
        
        scores = reciprocal_rank_fusion(rankings, k=60)
        
        # Each item appears in 2 sources
        assert 'x' in scores
        assert 'y' in scores
        assert 'z' in scores
        
        # Each appears at rank 1 in one list and rank 2 in another
        # x: rank 1 (list 1) + rank 2 (list 3) = 1/61 + 1/62
        # y: rank 2 (list 1) + rank 1 (list 2) = 1/62 + 1/61
        # z: rank 2 (list 2) + rank 1 (list 3) = 1/62 + 1/61
        # All have the same score
        expected = 1.0/61 + 1.0/62
        assert scores['x'] == pytest.approx(expected)
        assert scores['y'] == pytest.approx(expected)
        assert scores['z'] == pytest.approx(expected)
    
    def test_rrf_empty_rankings(self):
        """Empty rankings should return empty scores."""
        scores = reciprocal_rank_fusion([], k=60)
        assert scores == {}
    
    def test_rrf_ranking_with_missing_ids(self):
        """Items without 'id' key should be ignored."""
        rankings = [
            [{'id': 'a'}, {'text': 'no id'}, {'id': 'b'}]
        ]
        
        scores = reciprocal_rank_fusion(rankings, k=60)
        
        assert 'a' in scores
        assert 'b' in scores
        assert len(scores) == 2


class TestHybridSearchEngine:
    """Test the HybridSearchEngine orchestration."""
    
    def test_engine_initialization(self):
        """Engine should initialize with config."""
        config = {'sources': ['sqlite', 'lancedb', 'graph']}
        engine = HybridSearchEngine(config)
        
        assert engine._sources_enabled == ['sqlite', 'lancedb', 'graph']
        assert engine._sqlite_provider is None
        assert engine._lancedb_store is None
        assert engine._graph_db is None
    
    def test_engine_default_config(self):
        """Engine should use default sources when config is None."""
        engine = HybridSearchEngine(None)
        
        assert engine._sources_enabled == ['sqlite', 'lancedb', 'graph']
    
    @patch('agent.recall_hybrid.HybridSearchEngine._search_sqlite')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_lancedb')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_graph')
    def test_hybrid_search_single_source(
        self, mock_graph, mock_lancedb, mock_sqlite
    ):
        """Hybrid search with only one source returning results."""
        mock_sqlite.return_value = [
            {'id': 'fact1', 'text': 'Fact 1', 'source': 'sqlite', 'score': 0.9, 'metadata': {}},
            {'id': 'fact2', 'text': 'Fact 2', 'source': 'sqlite', 'score': 0.8, 'metadata': {}},
        ]
        mock_lancedb.return_value = []
        mock_graph.return_value = []
        
        engine = HybridSearchEngine({'sources': ['sqlite']})
        results = engine.hybrid_search('test query', top_k=5)
        
        assert len(results) == 2
        assert results[0].id == 'fact1'
        assert results[0].source == 'sqlite'
        assert results[1].id == 'fact2'
    
    @patch('agent.recall_hybrid.HybridSearchEngine._search_sqlite')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_lancedb')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_graph')
    def test_hybrid_search_multiple_sources(
        self, mock_graph, mock_lancedb, mock_sqlite
    ):
        """Hybrid search merging results from multiple sources."""
        mock_sqlite.return_value = [
            {'id': 'fact1', 'text': 'Fact 1', 'source': 'sqlite', 'score': 0.9, 'metadata': {}},
            {'id': 'fact2', 'text': 'Fact 2', 'source': 'sqlite', 'score': 0.8, 'metadata': {}},
        ]
        mock_lancedb.return_value = [
            {'id': 'ep1', 'text': 'Episode 1', 'source': 'lancedb', 'score': 0.85, 'metadata': {}},
            {'id': 'fact1', 'text': 'Fact 1 from episodes', 'source': 'lancedb', 'score': 0.7, 'metadata': {}},
        ]
        mock_graph.return_value = [
            {'id': 'msg1', 'text': 'Message 1', 'source': 'graph', 'score': 1.0, 'metadata': {}},
        ]
        
        engine = HybridSearchEngine({'sources': ['sqlite', 'lancedb', 'graph']})
        results = engine.hybrid_search('test query', top_k=10)
        
        # Should have unique items: fact1, fact2, ep1, msg1
        assert len(results) == 4
        
        # fact1 appears in both sqlite and lancedb, should have highest RRF score
        fact1_result = next(r for r in results if r.id == 'fact1')
        assert fact1_result is not None
        
        # Results should be sorted by RRF score descending
        assert results[0].rrf_score >= results[1].rrf_score >= results[2].rrf_score
    
    @patch('agent.recall_hybrid.HybridSearchEngine._search_sqlite')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_lancedb')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_graph')
    def test_hybrid_search_no_results(
        self, mock_graph, mock_lancedb, mock_sqlite
    ):
        """Hybrid search with no results from any source."""
        mock_sqlite.return_value = []
        mock_lancedb.return_value = []
        mock_graph.return_value = []
        
        engine = HybridSearchEngine()
        results = engine.hybrid_search('test query', top_k=5)
        
        assert results == []
    
    @patch('agent.recall_hybrid.HybridSearchEngine._search_sqlite')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_lancedb')
    @patch('agent.recall_hybrid.HybridSearchEngine._search_graph')
    def test_hybrid_search_respects_top_k(
        self, mock_graph, mock_lancedb, mock_sqlite
    ):
        """Hybrid search should respect top_k limit."""
        # Return many results from each source
        mock_sqlite.return_value = [
            {'id': f'fact{i}', 'text': f'Fact {i}', 'source': 'sqlite', 'score': 0.9, 'metadata': {}}
            for i in range(20)
        ]
        mock_lancedb.return_value = [
            {'id': f'ep{i}', 'text': f'Episode {i}', 'source': 'lancedb', 'score': 0.8, 'metadata': {}}
            for i in range(20)
        ]
        mock_graph.return_value = [
            {'id': f'msg{i}', 'text': f'Message {i}', 'source': 'graph', 'score': 1.0, 'metadata': {}}
            for i in range(20)
        ]
        
        engine = HybridSearchEngine()
        results = engine.hybrid_search('test query', top_k=10)
        
        assert len(results) == 10


class TestHybridSearchFunction:
    """Test the convenience function."""
    
    @patch('agent.recall_hybrid.HybridSearchEngine')
    def test_convenience_function_with_config(self, mock_engine_class):
        """Convenience function should load config and create engine."""
        mock_engine = Mock()
        mock_engine.hybrid_search.return_value = [
            HybridSearchResult(id='test', text='test', source='sqlite', score=0.9, rrf_score=0.016)
        ]
        mock_engine_class.return_value = mock_engine
        
        results = hybrid_search('test query', top_k=5, config={'sources': ['sqlite']})
        
        # Should create engine with provided config
        mock_engine_class.assert_called_once()
        assert mock_engine.hybrid_search.called
        assert len(results) == 1
    
    @patch('hermes_cli.config.load_config_readonly')
    @patch('agent.recall_hybrid.HybridSearchEngine')
    def test_convenience_function_loads_config(self, mock_engine_class, mock_load_config):
        """Convenience function should load config when not provided."""
        mock_config = {
            'agent': {
                'hybrid_recall': {
                    'sources': ['sqlite', 'lancedb']
                }
            }
        }
        mock_load_config.return_value = mock_config
        
        mock_engine = Mock()
        mock_engine.hybrid_search.return_value = []
        mock_engine_class.return_value = mock_engine
        
        hybrid_search('test query')
        
        # Should load config and pass hybrid_recall section to engine
        mock_engine_class.assert_called_once()
        call_args = mock_engine_class.call_args[0]
        assert call_args[0] == {'sources': ['sqlite', 'lancedb']}


class TestHybridSearchResult:
    """Test the HybridSearchResult dataclass."""
    
    def test_result_creation(self):
        """Should create result with all fields."""
        result = HybridSearchResult(
            id='test_id',
            text='test text',
            source='sqlite',
            score=0.95,
            rrf_score=0.016,
            metadata={'kind': 'fact'}
        )
        
        assert result.id == 'test_id'
        assert result.text == 'test text'
        assert result.source == 'sqlite'
        assert result.score == 0.95
        assert result.rrf_score == 0.016
        assert result.metadata == {'kind': 'fact'}
    
    def test_result_default_metadata(self):
        """Metadata should default to empty dict."""
        result = HybridSearchResult(
            id='test',
            text='text',
            source='sqlite',
            score=0.5,
            rrf_score=0.01
        )
        
        assert result.metadata == {}


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
