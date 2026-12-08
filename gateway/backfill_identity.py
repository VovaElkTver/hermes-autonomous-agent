"""
Backfill identity для всех сообщений в графе.

Проставляет identity='Hermes-rtx5000' всем сообщениям у которых нет поля identity.
Также нормализует поля: content → text, tool → assistant.
"""

import os
import sys
import json

# Добавляем путь
local_path = os.path.expanduser("~/.local/lib/python3.12/site-packages")
if local_path not in sys.path:
    sys.path.insert(0, local_path)

import networkx as nx


def backfill_identity(graph_path: str, identity: str = "Hermes-rtx5000"):
    """
    Backfill identity и нормализация полей.
    
    Args:
        graph_path: Путь к графу
        identity: Значение identity для проставления
    """
    print(f"📦 Loading graph from: {graph_path}")
    
    # Загружаем граф
    with open(graph_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    
    # Создаём граф
    graph = nx.DiGraph()
    
    # Восстанавливаем узлы (теперь в dict формате)
    nodes = data.get('nodes', {})
    if isinstance(nodes, dict):
        for node_id, node_data in nodes.items():
            graph.add_node(node_id, **node_data)
    else:
        # Старый формат (list)
        for node in nodes:
            node_id = node.pop('id')
            graph.add_node(node_id, **node)
    
    # Восстанавливаем рёбра
    for edge in data.get('edges', []):
        graph.add_edge(edge['from'], edge['to'], **edge.get('data', {}))
    
    print(f"   Loaded {len(graph.nodes)} nodes, {len(graph.edges)} edges")
    
    # Backfill
    identity_count = 0
    text_normalized = 0
    role_mapped = 0
    
    for node_id, node_data in graph.nodes(data=True):
        if node_data.get('type') != 'message':
            continue
        
        # GAP 2: Добавляем identity если нет
        if 'identity' not in node_data or not node_data['identity']:
            node_data['identity'] = identity
            identity_count += 1
        
        # GAP 4: Нормализуем content → text
        if 'content' in node_data and 'text' not in node_data:
            node_data['text'] = node_data['content']
            text_normalized += 1
        
        # GAP 5: Маппинг tool → assistant
        if node_data.get('role') == 'tool':
            node_data['role'] = 'assistant'
            role_mapped += 1
    
    print(f"   Backfilled identity: {identity_count} messages")
    print(f"   Normalized content→text: {text_normalized} messages")
    print(f"   Mapped tool→assistant: {role_mapped} messages")
    
    # Сохраняем обратно
    output_data = {
        'nodes': {
            node_id: data
            for node_id, data in graph.nodes(data=True)
        },
        'edges': [
            {'from': u, 'to': v, 'data': d}
            for u, v, d in graph.edges(data=True)
        ]
    }
    
    with open(graph_path, 'w', encoding='utf-8') as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)
    
    print(f"✅ Backfill complete: {graph_path}")


if __name__ == "__main__":
    _home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
    graph_path = os.path.join(_home, "conversation_graph_migrated.json")
    backfill_identity(graph_path)