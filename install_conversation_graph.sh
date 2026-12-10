#!/usr/bin/env bash
# Installation script for Conversation Graph System on rtx5090
# Run this script from ~/rtx5090-agent/

set -e  # Exit on error

echo "=========================================="
echo "Conversation Graph System Installation"
echo "=========================================="
echo ""

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

# Check if we're in the right directory
if [ ! -f "gateway/run.py" ]; then
    echo -e "${RED}Error: Run this script from ~/rtx5090-agent/${NC}"
    exit 1
fi

echo "1. Checking Python dependencies..."
echo ""

# Check networkx
if python3 -c "import networkx" 2>/dev/null; then
    echo -e "${GREEN}✓ networkx already installed${NC}"
else
    echo -e "${YELLOW}→ Installing networkx...${NC}"
    pip install networkx>=3.0
    echo -e "${GREEN}✓ networkx installed${NC}"
fi

# ladybug: NOT installed — rejected by the peer decision log (fork_registry.py:
# "LadybugDB requires native library, NetworkX is simpler") and its wheel is
# CPython-3.12-only (the fleet runs 3.14). Full stack instead:
#   pip install ".[agent-session]"   # networkx + lancedb + pyarrow + numpy

echo ""
echo "2. Checking files..."
echo ""

# Check required files
REQUIRED_FILES=(
    "gateway/conversation_graph_db.py"
    "gateway/integrated_conversation_graph.py"
    "gateway/run_conversation_graph.py"
    "gateway/fork_registry.py"
    "gateway/role_manager.py"
    "gateway/global_identity.py"
    "gateway/identity_config.py"
)

MISSING_FILES=0
for file in "${REQUIRED_FILES[@]}"; do
    if [ -f "$file" ]; then
        echo -e "${GREEN}✓ $file${NC}"
    else
        echo -e "${RED}✗ $file (MISSING)${NC}"
        MISSING_FILES=$((MISSING_FILES + 1))
    fi
done

if [ $MISSING_FILES -gt 0 ]; then
    echo ""
    echo -e "${RED}Error: $MISSING_FILES required files are missing${NC}"
    echo "Make sure you've pulled the latest changes from the repository"
    exit 1
fi

echo ""
echo "3. Checking plugin..."
echo ""

if [ -d "plugins/agent_session" ]; then
    echo -e "${GREEN}✓ plugins/agent_session exists${NC}"
else
    echo -e "${RED}✗ plugins/agent_session missing${NC}"
    exit 1
fi

echo ""
echo "4. Running smoke tests..."
echo ""

if [ -f "test_conversation_graph_integration.py" ]; then
    python3 test_conversation_graph_integration.py
    TEST_EXIT=$?
    
    if [ $TEST_EXIT -eq 0 ]; then
        echo -e "${GREEN}✓ All tests passed${NC}"
    else
        echo -e "${RED}✗ Tests failed${NC}"
        exit 1
    fi
else
    echo -e "${YELLOW}⚠ Test file not found, skipping tests${NC}"
fi

echo ""
echo "5. Checking HERMES_HOME..."
echo ""

if [ -z "$HERMES_HOME" ]; then
    echo -e "${YELLOW}⚠ HERMES_HOME not set, using default ~/.hermes${NC}"
    HERMES_HOME="$HOME/.hermes"
else
    echo -e "${GREEN}✓ HERMES_HOME=$HERMES_HOME${NC}"
fi

# Check if HERMES_HOME exists
if [ -d "$HERMES_HOME" ]; then
    echo -e "${GREEN}✓ $HERMES_HOME exists${NC}"
else
    echo -e "${YELLOW}→ Creating $HERMES_HOME...${NC}"
    mkdir -p "$HERMES_HOME"
    echo -e "${GREEN}✓ Created${NC}"
fi

echo ""
echo "6. Optional: Migrate history from state.db"
echo ""

read -p "Do you want to migrate history from state.db? (y/n) " -n 1 -r
echo
if [[ $REPLY =~ ^[Yy]$ ]]; then
    if [ -f "$HERMES_HOME/state.db" ]; then
        echo -e "${YELLOW}→ Running migration...${NC}"
        python3 gateway/migrate_history.py
        echo -e "${GREEN}✓ Migration complete${NC}"
    else
        echo -e "${YELLOW}⚠ state.db not found at $HERMES_HOME/state.db, skipping migration${NC}"
    fi
fi

echo ""
echo "=========================================="
echo -e "${GREEN}Installation complete!${NC}"
echo "=========================================="
echo ""
echo "Next steps:"
echo "1. Restart gateway: systemctl --user restart hermes-gateway.service"
echo "   Or from external shell: hermes gateway restart"
echo ""
echo "2. Verify installation:"
echo "   ls -lh $HERMES_HOME/conversation_graph*.json"
echo ""
echo "3. Check logs:"
echo "   journalctl --user -u hermes-gateway.service | grep -i graph"
echo ""
echo "Documentation:"
echo "- CONVERSATION_GRAPH_README.md"
echo "- INSTALLATION_GUIDE_RTX5090.md"
echo ""