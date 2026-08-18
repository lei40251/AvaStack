"""config 模块（avastack_common.config）的单元测试。

覆盖三个关键契约：
1. 默认开发 Profile（dev-wsl-mock）是“严格且无 GPU”的（FR-013）；
2. 未知配置字段会被严格模型拒绝（extra="forbid"，防静默忽略）；
3. 生产 Profile 不允许加载 test 引擎（prod 策略校验）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from avastack_common.config import AppConfig, load_config
from pydantic import ValidationError

# 仓库根目录：本文件位于 libs/python/tests/ 下，向上三级即仓库根。
ROOT = Path(__file__).parents[3]


def test_default_profile_is_strict_and_no_gpu() -> None:
    """默认 Profile 必须使用 aiortc + test 引擎，且不请求 GPU、禁止公网出口。"""
    config = load_config(ROOT / "config/profiles/dev-wsl-mock.yaml")
    assert config.runtime.media_backend == "aiortc"
    assert config.runtime.avatar_engine == "test"
    assert not config.accelerator.required
    assert not config.network.allow_public_egress


def test_unknown_config_field_fails() -> None:
    """在合法配置上追加未知字段后，AppConfig 必须校验失败（防静默忽略）。"""
    raw = yaml.safe_load((ROOT / "config/profiles/dev-wsl-mock.yaml").read_text())
    raw["surprise"] = True
    with pytest.raises(ValidationError):
        AppConfig.model_validate(raw)


def test_production_cannot_load_test_engine() -> None:
    """把 dev Profile 伪装成 prod-livekit 后，test 引擎必须被策略校验拒绝。"""
    raw = yaml.safe_load((ROOT / "config/profiles/dev-wsl-mock.yaml").read_text())
    raw["profile"] = "prod-livekit"
    raw["security"]["internal_mtls"] = True
    with pytest.raises(ValidationError):
        AppConfig.model_validate(raw)
