from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mastercontrol.ai import (
    AiResponse,
    LocalModelCandidate,
    detect_ollama_candidates,
    provider_statuses,
    resolve_profile_name,
    resolve_provider_name,
)
from mastercontrol.cli import (
    cmd_ai_chat,
    cmd_ai_doctor,
    cmd_ai_list,
    cmd_ai_plan,
    cmd_ai_register,
    cmd_ai_review,
    cmd_ai_run,
    cmd_ai_use,
)
from mastercontrol.config import AiConfig, AiProfileConfig, MasconConfig, load_config


def make_config() -> MasconConfig:
    config = MasconConfig()
    config.ai = AiConfig()
    config.ai.profiles = {
        "chat-ja": AiProfileConfig(
            type="ollama",
            model="qwen2.5:7b",
            command="ollama",
            base_url="http://127.0.0.1:11434",
            label="Japanese chat",
        ),
        "coder": AiProfileConfig(
            type="llama.cpp",
            model_path="~/models/coder.gguf",
            command="llama-cli",
            label="Coding help",
        ),
    }
    config.ai.default_profile = "chat-ja"
    return config


class AiConfigTests(unittest.TestCase):
    def test_load_config_has_default_ai_section_and_profiles(self) -> None:
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text(
                "\n".join(
                    [
                        'profile = "default"',
                        'mode = "work"',
                        'workspace = "~/workspace"',
                        'default_aws_profile = "dev"',
                        "",
                        "[jumps]",
                        'workspace = "~/workspace"',
                        "",
                        "[ai]",
                        'default_provider = "codex"',
                        'fallback_provider = "local"',
                        'default_profile = "chat-ja"',
                        "",
                        "[ai.default_task_provider]",
                        'review = "claude"',
                        'explain = "codex"',
                        'plan = "claude"',
                        "",
                        "[ai.profiles.chat-ja]",
                        'type = "ollama"',
                        'model = "qwen2.5:7b"',
                        'command = "ollama"',
                        'base_url = "http://127.0.0.1:11434"',
                        'label = "Japanese chat"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            with patch("mastercontrol.config.CONFIG_FILE", config_path):
                config = load_config()

        self.assertEqual(config.ai.default_provider, "codex")
        self.assertEqual(config.ai.default_profile, "chat-ja")
        self.assertEqual(config.ai.profiles["chat-ja"].model, "qwen2.5:7b")

    def test_resolve_provider_name_prefers_task_mapping_and_override(self) -> None:
        config = make_config()
        self.assertEqual(resolve_provider_name(config, "review"), "claude")
        self.assertEqual(resolve_provider_name(config, "review", explicit_provider="local"), "local")

    def test_resolve_profile_name_prefers_explicit_then_default(self) -> None:
        config = make_config()
        self.assertEqual(resolve_profile_name(config), "chat-ja")
        self.assertEqual(resolve_profile_name(config, explicit_profile="coder"), "coder")


class AiProviderTests(unittest.TestCase):
    def test_provider_statuses_reflect_availability(self) -> None:
        config = make_config()
        with patch("mastercontrol.ai.which", side_effect=lambda cmd: cmd in {"codex", "ollama"}):
            statuses = provider_statuses(config.ai)

        status_map = {status.name: status for status in statuses}
        self.assertTrue(status_map["codex"].available)
        self.assertFalse(status_map["claude"].available)
        self.assertTrue(status_map["local"].available)

    def test_detect_ollama_candidates_reads_model_list(self) -> None:
        fake_result = type("Cmd", (), {"ok": True, "stdout": "NAME ID SIZE\nqwen2.5:7b abc 1 GB", "stderr": ""})()
        with (
            patch("mastercontrol.ai.which", return_value=True),
            patch("mastercontrol.ai.run_cmd", return_value=fake_result),
        ):
            candidates = detect_ollama_candidates()

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].runtime, "ollama")
        self.assertEqual(candidates[0].model, "qwen2.5:7b")


class AiCliTests(unittest.TestCase):
    def test_ai_list_outputs_profile_rows(self) -> None:
        stdout = io.StringIO()
        with (
            patch("mastercontrol.cli.load_config", return_value=make_config()),
            redirect_stdout(stdout),
        ):
            code = cmd_ai_list(type("Args", (), {})())

        output = stdout.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("chat-ja | ollama default | qwen2.5:7b | Japanese chat", output)
        self.assertIn("coder | llama.cpp | ~/models/coder.gguf | Coding help", output)

    def test_ai_doctor_json_reports_profile_state(self) -> None:
        config = make_config()
        stdout = io.StringIO()
        with (
            patch("mastercontrol.cli.load_config", return_value=config),
            patch("mastercontrol.ai.which", return_value=False),
            redirect_stdout(stdout),
        ):
            code = cmd_ai_doctor(type("Args", (), {"json": True, "quiet": False})())

        payload = json.loads(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertGreaterEqual(payload["summary"]["warn"], 1)
        self.assertEqual(payload["summary"]["fail"], 0)
        self.assertTrue(payload["suggested_actions"])

    def test_ai_review_uses_default_task_provider(self) -> None:
        stdout = io.StringIO()
        with (
            patch(
                "mastercontrol.cli.run_ai_task",
                return_value=type("Resp", (), {"ok": True, "stdout": "reviewed", "stderr": "", "provider": "claude"})(),
            ) as run_mock,
            patch("mastercontrol.cli.load_config", return_value=make_config()),
            redirect_stdout(stdout),
        ):
            code = cmd_ai_review(type("Args", (), {"path": ".", "provider": None})())

        self.assertEqual(code, 0)
        self.assertEqual(run_mock.call_args.kwargs["explicit_provider"], None)
        self.assertIn("reviewed", stdout.getvalue())

    def test_ai_plan_provider_override_is_passed_through(self) -> None:
        stdout = io.StringIO()
        with (
            patch(
                "mastercontrol.cli.run_ai_task",
                return_value=type("Resp", (), {"ok": True, "stdout": "planned", "stderr": "", "provider": "local"})(),
            ) as run_mock,
            patch("mastercontrol.cli.load_config", return_value=make_config()),
            redirect_stdout(stdout),
        ):
            code = cmd_ai_plan(type("Args", (), {"task": "add compare", "provider": "local"})())

        self.assertEqual(code, 0)
        self.assertEqual(run_mock.call_args.kwargs["explicit_provider"], "local")
        self.assertIn("planned", stdout.getvalue())

    def test_ai_use_updates_default_profile(self) -> None:
        config = make_config()
        stdout = io.StringIO()
        with (
            patch("mastercontrol.cli.load_config", return_value=config),
            patch("mastercontrol.cli.save_config") as save_mock,
            redirect_stdout(stdout),
        ):
            code = cmd_ai_use(type("Args", (), {"name": "coder"})())

        self.assertEqual(code, 0)
        self.assertEqual(config.ai.default_profile, "coder")
        save_mock.assert_called_once_with(config)
        self.assertIn("Default AI profile: coder", stdout.getvalue())

    def test_ai_run_uses_default_profile_when_not_specified(self) -> None:
        stdout = io.StringIO()
        config = make_config()
        with (
            patch("mastercontrol.cli.load_config", return_value=config),
            patch(
                "mastercontrol.cli.run_profile_prompt",
                return_value=AiResponse(provider="chat-ja", ok=True, stdout="hello", stderr="", exit_code=0),
            ) as run_mock,
            redirect_stdout(stdout),
        ):
            code = cmd_ai_run(type("Args", (), {"profile": None, "prompt": "hello"})())

        self.assertEqual(code, 0)
        self.assertEqual(run_mock.call_args.kwargs["explicit_profile"], None)
        self.assertIn("hello", stdout.getvalue())

    def test_ai_run_profile_override_is_passed_through(self) -> None:
        stdout = io.StringIO()
        config = make_config()
        with (
            patch("mastercontrol.cli.load_config", return_value=config),
            patch(
                "mastercontrol.cli.run_profile_prompt",
                return_value=AiResponse(provider="coder", ok=True, stdout="done", stderr="", exit_code=0),
            ) as run_mock,
            redirect_stdout(stdout),
        ):
            code = cmd_ai_run(type("Args", (), {"profile": "coder", "prompt": "fix this"})())

        self.assertEqual(code, 0)
        self.assertEqual(run_mock.call_args.kwargs["explicit_profile"], "coder")
        self.assertIn("done", stdout.getvalue())

    def test_ai_chat_runs_one_turn_and_exits(self) -> None:
        stdout = io.StringIO()
        with (
            patch("mastercontrol.cli.load_config", return_value=make_config()),
            patch("builtins.input", side_effect=["hello", "exit"]),
            patch(
                "mastercontrol.cli.run_profile_prompt",
                return_value=AiResponse(provider="chat-ja", ok=True, stdout="hi there", stderr="", exit_code=0),
            ) as run_mock,
            redirect_stdout(stdout),
        ):
            code = cmd_ai_chat(type("Args", (), {"profile": None})())

        self.assertEqual(code, 0)
        self.assertEqual(run_mock.call_count, 1)
        self.assertIn("Chat profile: chat-ja", stdout.getvalue())
        self.assertIn("chat-ja> hi there", stdout.getvalue())

    def test_ai_register_saves_profile_and_sets_default(self) -> None:
        config = make_config()
        config.ai.profiles = {}
        config.ai.default_profile = ""
        stdout = io.StringIO()
        candidate = LocalModelCandidate(
            runtime="ollama",
            title="ollama:qwen2.5:7b",
            model="qwen2.5:7b",
            command="ollama",
            base_url="http://127.0.0.1:11434",
            available=True,
            detail="model available via ollama",
        )

        with (
            patch("mastercontrol.cli.load_config", return_value=config),
            patch("mastercontrol.cli.detect_local_candidates", return_value=[candidate]),
            patch("builtins.input", side_effect=["1", "chat-ja", "Japanese chat"]),
            patch("mastercontrol.cli.prompt_yes_no", side_effect=[True, False]),
            patch("mastercontrol.cli.save_config") as save_mock,
            redirect_stdout(stdout),
        ):
            code = cmd_ai_register(type("Args", (), {})())

        self.assertEqual(code, 0)
        self.assertIn("chat-ja", config.ai.profiles)
        self.assertEqual(config.ai.default_profile, "chat-ja")
        save_mock.assert_called_once_with(config)
        self.assertIn("Saved profile: chat-ja", stdout.getvalue())

    def test_ai_register_reports_when_no_candidates_found(self) -> None:
        stdout = io.StringIO()
        with (
            patch("mastercontrol.cli.load_config", return_value=make_config()),
            patch("mastercontrol.cli.detect_local_candidates", return_value=[]),
            redirect_stdout(stdout),
        ):
            code = cmd_ai_register(type("Args", (), {})())

        self.assertEqual(code, 1)
        self.assertIn("No local LLM candidates were detected.", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
