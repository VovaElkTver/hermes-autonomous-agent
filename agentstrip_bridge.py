"""Fork-side shim: the bridge lives in the agentstrip package (agentstrip.hermes).

Hooks in tui_gateway/, controller/, gateway/ keep their one-line import;
the logic, versioning and tests live in the standalone repo
VovaElkTver/agentstrip, so the fork diff stays hooks-only.
"""
import sys

from agentstrip import hermes as _agentstrip_hermes

sys.modules["agentstrip_bridge"] = _agentstrip_hermes  # `import agentstrip_bridge` -> the module itself
CONFIG_PATH = _agentstrip_hermes.CONFIG_PATH
strip_line = _agentstrip_hermes.strip_line
strip_lines = _agentstrip_hermes.strip_lines
