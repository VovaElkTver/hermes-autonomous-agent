"""
Fork Registry — протоколирование параллельных веток /fork.

Регистрирует:
- Когда создан форк (from_msg_id → fork_id)
- Как шёл диалог в форке (участники, темы, решения)
- Слияние или обрыв форка
- Итоги форка (результаты, выводы)
"""

import os
import sys
import json
import tempfile
import fcntl
import logging
from datetime import datetime, timedelta
from typing import List, Dict, Optional, Any
from enum import Enum

# Настройка логирования
logger = logging.getLogger(__name__)

# Добавляем путь
local_path = os.path.expanduser("~/.local/lib/python3.12/site-packages")
if local_path not in sys.path:
    sys.path.insert(0, local_path)

project_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_path not in sys.path:
    sys.path.insert(0, project_path)


class ForkStatus(Enum):
    """Статус форка"""
    ACTIVE = "active"          # Форк активен, идёт диалог
    MERGED = "merged"          # Форк слит с основной сессией
    ABANDONED = "abandoned"    # Форк abandoned (обрван)
    COMPLETED = "completed"    # Форк завершён, результаты зафиксированы


class ForkRegistry:
    """
    Реестр форков для протоколирования параллельных веток.
    
    Хранит:
    - Метаданные форка (когда создан, от кого, в какой комнате)
    - Статус (active/merged/abandoned/completed)
    - Участники форка
    - Ключевые темы и решения
    - Итоги (если форк завершён)
    """
    
    def __init__(self, registry_path: str = None):
        """
        Args:
            registry_path: Путь к файлу реестра (по умолчанию $HERMES_HOME/fork_registry.json)
        """
        if registry_path is None:
            # Use HERMES_HOME from environment, fallback to ~/.hermes-dev
            hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes-dev"))
            registry_path = os.path.join(hermes_home, "fork_registry.json")
        
        self.registry_path = registry_path
        self.forks = {}  # {fork_id: fork_data}
        
        # Загружаем если есть
        if os.path.exists(registry_path):
            self._load()
            print(f"✅ ForkRegistry loaded from: {registry_path}")
        else:
            print(f"✅ ForkRegistry initialized: {registry_path}")
    
    def _load(self):
        """Загрузить реестр"""
        try:
            with open(self.registry_path, 'r', encoding='utf-8') as f:
                self.forks = json.load(f)
        except Exception as e:
            print(f"⚠️  Error loading registry: {e}")
            self.forks = {}
    
    def _save(self):
        """Сохранить реестр с file locking и атомарной записью"""
        os.makedirs(os.path.dirname(self.registry_path), exist_ok=True)
        
        # Атомарная запись: temp file → rename
        fd, temp_path = tempfile.mkstemp(
            dir=os.path.dirname(self.registry_path),
            suffix='.tmp',
            prefix='fork_registry_'
        )
        
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                # File locking для конкурентного доступа
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                try:
                    json.dump(self.forks, f, ensure_ascii=False, indent=2)
                finally:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            
            # Атомарный rename
            os.rename(temp_path, self.registry_path)
            
        except Exception as e:
            # Очистка при ошибке
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            print(f"⚠️  Error saving registry: {e}")
            raise
    
    def register_fork(self,
                     fork_id: str,
                     from_msg_id: str,
                     source_room: str,
                     fork_room: str,
                     initiator: str = "Hermes-rtx5000",
                     metadata: Dict[str, Any] = None) -> str:
        """
        Зарегистрировать создание форка.
        
        Args:
            fork_id: ID форка
            from_msg_id: ID сообщения-источника
            source_room: Исходная комната
            fork_room: Комната форка
            initiator: Инициатор форка
            metadata: Дополнительная метаинформация
            
        Returns:
            fork_id
        """
        fork_data = {
            'fork_id': fork_id,
            'from_msg_id': from_msg_id,
            'source_room': source_room,
            'fork_room': fork_room,
            'initiator': initiator,
            'created_at': datetime.now().isoformat(),
            'status': ForkStatus.ACTIVE.value,
            'participants': [initiator],
            'topics': [],
            'decisions': [],
            'outcomes': None,
            'metadata': metadata or {}
        }
        
        self.forks[fork_id] = fork_data
        self._save()
        
        print(f"✅ Fork registered: {fork_id}")
        print(f"   Source: {source_room} → Fork: {fork_room}")
        print(f"   Initiator: {initiator}")
        
        return fork_id
    
    def add_participant(self, fork_id: str, participant: str):
        """
        Добавить участника в форк.
        
        Args:
            fork_id: ID форка
            participant: Участник
        """
        if fork_id not in self.forks:
            print(f"⚠️  Fork not found: {fork_id}")
            return
        
        if participant not in self.forks[fork_id]['participants']:
            self.forks[fork_id]['participants'].append(participant)
            self._save()
            print(f"✅ Participant added to {fork_id}: {participant}")
    
    def add_topic(self, fork_id: str, topic: str):
        """
        Добавить тему обсуждения в форк.
        
        Args:
            fork_id: ID форка
            topic: Тема
        """
        if fork_id not in self.forks:
            print(f"⚠️  Fork not found: {fork_id}")
            return
        
        self.forks[fork_id]['topics'].append({
            'topic': topic,
            'added_at': datetime.now().isoformat()
        })
        self._save()
        print(f"✅ Topic added to {fork_id}: {topic}")
    
    def add_decision(self, fork_id: str, decision: str, rationale: str = ""):
        """
        Добавить решение, принятое в форке.
        
        Args:
            fork_id: ID форка
            decision: Решение
            rationale: Обоснование
        """
        if fork_id not in self.forks:
            print(f"⚠️  Fork not found: {fork_id}")
            return
        
        self.forks[fork_id]['decisions'].append({
            'decision': decision,
            'rationale': rationale,
            'made_at': datetime.now().isoformat()
        })
        self._save()
        print(f"✅ Decision recorded in {fork_id}: {decision}")
    
    def merge_fork(self, fork_id: str, merge_summary: str, merged_to_room: str = None):
        """
        Слить форк с основной сессией.
        
        Args:
            fork_id: ID форка
            merge_summary: Резюме слияния
            merged_to_room: Комната куда слит форк (по умолчанию — исходная)
        """
        if fork_id not in self.forks:
            print(f"⚠️  Fork not found: {fork_id}")
            return
        
        fork = self.forks[fork_id]
        fork['status'] = ForkStatus.MERGED.value
        fork['merged_at'] = datetime.now().isoformat()
        fork['merge_summary'] = merge_summary
        fork['merged_to_room'] = merged_to_room or fork['source_room']
        
        self._save()
        print(f"✅ Fork merged: {fork_id}")
        print(f"   Summary: {merge_summary}")
        print(f"   Merged to: {fork['merged_to_room']}")
    
    def abandon_fork(self, fork_id: str, reason: str):
        """
        Обратить форк (прервать диалог).
        
        Args:
            fork_id: ID форка
            reason: Причина обрыва
        """
        if fork_id not in self.forks:
            print(f"⚠️  Fork not found: {fork_id}")
            return
        
        fork = self.forks[fork_id]
        fork['status'] = ForkStatus.ABANDONED.value
        fork['abandoned_at'] = datetime.now().isoformat()
        fork['abandon_reason'] = reason
        
        self._save()
        print(f"⚠️  Fork abandoned: {fork_id}")
        print(f"   Reason: {reason}")
    
    def complete_fork(self, fork_id: str, outcomes: Dict[str, Any]):
        """
        Завершить форк с фиксацией результатов.
        
        Args:
            fork_id: ID форка
            outcomes: Результаты форка
        """
        if fork_id not in self.forks:
            print(f"⚠️  Fork not found: {fork_id}")
            return
        
        fork = self.forks[fork_id]
        fork['status'] = ForkStatus.COMPLETED.value
        fork['completed_at'] = datetime.now().isoformat()
        fork['outcomes'] = outcomes
        
        self._save()
        print(f"✅ Fork completed: {fork_id}")
        print(f"   Outcomes: {json.dumps(outcomes, ensure_ascii=False, indent=2)}")
    
    def get_fork_status(self, fork_id: str) -> Optional[Dict[str, Any]]:
        """
        Получить статус форка.
        
        Args:
            fork_id: ID форка
            
        Returns:
            Данные форка или None
        """
        return self.forks.get(fork_id)
    
    def get_active_forks(self) -> List[Dict[str, Any]]:
        """Получить все активные форки"""
        return [
            fork for fork in self.forks.values()
            if fork['status'] == ForkStatus.ACTIVE.value
        ]
    
    def get_forks_by_room(self, room_id: str) -> List[Dict[str, Any]]:
        """Получить форки по комнате"""
        return [
            fork for fork in self.forks.values()
            if fork['source_room'] == room_id or fork['fork_room'] == room_id
        ]
    
    def get_registry_summary(self) -> Dict[str, Any]:
        """Получить сводку по реестру"""
        status_counts = {}
        for fork in self.forks.values():
            status = fork['status']
            status_counts[status] = status_counts.get(status, 0) + 1
        
        return {
            'total_forks': len(self.forks),
            'status_counts': status_counts,
            'active_forks': len(self.get_active_forks()),
            'registry_path': self.registry_path
        }
    
    def cleanup_old_forks(self, max_age_days: int = 30) -> int:
        """
        Удалить старые завершённые форки.
        
        Args:
            max_age_days: максимальный возраст форка в днях
            
        Returns:
            Количество удалённых форков
        """
        cutoff = datetime.now() - timedelta(days=max_age_days)
        to_remove = []
        
        for fork_id, fork_data in self.forks.items():
            if fork_data['status'] in ['merged', 'abandoned', 'completed']:
                # Проверяем время завершения
                completed_at_str = (
                    fork_data.get('merged_at') or 
                    fork_data.get('abandoned_at') or 
                    fork_data.get('completed_at')
                )
                
                if completed_at_str:
                    try:
                        completed_at = datetime.fromisoformat(completed_at_str)
                        if completed_at < cutoff:
                            to_remove.append(fork_id)
                    except (ValueError, TypeError):
                        # Если не удалось распарсить — пропускаем
                        continue
        
        for fork_id in to_remove:
            del self.forks[fork_id]
        
        if to_remove:
            self._save()
            print(f"🧹 Cleaned up {len(to_remove)} old forks (>{max_age_days} days)")
        
        return len(to_remove)


def main():
    """Тест ForkRegistry"""
    logger.info("=== Testing ForkRegistry ===")
    print()
    
    # Создаём реестр
    registry = ForkRegistry()
    print()
    
    # 1. Регистрируем форк
    logger.info("1. Registering fork:")
    fork_id = registry.register_fork(
        fork_id="fork_debug_001",
        from_msg_id="msg_123",
        source_room="rtx5000",
        fork_room="debug_branch",
        initiator="Hermes-rtx5000",
        metadata={'purpose': 'Тестирование параллельного диалога'}
    )
    print()
    
    # 2. Добавляем участников
    logger.info("2. Adding participants:")
    registry.add_participant(fork_id, "@vovak:mx.elk.mobi")
    registry.add_participant(fork_id, "observer_agent")
    print()
    
    # 3. Добавляем темы
    logger.info("3. Adding topics:")
    registry.add_topic(fork_id, "Архитектура графа диалогов")
    registry.add_topic(fork_id, "Система ролей")
    print()
    
    # 4. Добавляем решения
    logger.info("4. Recording decisions:")
    registry.add_decision(
        fork_id,
        "Использовать NetworkX для графа",
        "LadybugDB требует нативную библиотеку, NetworkX проще"
    )
    registry.add_decision(
        fork_id,
        "Добавить RoleManager",
        "Нужна гибкая система ролей для разных комнат"
    )
    print()
    
    # 5. Слияние форка
    logger.info("5. Merging fork:")
    registry.merge_fork(
        fork_id,
        merge_summary="Форк успешно протестирован, все компоненты работают",
        merged_to_room="rtx5000"
    )
    print()
    
    # 6. Сводка
    logger.info("6. Registry summary:")
    summary = registry.get_registry_summary()
    print(f"   Total forks: {summary['total_forks']}")
    print(f"   Status counts: {summary['status_counts']}")
    print(f"   Active forks: {summary['active_forks']}")
    print()
    
    # 7. Проверяем статус форка
    logger.info("7. Fork status:")
    fork_status = registry.get_fork_status(fork_id)
    print(f"   Status: {fork_status['status']}")
    print(f"   Topics: {len(fork_status['topics'])}")
    print(f"   Decisions: {len(fork_status['decisions'])}")
    print(f"   Participants: {fork_status['participants']}")
    print()
    
    logger.info("✅ ForkRegistry test PASSED!")


if __name__ == "__main__":
    main()