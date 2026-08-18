"""配置 Schema 与 Profile 契约测试（TEST-CT-017，FR-027）。

验证 config/schema.json 对开发 Profile 的强类型校验：
- 两个无 GPU Mock Profile（dev-wsl-mock、dev-wsl-livekit-mock）必须通过
  JSON Schema 校验，且运行时 avatar_engine 只能为 test（不加载真实模型，
  对应 FR-013 / TEST-DEV-002）；
- 未知根键必须被 Schema 拒绝（文档允许的字段必须在 Schema 中，未知字段
  与矛盾组合启动失败）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from avastack_common.config import load_config
from jsonschema import Draft202012Validator

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("profile", ["dev-wsl-mock.yaml", "dev-wsl-livekit-mock.yaml"])
def test_ct_017_profiles_match_json_schema_and_runtime_model(profile: str) -> None:
    """TEST-CT-017：Profile 通过 Schema 校验且运行时模型为 test（FR-027/FR-013）。

    对每个无 GPU 开发 Profile 分别执行两步验证：先用 Draft 2020-12
    校验器验证其与 config/schema.json 一致，再通过 load_config 真实
    加载配置，断言 runtime.avatar_engine == "test"（Mock/CI 允许选择
    不加载模型的引擎，见 FR-018）。
    """
    schema = json.loads((ROOT / "config/schema.json").read_text(encoding="utf-8"))
    raw = yaml.safe_load((ROOT / "config/profiles" / profile).read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(raw)
    parsed = load_config(ROOT / "config/profiles" / profile)
    assert parsed.runtime.avatar_engine == "test"


def test_schema_rejects_unknown_root_keys() -> None:
    """TEST-CT-017：未知根键必须被 Schema 拒绝（FR-027）。

    在 dev-wsl-mock Profile 中注入未知字段后，Draft 2020-12 校验必须
    产生至少一个校验错误（未知字段与矛盾组合启动失败）。
    """
    schema = json.loads((ROOT / "config/schema.json").read_text(encoding="utf-8"))
    raw = yaml.safe_load((ROOT / "config/profiles/dev-wsl-mock.yaml").read_text())
    raw["unknown"] = True
    errors = list(Draft202012Validator(schema).iter_errors(raw))
    assert errors
