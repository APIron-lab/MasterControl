from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
import re

from .config import AiConfig, AiProfileConfig, AiProviderConfig, MasconConfig, expand_path
from .services import DoctorItem, run_cmd, which


@dataclass(slots=True)
class AiRequest:
    task: str
    prompt: str
    target_path: Path | None = None
    extra_context: list[str] = field(default_factory=list)


@dataclass(slots=True)
class AiResponse:
    provider: str
    ok: bool
    stdout: str
    stderr: str
    exit_code: int


class AiProvider(Protocol):
    name: str
    config: AiProviderConfig

    def available(self) -> bool: ...

    def run(self, request: AiRequest) -> AiResponse: ...


@dataclass(slots=True)
class ProviderStatus:
    name: str
    type: str
    enabled: bool
    available: bool
    command: str
    model: str
    detail: str


@dataclass(slots=True)
class LocalModelCandidate:
    runtime: str
    title: str
    model: str = ""
    model_path: str = ""
    command: str = ""
    base_url: str = ""
    available: bool = False
    detail: str = ""


class BaseCliProvider:
    def __init__(self, name: str, config: AiProviderConfig) -> None:
        self.name = name
        self.config = config

    def available(self) -> bool:
        return self.config.enabled and bool(self.config.command) and which(self.config.command)

    def build_command(self, request: AiRequest) -> list[str]:
        raise NotImplementedError

    def run(self, request: AiRequest) -> AiResponse:
        cmd = self.build_command(request)
        result = run_cmd(cmd)
        return AiResponse(
            provider=self.name,
            ok=result.ok,
            stdout=result.stdout,
            stderr=result.stderr,
            exit_code=result.code,
        )


class CodexCliProvider(BaseCliProvider):
    def build_command(self, request: AiRequest) -> list[str]:
        return [self.config.command, request.prompt]


class ClaudeCliProvider(BaseCliProvider):
    def build_command(self, request: AiRequest) -> list[str]:
        return [self.config.command, "-p", request.prompt]


class OllamaProvider(BaseCliProvider):
    def build_command(self, request: AiRequest) -> list[str]:
        model = self.config.model or "qwen3-coder"
        return [self.config.command, "run", model, request.prompt]


def ai_doctor_item(key: str, status: str, detail: str) -> DoctorItem:
    return DoctorItem(key=key, status=status, detail=detail)


def get_ai_provider_config(ai_config: AiConfig, name: str) -> AiProviderConfig | None:
    return ai_config.providers.get(name)


def build_provider(name: str, config: AiProviderConfig) -> AiProvider:
    if name == "claude":
        return ClaudeCliProvider(name, config)
    if config.type == "ollama" or name == "local":
        return OllamaProvider(name, config)
    return CodexCliProvider(name, config)


def provider_statuses(ai_config: AiConfig) -> list[ProviderStatus]:
    statuses: list[ProviderStatus] = []
    for name, provider_config in ai_config.providers.items():
        provider = build_provider(name, provider_config)
        available = provider.available()
        detail = "available" if available else "not found"
        if not provider_config.enabled:
            detail = "disabled"
        if provider_config.type == "ollama" and not provider_config.model:
            detail = "model not configured"
        statuses.append(
            ProviderStatus(
                name=name,
                type=provider_config.type,
                enabled=provider_config.enabled,
                available=available,
                command=provider_config.command,
                model=provider_config.model,
                detail=detail,
            )
        )
    return statuses


def resolve_provider_name(config: MasconConfig, task: str, explicit_provider: str | None = None) -> str:
    if explicit_provider:
        return explicit_provider
    task_provider = config.ai.default_task_provider.get(task)
    if task_provider:
        return task_provider
    return config.ai.default_provider or config.ai.fallback_provider


def resolve_provider(config: MasconConfig, task: str, explicit_provider: str | None = None) -> AiProvider:
    provider_name = resolve_provider_name(config, task, explicit_provider=explicit_provider)
    provider_config = get_ai_provider_config(config.ai, provider_name)
    if provider_config is None:
        fallback = get_ai_provider_config(config.ai, config.ai.fallback_provider)
        if fallback is None:
            raise RuntimeError(f"Unknown AI provider: {provider_name}")
        return build_provider(config.ai.fallback_provider, fallback)
    return build_provider(provider_name, provider_config)


def build_task_prompt(task: str, target: str) -> str:
    if task == "review":
        return (
            f"Review the code or project at `{target}`. "
            "Focus on bugs, risks, regressions, and missing tests. Keep the response concise and actionable."
        )
    if task == "explain":
        return (
            f"Explain the file or directory at `{target}`. "
            "Summarize its purpose, main components, and how it is likely used."
        )
    if task == "plan":
        return (
            f"Create an implementation plan for this task: {target}. "
            "Focus on pragmatic steps, risks, and validation."
        )
    return target


def build_ai_request(task: str, target: str) -> AiRequest:
    path_target = None
    if task in {"review", "explain"}:
        path_target = expand_path(target) if target not in {".", ".."} else Path(target).resolve()
    return AiRequest(
        task=task,
        prompt=build_task_prompt(task, target),
        target_path=path_target,
    )


def run_ai_task(config: MasconConfig, task: str, target: str, explicit_provider: str | None = None) -> AiResponse:
    provider = resolve_provider(config, task, explicit_provider=explicit_provider)
    request = build_ai_request(task, target)
    if not provider.config.enabled:
        raise RuntimeError(f"AI provider `{provider.name}` is disabled in config.")
    if not provider.available():
        raise RuntimeError(f"AI provider `{provider.name}` is not available.")
    return provider.run(request)


def run_ai_prompt(config: MasconConfig, provider_name: str, prompt: str) -> AiResponse:
    provider = resolve_provider(config, "run", explicit_provider=provider_name)
    if not provider.config.enabled:
        raise RuntimeError(f"AI provider `{provider.name}` is disabled in config.")
    if not provider.available():
        raise RuntimeError(f"AI provider `{provider.name}` is not available.")
    return provider.run(AiRequest(task="run", prompt=prompt))


def _ollama_base_url() -> str:
    return "http://127.0.0.1:11434"


def detect_ollama_candidates() -> list[LocalModelCandidate]:
    command = "ollama"
    if not which(command):
        return []
    result = run_cmd([command, "list"])
    if not result.ok:
        return [
            LocalModelCandidate(
                runtime="ollama",
                title="ollama",
                command=command,
                base_url=_ollama_base_url(),
                available=False,
                detail=result.stderr or result.stdout or "ollama list failed",
            )
        ]
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) <= 1:
        return []
    candidates: list[LocalModelCandidate] = []
    for line in lines[1:]:
        model = line.split()[0]
        candidates.append(
            LocalModelCandidate(
                runtime="ollama",
                title=f"ollama:{model}",
                model=model,
                command=command,
                base_url=_ollama_base_url(),
                available=True,
                detail="model available via ollama",
            )
        )
    return candidates


def detect_llama_cpp_binaries() -> list[str]:
    binaries = []
    for name in ["llama-cli", "llama-server"]:
        if which(name):
            binaries.append(name)
    return binaries


def detect_llama_cpp_candidates() -> list[LocalModelCandidate]:
    binaries = detect_llama_cpp_binaries()
    search_dirs = [
        Path.home() / "models",
        Path.home() / "workspace" / "models",
    ]
    model_paths: list[Path] = []
    for directory in search_dirs:
        if not directory.exists():
            continue
        model_paths.extend(sorted(directory.rglob("*.gguf")))
    candidates: list[LocalModelCandidate] = []
    for model_path in model_paths:
        candidates.append(
            LocalModelCandidate(
                runtime="llama.cpp",
                title=f"llama.cpp:{model_path.name}",
                model_path=str(model_path),
                command=binaries[0] if binaries else "",
                available=bool(binaries),
                detail="llama.cpp model candidate",
            )
        )
    return candidates


def detect_local_candidates() -> list[LocalModelCandidate]:
    return [*detect_ollama_candidates(), *detect_llama_cpp_candidates()]


def slugify_profile_name(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", value.strip().lower()).strip("-")
    return slug or "local-llm"


def profile_display_target(profile: AiProfileConfig) -> str:
    if profile.type == "ollama":
        return profile.model
    return profile.model_path


def profile_summary(name: str, profile: AiProfileConfig, is_default: bool = False) -> str:
    target = profile_display_target(profile)
    default_text = " default" if is_default else ""
    label = f" | {profile.label}" if profile.label else ""
    return f"{name} | {profile.type}{default_text} | {target}{label}"


def resolve_profile_name(config: MasconConfig, explicit_profile: str | None = None) -> str:
    if explicit_profile:
        return explicit_profile
    if config.ai.default_profile:
        return config.ai.default_profile
    if config.ai.profiles:
        return next(iter(config.ai.profiles))
    raise RuntimeError("No AI profiles are registered. Run `mascon ai register` first.")


def resolve_profile(config: MasconConfig, explicit_profile: str | None = None) -> tuple[str, AiProfileConfig]:
    name = resolve_profile_name(config, explicit_profile=explicit_profile)
    profile = config.ai.profiles.get(name)
    if profile is None:
        raise RuntimeError(f"Unknown AI profile: {name}")
    return name, profile


def run_profile_prompt(config: MasconConfig, prompt: str, explicit_profile: str | None = None) -> AiResponse:
    name, profile = resolve_profile(config, explicit_profile=explicit_profile)
    if profile.type == "ollama":
        command = profile.command or "ollama"
        if not which(command):
            raise RuntimeError(f"Ollama command not found: {command}")
        result = run_cmd([command, "run", profile.model, prompt])
    elif profile.type == "llama.cpp":
        command = profile.command or "llama-cli"
        if not which(command):
            raise RuntimeError(f"llama.cpp command not found: {command}")
        model_path = expand_path(profile.model_path)
        if not model_path.exists():
            raise RuntimeError(f"Model path not found: {model_path}")
        result = run_cmd([command, "-m", str(model_path), "-p", prompt, "-n", "256"])
    else:
        raise RuntimeError(f"Unsupported profile type: {profile.type}")
    return AiResponse(
        provider=name,
        ok=result.ok,
        stdout=result.stdout,
        stderr=result.stderr,
        exit_code=result.code,
    )


def build_chat_prompt(history: list[tuple[str, str]], user_message: str) -> str:
    lines = ["You are a helpful local development assistant."]
    for role, content in history:
        lines.append(f"{role}: {content}")
    lines.append(f"user: {user_message}")
    lines.append("assistant:")
    return "\n".join(lines)


def collect_ai_doctor(config: MasconConfig) -> tuple[list[DoctorItem], list[str]]:
    items: list[DoctorItem] = [ai_doctor_item("ai config", "ok", "loaded")]
    suggestions: list[str] = []
    statuses = provider_statuses(config.ai)

    for status in statuses:
        enabled_label = "enabled" if status.enabled else "disabled"
        if not status.enabled:
            items.append(ai_doctor_item(status.name, "warn", f"{enabled_label}, {status.type}"))
            continue
        if status.available:
            items.append(ai_doctor_item(status.name, "ok", f"{status.type}, available"))
        else:
            severity = "warn"
            detail = f"{status.type}, {status.detail}"
            if status.type == "ollama" and not status.model:
                severity = "fail"
                suggestions.append("Set `ai.providers.local.model` in config.")
            else:
                suggestions.append(f"Install or expose `{status.command}` in PATH.")
            items.append(ai_doctor_item(status.name, severity, detail))

        if status.type == "ollama":
            if status.model:
                items.append(ai_doctor_item("local model", "ok", status.model))
            else:
                items.append(ai_doctor_item("local model", "fail", "model not configured"))

    if config.ai.profiles:
        items.append(ai_doctor_item("profiles", "ok", f"{len(config.ai.profiles)} registered"))
        if config.ai.default_profile:
            if config.ai.default_profile in config.ai.profiles:
                items.append(ai_doctor_item("default profile", "ok", config.ai.default_profile))
            else:
                items.append(ai_doctor_item("default profile", "fail", f"missing: {config.ai.default_profile}"))
                suggestions.append("Run `mascon ai use <name>` to choose a valid default profile.")
    else:
        items.append(ai_doctor_item("profiles", "warn", "no local AI profiles registered"))
        suggestions.append("Run `mascon ai register` to add a local model profile.")

    if not statuses:
        items.append(ai_doctor_item("providers", "fail", "no AI providers configured"))
        suggestions.append("Add an `[ai.providers.*]` section to config.")

    return items, sorted(set(suggestions))
