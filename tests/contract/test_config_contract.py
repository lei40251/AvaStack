from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from xavatar_common.config import load_config

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("profile", ["dev-wsl-mock.yaml", "dev-wsl-livekit-mock.yaml"])
def test_ct_017_profiles_match_json_schema_and_runtime_model(profile: str) -> None:
    schema = json.loads((ROOT / "config/schema.json").read_text(encoding="utf-8"))
    raw = yaml.safe_load((ROOT / "config/profiles" / profile).read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(raw)
    parsed = load_config(ROOT / "config/profiles" / profile)
    assert parsed.runtime.avatar_engine == "test"


def test_schema_rejects_unknown_root_keys() -> None:
    schema = json.loads((ROOT / "config/schema.json").read_text(encoding="utf-8"))
    raw = yaml.safe_load((ROOT / "config/profiles/dev-wsl-mock.yaml").read_text())
    raw["unknown"] = True
    errors = list(Draft202012Validator(schema).iter_errors(raw))
    assert errors
