"""
Gateway Phase 4 Integration

Integrates all Phase 4 components:
1. Selection System (selection_strategies.py)
2. Lifecycle Management (lifecycle_manager.py)
3. Layer Separation (layer_separation.py)
4. Two-Process Architecture (two_process_architecture.py)

Provides unified API for gateway to use all Phase 4 features.

Version: 1.0
Date: 2026-12-08
"""

import os
import logging
from typing import Dict, List, Optional, Any
from pathlib import Path

from gateway.selection_strategies import (
    SelectionStrategies,
    init_selection_system,
    select_skill,
    get_selection_statistics
)

from gateway.lifecycle_manager import (
    LifecycleManager,
    init_lifecycle_system,
    log_selection_and_check,
    check_synthesis_needed,
    get_lifecycle_statistics
)

from gateway.layer_separation import (
    SeparatedLayerIntegration,
    init_layer_separation,
    log_selection_with_layers,
    get_layer_session_summary
)

from gateway.two_process_architecture import (
    TwoProcessArchitecture,
    FastEmotionDetector,
    ReflectiveEmotionAnalyzer,
    init_two_process_system,
    process_message_with_two_process,
    analyze_session_with_two_process,
    get_session_reflection_from_two_process
)

from tools.skills_tool import _skill_catalog

logger = logging.getLogger(__name__)


class Phase4Integration:
    """
    Unified Phase 4 integration for gateway.
    
    Coordinates all Phase 4 subsystems:
    - Skill selection with multiple strategies
    - Lifecycle management with failure detection
    - Separated layer architecture (stable/unstable)
    - Two-process emotional architecture (fast/reflective)
    """
    
    def __init__(
        self,
        cache_dir: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache"),
        selection_strategy: str = 'D_hierarchical'
    ):
        """
        Initialize Phase 4 integration.
        
        Args:
            cache_dir: Base directory for databases
            selection_strategy: Default selection strategy to use
        """
        self.cache_dir = cache_dir
        # sqlite3.connect does not create parent dirs; isolated test-home
        # fixtures have no cache/, which crashed every GatewayRunner bootstrap
        # (573 deploy-gate failures vs baseline 19c61364). Materialize it here.
        os.makedirs(cache_dir, exist_ok=True)
        self.selection_strategy = selection_strategy
        
        # Database paths
        self.selection_db = f"{cache_dir}/selection_evaluation.db"
        self.emotion_db = f"{cache_dir}/emotional_context.db"
        self.lifecycle_db = f"{cache_dir}/lifecycle_management.db"
        self.reflections_db = f"{cache_dir}/emotional_reflections.db"
        
        # Layer separation has its own DB (different schema than selection_log in selection DB)
        self.layer_db = f"{cache_dir}/layer_separation.db"
        
        # Initialize all subsystems
        self._init_subsystems()
        
        logger.info(f"Phase 4 Integration initialized with strategy: {selection_strategy}")
    
    def _init_subsystems(self):
        """Initialize all Phase 4 subsystems"""
        try:
            # 1. Selection System
            init_selection_system(self.selection_db)
            logger.info("✓ Selection system initialized")
            
            # 2. Lifecycle Management
            init_lifecycle_system(self.lifecycle_db)
            logger.info("✓ Lifecycle management initialized")
            
            # 3. Layer Separation
            init_layer_separation(self.layer_db, self.emotion_db)
            logger.info("✓ Layer separation initialized")
            
            # 4. Two-Process Architecture
            init_two_process_system(self.reflections_db)
            logger.info("✓ Two-process architecture initialized")
            
        except Exception as e:
            logger.error(f"Failed to initialize Phase 4 subsystems: {e}")
            raise
    
    def process_inbound_message(
        self,
        session_id: str,
        message: str,
        context: str | None = None,
        agent_context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        Process inbound message with full Phase 4 pipeline.
        
        Pipeline:
        1. Two-process emotion detection (System 1: fast) with identity adaptation
        2. Skill selection with configured strategy and identity context
        3. Layer separation logging (stable + unstable)
        4. Lifecycle management check with identity consideration
        
        Args:
            session_id: Session ID
            message: User message
            context: Optional conversation context
            agent_context: Optional agent identity context (name, role, values)
            
        Returns:
            Result with emotion, selection, and metadata
        """
        result = {
            'session_id': session_id,
            'emotion': None,
            'tone_adjustment': None,
            'selection': None,
            'warnings': None,
            'synthesis_needed': False
        }
        
        try:
            # Step 1: Fast emotion detection (System 1) with identity adaptation
            emotion_result = process_message_with_two_process(
                session_id, 
                message,
                agent_context=agent_context
            )
            result['emotion'] = emotion_result.get('emotion')
            result['tone_adjustment'] = emotion_result.get('tone_adjustment')
            
            # Step 2: Skill selection with identity context
            # Real skill catalog (was a hardcoded tool list): unique-status rows only,
            # so shadowed/ambiguous copies never enter the selection pool.
            catalog = _skill_catalog(skip_disabled=True)
            available_skills = [s["name"] for s in catalog if s.get("status") == "unique"]
            selection_result = select_skill(
                query=message,
                available_skills=available_skills,
                strategy=self.selection_strategy,
                context=context,
                session_id=session_id,
                agent_context=agent_context
            )
            result['selection'] = selection_result
            
            # Step 3: Layer separation logging
            emotional_signals = {
                'tone': 'positive' if emotion_result['emotion']['dominant'] in ['satisfaction', 'agreement'] else 'neutral',
                'frustration': emotion_result['emotion']['emotions'].get('frustration', 0.0),
                'agreement': emotion_result['emotion']['emotions'].get('agreement', 0.0),
                'doubt': emotion_result['emotion']['emotions'].get('doubt', 0.0),
                'confidence': emotion_result['emotion']['intensity']
            }
            
            layer_result = log_selection_with_layers(
                query=message,
                selected_skill=selection_result['skill'],
                strategy=selection_result['strategy'],
                confidence=selection_result['confidence'],
                emotional_signals=emotional_signals,
                session_id=session_id
            )
            result['warnings'] = layer_result.get('warnings')
            
            # Step 4: Lifecycle management - check if synthesis needed (with identity)
            synthesis_check = check_synthesis_needed(
                message, 
                context,
                agent_context=agent_context
            )
            result['synthesis_needed'] = synthesis_check.get('should_synthesize', False)
            
            if result['warnings']:
                logger.warning(f"Phase 4 warnings for session {session_id}: {result['warnings']}")
            
        except Exception as e:
            logger.error(f"Error processing inbound message: {e}")
            result['error'] = str(e)
        
        return result
    
    def analyze_session(self, session_id: str) -> dict[str, Any]:
        """
        Perform post-hoc session analysis with System 2.
        
        Args:
            session_id: Session ID
            
        Returns:
            Reflection analysis
        """
        try:
            reflection = analyze_session_with_two_process(session_id)
            
            # Get layer summary
            layer_summary = get_layer_session_summary(session_id)
            
            reflection['layer_summary'] = layer_summary
            
            logger.info(f"Session {session_id} analyzed: {reflection.get('narrative', 'N/A')}")
            
            return reflection
            
        except Exception as e:
            logger.error(f"Error analyzing session {session_id}: {e}")
            return {
                'session_id': session_id,
                'error': str(e)
            }
    
    def get_statistics(self) -> dict[str, Any]:
        """
        Get comprehensive statistics from all Phase 4 subsystems.
        
        Returns:
            Statistics dict
        """
        try:
            selection_stats = get_selection_statistics()
            lifecycle_stats = get_lifecycle_statistics()
            
            return {
                'selection': selection_stats,
                'lifecycle': lifecycle_stats,
                'config': {
                    'selection_strategy': self.selection_strategy,
                    'cache_dir': self.cache_dir
                }
            }
            
        except Exception as e:
            logger.error(f"Error getting statistics: {e}")
            return {'error': str(e)}


# Global instance
_phase4_integration: Optional[Phase4Integration] = None


def init_phase4_system(
    cache_dir: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache"),
    selection_strategy: str = 'D_hierarchical'
) -> Phase4Integration:
    """
    Initialize Phase 4 integration system.
    
    Args:
        cache_dir: Base directory for databases
        selection_strategy: Default selection strategy
        
    Returns:
        Phase4Integration instance
    """
    global _phase4_integration
    _phase4_integration = Phase4Integration(cache_dir, selection_strategy)
    return _phase4_integration


def get_phase4_integration() -> Optional[Phase4Integration]:
    """Get Phase 4 integration instance"""
    return _phase4_integration


def process_message(
    session_id: str, 
    message: str, 
    context: str | None = None,
    agent_context: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    Process message with Phase 4 pipeline.
    
    Args:
        session_id: Session ID
        message: User message
        context: Optional context
        agent_context: Optional agent identity context
        
    Returns:
        Processing result
    """
    if _phase4_integration is None:
        logger.warning("Phase 4 system not initialized, using fallback")
        return {
            'session_id': session_id,
            'emotion': {'dominant': 'neutral', 'intensity': 0.0},
            'tone_adjustment': {'tone': 'standard', 'verbosity': 'standard'},
            'selection': {'skill': None, 'confidence': 0.0, 'strategy': 'fallback'},
            'warnings': None,
            'synthesis_needed': False
        }
    
    return _phase4_integration.process_inbound_message(
        session_id, 
        message, 
        context,
        agent_context=agent_context
    )


def analyze_session(session_id: str) -> dict[str, Any]:
    """Analyze session with Phase 4"""
    if _phase4_integration is None:
        return {'session_id': session_id, 'error': 'System not initialized'}
    
    return _phase4_integration.analyze_session(session_id)


def get_phase4_statistics() -> dict[str, Any]:
    """Get Phase 4 statistics"""
    if _phase4_integration is None:
        return {'error': 'System not initialized'}
    
    return _phase4_integration.get_statistics()
