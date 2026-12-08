"""
Global Agent Identity — единая личность агента.

Создаётся ОДИН РАЗ при старте gateway.
НЕ зависит от комнаты/сессии.

Комнаты = темы разговоров, но личность одна.

Identity загружается из config.yaml:
- family: "Hermes" (семейство)
- instance: "rtx5000" (нода)
- name: "Hermes-rtx5000" (полное имя)
"""

from plugins.agent_session.identity import AgentIdentity
from gateway.identity_config import create_identity_from_config, get_identity_metadata
from typing import Optional

# Глобальная личность — ЕДИНСТВЕННАЯ для всех комнат
_global_identity: Optional[AgentIdentity] = None
_identity_metadata: Optional[dict] = None


def init_global_identity(config_path: Optional[str] = None) -> AgentIdentity:
    """
    Инициализировать глобальную личность из конфига (один раз при старте).
    
    Вызывается из gateway startup.
    
    Args:
        config_path: Путь к config.yaml (если None — ищет автоматически)
    """
    global _global_identity, _identity_metadata
    
    if _global_identity is None:
        # Загружаем из конфига
        _global_identity = create_identity_from_config(config_path)
        _identity_metadata = get_identity_metadata(config_path)
        
        print(f"✅ Global AgentIdentity initialized from config:")
        print(f"   Family: {_identity_metadata['family']}")
        print(f"   Instance: {_identity_metadata['instance']}")
        print(f"   Name: {_global_identity.name}")
        print(f"   Role: {_global_identity.role}")
    else:
        print(f"⚠️  Global AgentIdentity already initialized, reusing: {_global_identity.name}")
    
    return _global_identity


def get_global_identity() -> AgentIdentity:
    """
    Получить глобальную личность.
    
   _raises: RuntimeError если не инициализирована.
    """
    global _global_identity
    
    if _global_identity is None:
        # Ленивая инициализация из конфига
        _global_identity = create_identity_from_config()
        print(f"⚠️  Global AgentIdentity lazily initialized from config: {_global_identity.name}")
    
    return _global_identity


def get_identity_info() -> dict:
    """Получить метаданные identity (family, instance, name, short_name)."""
    global _identity_metadata
    
    if _identity_metadata is None:
        _identity_metadata = get_identity_metadata()
    
    return _identity_metadata


def reset_global_identity():
    """Сбросить глобальную личность (для тестов)."""
    global _global_identity, _identity_metadata
    _global_identity = None
    _identity_metadata = None