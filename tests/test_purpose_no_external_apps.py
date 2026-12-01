"""Purpose AI inference must not depend on unrelated external app OAuth."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
from unit_ai_router import UnitAIRouter


def test_all_purpose_stages_disable_external_apps():
    router=UnitAIRouter(root=ROOT,config_path=ROOT/'config/purpose_ai_routing.json')
    for stage in ('candidate_ranking','semantic_review','independent_qa'):
        with patch('unit_ai_router.generate_persistent',return_value=({},{})) as mock:
            router.execute(stage,schema={'type':'object'},prompt='fixture')
            command=mock.call_args.args[0]
            assert command[command.index('--disable')+1]=='apps'
            assert 'mcp_servers.node_repl.enabled=false' in command
            assert command.index('--disable') < len(command)
