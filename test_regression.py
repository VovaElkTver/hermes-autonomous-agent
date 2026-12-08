"""Regression tests for Phase C Task C3.

Ensures:
1. All 151 controller tests in tests/controller/ pass
2. All 63 planning tests in tests/agent/test_planning_*.py pass
3. Public APIs for controller and planning modules are intact

This file is a meta-test that verifies the test suites themselves pass.
"""

import subprocess
import sys
from pathlib import Path

import pytest

# Project root
PROJECT_ROOT = Path(__file__).parent
VENV_PYTHON = PROJECT_ROOT / ".venv" / "bin" / "python"


def _run_pytest(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    """Run pytest with the project's venv python."""
    cmd = [str(VENV_PYTHON), "-m", "pytest"] + args
    return subprocess.run(
        cmd,
        capture_output=True,
        check=False,
        text=True,
        cwd=PROJECT_ROOT,
        timeout=timeout,
    )


def _count_collected_tests(test_path: str) -> int:
    """Count the number of tests pytest would collect."""
    result = _run_pytest(["--collect-only", "-q", test_path], timeout=60)
    lines = result.stdout.strip().split("\n")
    return sum(1 for line in lines if "::" in line)


class TestControllerRegression:
    """Verify all controller tests pass."""

    def test_controller_tests_collect_151(self):
        """Ensure tests/controller/ has exactly 151 collectable tests."""
        count = _count_collected_tests("tests/controller/")
        assert count == 151, f"Expected 151 controller tests, got {count}"

    def test_controller_tests_pass(self):
        """Run all controller tests and verify they pass."""
        result = _run_pytest(["tests/controller/", "-v", "--tb=short"], timeout=180)
        assert result.returncode == 0, (
            f"Controller tests failed with return code {result.returncode}\n"
            f"STDOUT (tail):\n{result.stdout[-3000:]}"
        )
        # Verify the summary line shows 151 passed
        assert "151 passed" in result.stdout, (
            f"Expected '151 passed' in output:\n{result.stdout[-1000:]}"
        )

    def test_controller_public_api_imports(self):
        """Verify controller module public APIs can be imported."""
        # Core controller modules
        imports = [
            "from controller import decide",
            "from controller import model",
            "from controller import scope",
            "from controller import wake",
            "from controller import causal",
            "from controller import transitions",
            "from controller import barrier",
            "from controller import periodic_bounds",
            "from controller import alerts",
            "from controller import followups",
            "from controller import rrule",
            "from controller import target_accept",
            "from controller import checkrun",
            "from controller import commands",
            "from controller import forecast",
            "from controller import eta",
            "from controller import failure_analysis",
            "from controller import live_ports",
            "from controller import mandate",
            "from controller import outbox",
            "from controller import preempt",
            "from controller import pump_cli",
            "from controller import pump_lock",
            "from controller import reconcile",
            "from controller import topic_memory_shadow",
            "from controller import transport",
        ]
        
        for import_stmt in imports:
            result = subprocess.run(
                [str(VENV_PYTHON), "-c", f"import sys; sys.path.insert(0, '{PROJECT_ROOT}'); {import_stmt}"],
                capture_output=True,
                check=False,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, (
                f"Failed to import: {import_stmt}\n"
                f"Error: {result.stderr}"
            )


class TestPlanningRegression:
    """Verify all planning tests pass."""

    def test_planning_tests_collect_63(self):
        """Ensure planning tests have exactly 63 collectable tests."""
        planning_files = [
            "tests/agent/test_planning_auto_mode.py",
            "tests/agent/test_planning_coordinator.py",
            "tests/agent/test_planning_interim.py",
            "tests/agent/test_planning_multistage.py",
            "tests/agent/test_planning_router.py",
            "tests/agent/test_planning_stage_budget.py",
        ]
        total = sum(_count_collected_tests(f) for f in planning_files)
        assert total == 63, f"Expected 63 planning tests, got {total}"

    def test_planning_tests_pass(self):
        """Run all planning tests and verify they pass."""
        planning_files = [
            "tests/agent/test_planning_auto_mode.py",
            "tests/agent/test_planning_coordinator.py",
            "tests/agent/test_planning_interim.py",
            "tests/agent/test_planning_multistage.py",
            "tests/agent/test_planning_router.py",
            "tests/agent/test_planning_stage_budget.py",
        ]
        result = _run_pytest(planning_files + ["-v", "--tb=short"], timeout=120)
        assert result.returncode == 0, (
            f"Planning tests failed with return code {result.returncode}\n"
            f"STDOUT (tail):\n{result.stdout[-3000:]}"
        )
        assert "63 passed" in result.stdout, (
            f"Expected '63 passed' in output:\n{result.stdout[-1000:]}"
        )

    def test_planning_public_api_imports(self):
        """Verify planning module public APIs can be imported."""
        imports = [
            "from agent.planning_router import classify_route",
            "from agent.planning_coordinator import PlanningCoordinator",
            "from agent.planning_multistage import HermesSubagentRunner",
            "from agent.planning_coordinator import PLANNING_PURPOSE",
        ]
        
        for import_stmt in imports:
            result = subprocess.run(
                [str(VENV_PYTHON), "-c", f"import sys; sys.path.insert(0, '{PROJECT_ROOT}'); {import_stmt}"],
                capture_output=True,
                check=False,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, (
                f"Failed to import: {import_stmt}\n"
                f"Error: {result.stderr}"
            )


class TestRootIntegrationTests:
    """Verify root-level integration tests can be collected.
    
    Note: Some root-level tests (test_conversation_graph_integration.py, etc.)
    may have import issues due to being outside the tests/ directory and not
    getting the conftest.py environment setup. This is a known limitation.
    """

    def test_planning_controller_bridge_collects(self):
        """test_planning_controller_bridge.py should collect 2 tests."""
        count = _count_collected_tests("test_planning_controller_bridge.py")
        assert count == 2, f"Expected 2 tests, got {count}"

    def test_planning_integration_collects(self):
        """test_planning_integration.py should collect 4 tests."""
        count = _count_collected_tests("test_planning_integration.py")
        assert count == 4, f"Expected 4 tests, got {count}"

    def test_phase4_integration_collects(self):
        """test_phase4_integration.py should collect 6 tests."""
        count = _count_collected_tests("test_phase4_integration.py")
        assert count == 6, f"Expected 6 tests, got {count}"

    def test_queue_b4_priority_collects(self):
        """test_queue_b4_priority.py should collect 5 tests."""
        count = _count_collected_tests("test_queue_b4_priority.py")
        assert count == 5, f"Expected 5 tests, got {count}"


if __name__ == "__main__":
    # Allow running directly: python test_regression.py
    sys.exit(pytest.main([__file__, "-v"]))