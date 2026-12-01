import copy
import json

import pytest

from agentkit.surface.validation import ValidationError, check_schema
from t1 import schema
from t1.pipeline import run_demo


def test_schema_is_accepted_by_the_strict_checker():
    check_schema(schema.OUTPUT_SCHEMA)


def test_demo_outputs_validate_and_broken_ones_fail():
    results = run_demo()
    assert len(results) == 5
    for r in results:
        schema.validate_output(r)            # raises if wrong
    good = results[0]
    broken = []
    bad = copy.deepcopy(good); del bad["decision"]; broken.append(bad)
    bad = copy.deepcopy(good); bad["decision"]["action"] = "teleport"; broken.append(bad)
    bad = copy.deepcopy(good); bad["record"]["amount_paise"] = "1180"; broken.append(bad)
    bad = copy.deepcopy(good); bad["outbound"]["guard"]["layers"] = []; broken.append(bad)
    bad = copy.deepcopy(good); bad["record"]["confidence"] = 1.5; broken.append(bad)
    for b in broken:
        with pytest.raises(ValidationError):
            schema.validate_output(b)


def test_json_schema_file_round_trips(tmp_path):
    path = tmp_path / "t1_output.schema.json"
    schema.write_json_schema(path)
    assert json.loads(path.read_text(encoding="utf-8"))["title"] == "T1 pipeline output"
