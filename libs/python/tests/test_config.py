from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from xavatar_common.config import AppConfig, load_config

ROOT = Path(__file__).parents[3]


def test_default_profile_is_strict_and_no_gpu() -> None:
    config = load_config(ROOT / "config/profiles/dev-wsl-mock.yaml")
    assert config.runtime.media_backend == "aiortc"
    assert config.runtime.avatar_engine == "test"
    assert not config.accelerator.required
    assert not config.network.allow_public_egress


def test_unknown_config_field_fails() -> None:
    raw = yaml.safe_load((ROOT / "config/profiles/dev-wsl-mock.yaml").read_text())
    raw["surprise"] = True
    with pytest.raises(ValidationError):
        AppConfig.model_validate(raw)


def test_production_cannot_load_test_engine() -> None:
    raw = yaml.safe_load((ROOT / "config/profiles/dev-wsl-mock.yaml").read_text())
    raw["profile"] = "prod-livekit"
    raw["security"]["internal_mtls"] = True
    with pytest.raises(ValidationError):
        AppConfig.model_validate(raw)
