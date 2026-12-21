# 回归测试：启动命令的离线约束、镜像复用和模型检查
# 各用例说明触发条件和预期行为，媒体用例需相应编解码依赖
import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "demo_cli", Path(__file__).resolve().parents[2] / "deploy/demo.py"
)
demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(demo)


# 生成最小演示配置夹具，使测试能独立控制模型挂载和镜像状态
def config():
    return {"services": {
        **{name: {"image": f"local/{name}:test"} for name in demo.BUILD_SERVICES},
        "demo-init": {"image": demo.BASE_IMAGE},
        "funasr": {"image": "official/funasr:test"},
        "demo-turn": {"image": "coturn/coturn:test"},
    }}


class DemoCliTests(unittest.TestCase):
    # 为每个用例建立隔离状态与依赖替身，避免真实操作 Docker 或共享资源
    def setUp(self):
        self.output = contextlib.ExitStack()
        self.addCleanup(self.output.close)
        self.output.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.output.enter_context(contextlib.redirect_stderr(io.StringIO()))

    # 验证默认启动与旧别名都只启动已有镜像，不隐式构建或拉取
    def test_default_and_legacy_start_never_build_or_pull(self):
        current = config()
        current["services"]["studio"]["environment"] = {"STUDIO_PORT": "29500"}
        for argv in ([], ["a"], ["start"]):
            with self.subTest(argv=argv), patch.object(demo, "configuration", return_value=current), \
                    patch.object(demo, "check", return_value=True), patch.object(demo, "run") as run:
                self.assertEqual(demo.main(argv), 0)
                command = run.call_args.args[0]
                self.assertEqual(command[-len(demo.MODEL_SERVICES):], list(demo.MODEL_SERVICES))
                self.assertIn("--no-build", command)
                self.assertEqual(command[command.index("--pull") + 1], "never")
                self.assertNotIn("--build", command)
                self.assertEqual(run.call_count, 1)

    def test_native_start_uses_port_override_for_check_and_start(self):
        with patch.object(demo, "configuration", return_value=config()) as configuration, \
                patch.object(demo, "check", return_value=True), patch.object(demo, "run") as run:
            self.assertEqual(demo.main(["--native-ports", "start"]), 0)
            command = configuration.call_args.args[0]
            self.assertEqual(command[-2:], ["-f", "-"])
            self.assertEqual(run.call_args.args[0][:len(command)], command)

    def test_native_ports_are_passed_only_to_native_compose(self):
        with patch.object(demo.subprocess, "run") as run:
            native = demo.compose(native_ports=True)
            demo.run(native + ["config", "--format", "json"], text=True)
            overlay = run.call_args.kwargs["input"]
            self.assertIn("demo-tts-relay:", overlay)
            for port in (29605, 29606, 29607):
                self.assertIn(f"127.0.0.1:{port}:{port}", overlay)
            for action in ("build", "up", "ps", "logs", "stop"):
                demo.run(native + [action])
                self.assertEqual(run.call_args.kwargs["input"], overlay.encode())
            demo.run(demo.compose() + ["up"])
            self.assertNotIn("input", run.call_args.kwargs)

    def test_start_builds_missing_qwen_and_pulls_missing_base(self):
        command = demo.compose(native_ports=True)
        with patch.object(demo, "configuration", return_value=config()), \
                patch.object(demo, "model_problems", return_value=[]), \
                patch.object(demo, "missing_images", side_effect=[["local/qwen:test"], []]) as missing, \
                patch.object(demo, "image_exists", return_value=False), \
                patch.object(demo, "run") as run:
            self.assertEqual(demo.main(["--native-ports", "--build-missing", "start"]), 0)
        calls = [call.args[0] for call in run.call_args_list]
        self.assertEqual(calls[:2], [
            ["docker", "pull", demo.PYTHON_IMAGE],
            command + ["build", "--pull=false", "qwen"],
        ])
        self.assertEqual(calls[2][:len(command) + 1], command + ["up"])
        self.assertEqual(missing.call_args.args[0], ["local/qwen:test"])

    def test_start_skips_auto_build_with_existing_images_or_missing_prerequisites(self):
        for models, images, ready in (
            ([], [], True),
            (["missing model"], ["local/qwen:test"], False),
            ([], ["local/qwen:test", "official/funasr:test"], False),
        ):
            with self.subTest(models=models, images=images), \
                    patch.object(demo, "configuration", return_value=config()), \
                    patch.object(demo, "model_problems", return_value=models), \
                    patch.object(demo, "missing_images", return_value=images), \
                    patch.object(demo, "build") as build, patch.object(demo, "run") as run:
                self.assertEqual(demo.main(["--build-missing", "start"]), 0 if ready else 1)
                build.assert_not_called()
                self.assertEqual(run.call_count, int(ready))

    # 验证模型缺失会在任何容器变更命令之前阻止启动
    def test_missing_model_stops_before_container_mutation(self):
        with patch.object(demo, "configuration", return_value=config()), \
                patch.object(demo, "model_problems", return_value=["missing model"]), \
                patch.object(demo, "missing_images", return_value=[]), \
                patch.object(demo, "run") as run:
            self.assertEqual(demo.main(["start"]), 1)
            run.assert_not_called()

    # 验证未指定构建目标时复用所有已存在的镜像
    def test_default_build_reuses_existing_images(self):
        with patch.object(demo, "missing_images", return_value=[]), \
                patch.object(demo, "run") as run:
            demo.build(config(), [])
            run.assert_not_called()

    # 验证默认构建只选择缺失镜像对应的服务
    def test_default_build_only_builds_missing_service(self):
        with patch.object(demo, "missing_images", return_value=["local/qwen:test"]), \
                patch.object(demo, "image_exists", return_value=True), \
                patch.object(demo, "run") as run:
            demo.build(config(), [])
            run.assert_called_once_with(demo.compose() + ["build", "--pull=false", "qwen"])

    # 验证显式指定服务时允许重新构建已存在的镜像
    def test_explicit_build_can_refresh_existing_service(self):
        with patch.object(demo, "image_exists", return_value=True), \
                patch.object(demo, "run") as run:
            demo.build(config(), ["studio"])
            run.assert_called_once_with(demo.compose() + ["build", "--pull=false", "studio"])

    # 验证缺少基础镜像时报告错误，不自动下载
    def test_missing_build_base_does_not_implicitly_download(self):
        with patch.object(demo, "image_exists", return_value=False), \
                patch.object(demo, "run") as run:
            with self.assertRaisesRegex(ValueError, "docker pull"):
                demo.build(config(), ["qwen"])
            run.assert_not_called()

    # 验证 stop 只停止服务，保留已有容器和数据卷
    def test_stop_preserves_containers_and_volumes(self):
        with patch.object(demo, "run") as run:
            self.assertEqual(demo.main(["stop"]), 0)
            run.assert_called_once_with(demo.compose() + ["stop"])

    # 验证必需模型文件缺失或为空均被检查拒绝
    def test_model_check_rejects_missing_and_empty_files(self):
        current = config()
        with tempfile.TemporaryDirectory() as temp:
            for (name, destination), files in demo.MODEL_FILES.items():
                folder = Path(temp) / name
                current["services"][name]["volumes"] = [
                    {"type": "bind", "target": destination, "source": str(folder)}
                ]
                for file in files:
                    path = folder / file
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"existing")
            self.assertEqual(demo.model_problems(current), [])
            missing = Path(temp) / "qwen/model.safetensors"
            missing.unlink()
            (Path(temp) / "kokoro/config.json").write_bytes(b"")
            problems = demo.model_problems(current)
            self.assertEqual(len(problems), 2)
            self.assertTrue(any(str(missing) in problem for problem in problems))


if __name__ == "__main__":
    unittest.main()
