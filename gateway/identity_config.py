"""
Agent Identity Configuration — загрузка identity из config.yaml.

Поддержка family/instance модели:
- family: "Hermes" (семейство агентов)
- instance: "rtx5000" (конкретная нода)
- name: "Hermes-rtx5000" (полное имя)
- short_name: "rtx5000" (короткое имя)
"""

import os
from utils import fast_safe_load  # fork YAML parser (ruamel-based); no pyyaml dep
from typing import Optional, Dict, Any
from plugins.agent_session.identity import AgentIdentity


def load_identity_from_config(config_path: Optional[str] = None) -> dict[str, Any]:
    """
    Загрузить конфигурацию identity из config.yaml.
    
    Ищет секцию 'agent' с полями:
        family: str  # семейство (Hermes)
        instance: str  # конкретная нода (rtx5000)
        name: str  # полное имя (Hermes-rtx5000)
        short_name: str  # короткое имя (rtx5000)
    
    Returns:
        Dict с ключами: family, instance, name, short_name, role, values
    """
    if config_path is None:
        # Пытаемся найти config.yaml в стандартных местах
        _home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
        candidates = [
            os.path.join(_home, "config.yaml"),
            "./config.yaml",
        ]
        
        for candidate in candidates:
            if os.path.exists(candidate):
                config_path = candidate
                break
    
    if config_path is None or not os.path.exists(config_path):
        # Fallback на дефолты
        return {
            'family': 'Hermes',
            'instance': 'unknown',
            'name': 'Hermes-unknown',
            'short_name': 'unknown',
            'role': 'assistant',
            'values': ['helpful', 'accurate', 'respectful'],
        }
    
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            config = fast_safe_load(f) or {}
        
        # Ищем identity в секции agent.identity (новая структура)
        agent_config = config.get('agent', {}).get('identity', {})
        
        # Fallback на старую структуру (agent.* напрямую)
        if not agent_config:
            agent_config = config.get('agent', {})
        
        # Извлекаем поля с дефолтами
        family = agent_config.get('family', 'Hermes')
        instance = agent_config.get('instance', 'unknown')
        name = agent_config.get('name', f'{family}-{instance}')
        short_name = agent_config.get('short_name', instance)
        role = agent_config.get('role', 'assistant')
        values = agent_config.get('values', ['helpful', 'accurate', 'respectful'])
        
        return {
            'family': family,
            'instance': instance,
            'name': name,
            'short_name': short_name,
            'role': role,
            'values': values,
        }
    
    except Exception as e:
        print(f"⚠️  Error loading config from {config_path}: {e}")
        # Fallback на дефолты
        return {
            'family': 'Hermes',
            'instance': 'unknown',
            'name': 'Hermes-unknown',
            'short_name': 'unknown',
            'role': 'assistant',
            'values': ['helpful', 'accurate', 'respectful'],
        }


def create_identity_from_config(config_path: Optional[str] = None) -> AgentIdentity:
    """
    Создать AgentIdentity из конфигурации.
    
    Использует family/instance модель:
    - name = "Hermes-rtx5000"
    - role = "rtx5000" (или из конфига)
    """
    config = load_identity_from_config(config_path)
    
    return AgentIdentity(
        name=config['name'],
        role=config['role'],
        values=config['values'],
    )


def get_identity_metadata(config_path: Optional[str] = None) -> dict[str, str]:
    """
    Получить метаданные identity (family, instance, name, short_name).
    
    Useful для логирования и отладки.
    """
    config = load_identity_from_config(config_path)
    return {
        'family': config['family'],
        'instance': config['instance'],
        'name': config['name'],
        'short_name': config['short_name'],
    }


if __name__ == "__main__":
    # Тест
    print("=== Testing identity config loader ===")
    print()
    
    config = load_identity_from_config()
    print("Loaded config:")
    for key, value in config.items():
        print(f"  {key}: {value}")
    print()
    
    identity = create_identity_from_config()
    print("Created identity:")
    print(f"  name: {identity.name}")
    print(f"  role: {identity.role}")
    print(f"  values: {identity.values}")
    print()
    
    metadata = get_identity_metadata()
    print("Metadata:")
    for key, value in metadata.items():
        print(f"  {key}: {value}")