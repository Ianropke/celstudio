"""Unit tests for CoreML Depth Anything V2 model and binary lookup paths."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from unittest import mock

from engine import neural_depth


def test_find_depth_model_uses_studio_library_parent() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td).resolve()
        lib_dir = tmp_path / "library"
        model_dir = tmp_path / "models" / "DepthAnythingV2SmallF16.mlmodelc"
        lib_dir.mkdir(parents=True)
        model_dir.mkdir(parents=True)

        env = {k: v for k, v in os.environ.items() if k != "CELSTUDIO_MODELS_DIR"}
        env["STUDIO_LIBRARY_DIR"] = str(lib_dir)
        with mock.patch.dict(os.environ, env, clear=True):
            assert neural_depth.find_depth_model() == str(model_dir)


def test_find_depth_model_env_dir_takes_precedence() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td).resolve()
        env_models = tmp_path / "env_models"
        env_model = env_models / "DepthAnythingV2SmallF16.mlmodelc"
        env_model.mkdir(parents=True)

        lib_dir = tmp_path / "runtime" / "library"
        lib_model = tmp_path / "runtime" / "models" / "DepthAnythingV2SmallF16.mlmodelc"
        lib_dir.mkdir(parents=True)
        lib_model.mkdir(parents=True)

        with mock.patch.dict(
            os.environ,
            {"CELSTUDIO_MODELS_DIR": str(env_models), "STUDIO_LIBRARY_DIR": str(lib_dir)},
            clear=False,
        ):
            assert neural_depth.find_depth_model() == str(env_model)


def test_ensure_depth_binary_uses_studio_library_parent() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td).resolve()
        lib_dir = tmp_path / "library"
        bin_file = tmp_path / "bin" / "depth_anything"
        empty_engine = tmp_path / "empty_engine"
        lib_dir.mkdir(parents=True)
        empty_engine.mkdir(parents=True)
        bin_file.parent.mkdir(parents=True)
        bin_file.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        bin_file.chmod(bin_file.stat().st_mode | stat.S_IXUSR)

        with mock.patch.dict(os.environ, {"STUDIO_LIBRARY_DIR": str(lib_dir)}, clear=False), mock.patch.object(
            neural_depth, "ENGINE_ROOT", str(empty_engine)
        ):
            assert neural_depth.ensure_depth_binary() == str(bin_file)


if __name__ == "__main__":
    test_find_depth_model_uses_studio_library_parent()
    test_find_depth_model_env_dir_takes_precedence()
    test_ensure_depth_binary_uses_studio_library_parent()
    print("[PASS] test_neural_depth_lookup.py")
