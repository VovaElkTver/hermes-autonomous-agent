"""
iteration_detector — детектор итеративных запросов.

Определяет когда пользовательский запрос содержит список задач
и преобразует его в /for команду для итеративного исполнения.

Использование:
    from gateway.iteration_detector import detect_iterative_request
    
    result = detect_iterative_request("поручи omp 1 2 3")
    if result['is_iterative']:
        # Использовать /for mechanism
        command = result['for_command']
    else:
        # Обычное исполнение
"""

import re
from typing import Optional


def detect_iterative_request(message: str) -> dict:
    """
    Определить является ли запрос итеративным (список задач).
    
    Args:
        message: Текст сообщения пользователя
        
    Returns:
        {
            'is_iterative': bool,
            'items': list[str],  # Извлечённые элементы списка
            'for_command': str,  # Готовая /for команда (если is_iterative)
            'reason': str        # Почему определённо как итеративный
        }
    """
    message = message.strip()
    
    # Паттерн 1: Явные нумерованные списки
    # "1. Task one\n2. Task two\n3. Task three"
    numbered_pattern = r'^\s*(\d+)[.)]\s+(.+)$'
    matches = re.findall(numbered_pattern, message, re.MULTILINE)
    
    if len(matches) > 1:
        items = [task_text for _, task_text in matches]
        return {
            'is_iterative': True,
            'items': items,
            'for_command': f"/for item in {{{', '.join(items)}}} execute each item",
            'reason': f'Explicit numbered list with {len(items)} items'
        }
    
    # Паттерн 2: Ссылка на предыдущий список
    # "поручи omp 1 2 3" или "сделай 1, 2, 3"
    # Извлекаем числа после ключевых слов
    delegation_keywords = r'(поручи|делай|выполни|сделай|запусти)'
    numbers_pattern = rf'{delegation_keywords}\s+.*?\b(\d+(?:\s*,?\s*\d+)*)'
    
    match = re.search(numbers_pattern, message, re.IGNORECASE)
    if match:
        numbers_str = match.group(2)
        # Извлекаем все числа
        numbers = [n.strip() for n in numbers_str.split(',')]
        numbers = [n for n in numbers if n.isdigit()]
        
        if len(numbers) > 1:
            # Это ссылка на задачи из контекста
            # Нужно извлечь их из предыдущего контекста
            # Пока возвращаем как есть
            return {
                'is_iterative': True,
                'items': numbers,  # Это ID задач, не тексты
                'for_command': None,  # Нужен контекст для построения
                'reason': f'Reference to tasks {numbers} (need context)'
            }
    
    # Паттерн 3: Явное упоминание /for
    if message.startswith('/for'):
        return {
            'is_iterative': True,
            'items': [],  # Уже в формате /for
            'for_command': message,
            'reason': 'Explicit /for command'
        }
    
    # Не итеративный запрос
    return {
        'is_iterative': False,
        'items': [],
        'for_command': None,
        'reason': 'Not an iterative request'
    }


def extract_task_list_from_context(message: str, context: Optional[str] = None) -> list[str]:
    """
    Извлечь список задач из сообщения и контекста.
    
    Args:
        message: Текущее сообщение
        context: Предыдущий контекст (если есть)
        
    Returns:
        Список задач (тексты или ID)
    """
    # Если в сообщении есть нумерованный список — извлечь оттуда
    numbered_pattern = r'^\s*(\d+)[.)]\s+(.+)$'
    matches = re.findall(numbered_pattern, message, re.MULTILINE)
    
    if matches:
        return [task_text for _, task_text in matches]
    
    # Если ссылка на предыдущий список — нужен контекст
    # Пока возвращаем пустой список
    return []


def build_for_command(items: list[str], instruction: str = "execute") -> str:
    """
    Построить /for команду из списка элементов.
    
    Args:
        items: Список элементов
        instruction: Инструкция для каждого элемента
        
    Returns:
        Готовая /for команда
    """
    if not items:
        return ""
    
    # Формируем literal set
    items_str = ', '.join(items)
    return f"/for item in {{{items_str}}} {instruction}"


# Примеры использования
if __name__ == "__main__":
    # Тест 1: Явный нумерованный список
    result = detect_iterative_request("""
    поручи omp:
    1. Исправить ladybug_graph_db.py
    2. Создать PlanningGraph
    3. Написать миграционный скрипт
    """)
    print("Test 1:", result)
    
    # Тест 2: Ссылка на задачи
    result = detect_iterative_request("поручи omp 1 2 3")
    print("Test 2:", result)
    
    # Тест 3: Обычный запрос
    result = detect_iterative_request("создай файл test.py")
    print("Test 3:", result)