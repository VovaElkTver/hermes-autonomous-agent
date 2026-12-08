"""AgentIdentity — личность агента."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class AgentIdentity:
    """Личность агента — имя, роль, ценности, цели."""
    
    def __init__(
        self,
        name: str,
        role: str,
        values: list[str] | None = None,
        goals: list[str] | None = None,
    ):
        self.name = name
        self.role = role
        self.values = values or []
        self.goals = goals or []
    
    def to_dict(self) -> dict:
        """Сериализовать в dict."""
        return {
            "name": self.name,
            "role": self.role,
            "values": self.values,
            "goals": self.goals,
        }
    
    def save(self, path: Path):
        """Сохранить в файл."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)
    
    @classmethod
    def load(cls, path: Path) -> "AgentIdentity":
        """Загрузить из файла."""
        if not path.exists():
            return cls(name="agent", role="assistant")
        
        with open(path) as f:
            data = json.load(f)
        
        return cls(
            name=data.get("name", "agent"),
            role=data.get("role", "assistant"),
            values=data.get("values", []),
            goals=data.get("goals", []),
        )

