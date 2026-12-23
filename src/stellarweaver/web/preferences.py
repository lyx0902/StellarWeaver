"""Web-only per-member preferences, immutable job settings and credential versions."""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Mapping
from typing import Any, Literal
from uuid import uuid4

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationInfo, model_validator
from sqlalchemy import text
from sqlalchemy.engine import Engine

from stellarweaver.config import GEMINI_OPENAI_BASE_URL
from stellarweaver.domain import JSONDict
from stellarweaver.runtime.soft_budget import Targets
from stellarweaver.tools.web_search import configured_tavily_api_key
from stellarweaver.web import db
from stellarweaver.web.isolation import Isolation
from stellarweaver.web.models import catalog_payload, resolve_selection
from stellarweaver.web.settings import WebDeploymentSettings, WebHarnessSettings, WebModelSettings

Service = Literal["deepseek", "gemini", "tavily"]
SERVICES = ("deepseek", "gemini", "tavily")
BOUNDS = {
    "max_retries": (0, 8),
    "fresh_tool_rounds": (1, 8),
    "max_length_continuations": (0, 10),
    "repeated_failure_soft_threshold": (1, 20),
    "repeated_failure_hard_threshold": (1, 20),
    "exploration_max_model_calls": (1, 20),
    "exploration_max_tool_calls": (1, 60),
    "exploration_timeout_seconds": (1, 300),
    "exploration_stall_rounds": (2, 10),
}
# No grant, deployment, budget enforcement or benchmark flags may be enabled by a preset.
LOCKED = {"scoped_test_grants", "budget_guidance"}
BASIC = {
    "subagent_exploration": False,
    "post_edit_lsp_diagnostics": False,
    "task_evidence": False,
    "patch_staging": False,
    "repair_controller": "off",
}
ENHANCED = {
    **BASIC,
    "subagent_exploration": True,
    "post_edit_lsp_diagnostics": True,
    "task_evidence": True,
    "repair_controller": "feedback",
}


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Preferences(Form):
    profile: Literal["existing", "standard", "enhanced", "custom"] = "existing"
    overrides: dict[str, bool | int | str] = Field(default_factory=dict)
    model: str | None = Field(None, max_length=80)
    efforts: dict[str, str] = Field(default_factory=dict, max_length=8)
    mode: Literal["auto", "repair", "read-only"] = "auto"
    history: Literal["history", "fresh"] = "history"
    auto_title: bool = True
    auto_scroll: bool = True
    theme: Literal["light", "dark", "system"] = "light"
    density: Literal["compact", "standard", "relaxed"] = "standard"
    notify: bool = False
    focus: bool = True
    collapse: bool = True
    window: int | None = Field(None, ge=2048, le=1_048_576)
    budget: Targets = Field(default_factory=Targets)
    recall: bool = True
    reuse_grants: bool = True
    discover_skills: bool = True
    chat_skills: bool = False
    commands: list[list[str]] | None = Field(None, min_length=1, max_length=12)
    source: Literal["head", "local"] = "head"
    untracked: bool = False
    delivery: Literal["isolated", "manual", "auto", "direct"] = "isolated"
    requirement_gate_mode: Literal["off", "record_only", "smart", "strict"] = "smart"
    native_search: bool = True
    tavily: bool = True

    @model_validator(mode="after")
    def check_settings(self, info: ValidationInfo) -> Preferences:
        if self.profile != "custom" and self.overrides:
            raise ValueError("Overrides require custom mode")
        if self.model is not None:
            if not self.model.strip():
                raise ValueError("Missing model")
        if not (info.context or {}).get("stored"):
            if self.model is not None:
                resolve_selection("deepseek", model=self.model)
            for model, effort in self.efforts.items():
                resolve_selection("deepseek", model=model, reasoning_effort=effort)
        for k, v in self.overrides.items():
            if k in LOCKED or k not in WebHarnessSettings.model_fields:
                raise ValueError("Unknown or locked setting")
            if k in BOUNDS:
                lo, hi = BOUNDS[k]
                if type(v) is not int or not lo <= v <= hi:
                    raise ValueError("Outside allowed range")
            elif k == "repair_controller":
                if v not in ("off", "feedback", "enforce"):
                    raise ValueError("Invalid repair controller")
            elif type(v) is not bool:
                raise ValueError("Expected a switch")
        return self


_GATE_MODES = ("off", "record_only", "smart", "strict")


def resolve_requirement_gate(
    raw: Mapping[str, Any],
    *,
    deployment_enabled: bool | None = None,
) -> JSONDict:
    """Resolve requested vs effective 4-mode requirement gate from raw preference dict."""
    dep_on = (
        WebHarnessSettings.from_env().requirement_completion_gate
        if deployment_enabled is None
        else deployment_enabled
    )
    raw_overrides = raw.get("overrides")
    overrides: Mapping[str, Any] = raw_overrides if isinstance(raw_overrides, Mapping) else {}
    legacy_flag = overrides.get("requirement_completion_gate")
    explicit_mode = raw.get("requirement_gate_mode")
    has_explicit = explicit_mode in _GATE_MODES

    if has_explicit:
        if explicit_mode == "smart" and legacy_flag is False:
            requested = "off"
            source = "migrated_legacy_false"
        else:
            requested = str(explicit_mode)
            source = "explicit"
    elif legacy_flag is False:
        requested = "off"
        source = "migrated_legacy_false"
    elif legacy_flag is True:
        requested = "smart"
        source = "migrated_legacy_true"
    else:
        requested = "smart"
        source = "default"

    if not dep_on:
        return {
            "requested": requested,
            "effective": "off",
            "source": source,
            "reason": "deployment_disabled",
        }
    return {
        "requested": requested,
        "effective": requested,
        "source": source,
        "reason": None,
    }


def _normalize_raw_gate_mode(raw: JSONDict) -> JSONDict:
    """Migrate legacy requirement_completion_gate boolean into single requirement_gate_mode."""
    if not isinstance(raw, Mapping):
        return raw
    resolved = resolve_requirement_gate(raw, deployment_enabled=True)
    cleaned = dict(raw)
    cleaned["requirement_gate_mode"] = resolved["requested"]
    if isinstance(cleaned.get("overrides"), Mapping) and "requirement_completion_gate" in cleaned["overrides"]:
        new_overrides = {
            k: v for k, v in cleaned["overrides"].items() if k != "requirement_completion_gate"
        }
        cleaned["overrides"] = new_overrides
    return cleaned


def stored(raw: JSONDict) -> Preferences:
    """Historical catalog IDs remain readable. New settings and model choices stay strict."""
    return Preferences.model_validate(_normalize_raw_gate_mode(raw), context={"stored": True})


def invalid_models(prefs: Preferences) -> list[str]:
    retired = set()
    for model in set(prefs.efforts) | ({prefs.model} if prefs.model else set()):
        try:
            resolve_selection("deepseek", model=model, reasoning_effort=prefs.efforts.get(model))
        except ValueError:
            retired.add(model)
    return sorted(retired)


PERSONAL_ONLY = {"auto_scroll", "focus", "collapse", "chat_skills", "theme", "density", "notify"}


def project_fields(raw: JSONDict) -> JSONDict:
    return {
        k: v for k, v in raw.items() if k in Preferences.model_fields and k not in PERSONAL_ONLY
    }


def restore_options(entry: JSONDict, defaults: Preferences, workspace: str | None) -> JSONDict:
    """Legacy entries have values only. Preview never grants direct editing."""
    if not entry.get("before"):
        return entry
    previews = {}
    for mode in ("values", "inherit"):
        if mode == "inherit" and (
            not workspace or entry.get("schema_version") != 2 or "before_overrides" not in entry
        ):
            continue
        raw = entry["before_overrides"] if mode == "inherit" else entry["before"]
        fields = project_fields(raw) if workspace else raw
        candidate = {**defaults.model_dump(), **fields}
        warnings = []
        if candidate.get("delivery") == "direct":
            candidate["delivery"] = "isolated"
            warnings.append("直接编辑须单独重新授权，本次恢复为隔离。")
        try:
            prefs = stored(candidate)
        except ValueError:
            continue
        invalid = invalid_models(prefs)
        if invalid:
            warnings.append("已移除失效的模型或档位，请重新选择。")
            candidate["efforts"] = {k: v for k, v in prefs.efforts.items() if k not in invalid}
            if prefs.model in invalid:
                candidate["model"] = None
        previews[mode] = dict(
            preferences=stored(candidate).model_dump(),
            pins=sorted(fields) if workspace else [],
            warnings=warnings,
        )
    return {**entry, "previews": previews}


class Update(Form):
    revision: int = Field(ge=0)
    confirm_direct: bool = False
    pins: list[str] | None = Field(None, max_length=64)
    reset: bool = False
    preferences: Preferences


class KeyUpdate(Form):
    revision: int = Field(ge=0)
    action: Literal["replace", "remove", "test"]
    secret: SecretStr | None = None


def profiles() -> dict[str, JSONDict]:
    defaults = WebHarnessSettings().model_dump(exclude=LOCKED)
    return {"standard": {**defaults, **BASIC}, "enhanced": {**defaults, **ENHANCED}}


def effective(prefs: Preferences) -> WebHarnessSettings:
    base = WebHarnessSettings.from_env().model_dump()
    dep_gate_enabled = bool(base.get("requirement_completion_gate", True))
    values = dict(profiles().get(prefs.profile, prefs.overrides))
    values.pop("requirement_completion_gate", None)
    settings = WebHarnessSettings.model_validate({**base, **values}, strict=True)
    settings.to_harness_config(repair=True, development_tools=False)
    settings.to_retry_config()
    settings.to_context_config()
    effective_gate = dep_gate_enabled and prefs.requirement_gate_mode != "off"
    return settings.model_copy(
        update={
            "scoped_test_grants": settings.scoped_test_grants and prefs.reuse_grants,
            "requirement_completion_gate": effective_gate,
        }
    )


def vault() -> AESGCM | None:
    raw = WebDeploymentSettings.from_env().preferences_key
    if not raw:
        return None
    key = base64.b64decode(raw, validate=True)
    if len(key) != 32:
        raise ValueError("Invalid Web key length")
    return AESGCM(key)


def read(engine: Engine, tenant: str, member: str) -> JSONDict:
    with db.scoped(engine, tenant) as conn:
        row = (
            conn.execute(
                text("""
            SELECT web_history,web_projects,web_preferences,web_revision,web_secrets,web_probe
            FROM sw.memberships WHERE tenant_id=:tenant AND id=:member
        """),
                {"member": member, "tenant": tenant},
            )
            .mappings()
            .one()
        )
        return dict(row)


def scoped_row(row: JSONDict, workspace: str | None) -> JSONDict:
    overrides = dict(row.get("web_projects", {}).get(workspace, {}))
    grant = overrides.pop("_direct_revision", None)
    return {
        **row,
        "web_preferences": {**row.get("web_preferences", {}), **overrides},
        "workspace": workspace if overrides else None,
        "direct_grant": grant,
    }


def snapshot(row: JSONDict) -> JSONDict:
    gate_info = resolve_requirement_gate(row["web_preferences"])
    prefs = stored(row["web_preferences"])
    return {
        "revision": row["web_revision"],
        "profile": prefs.profile,
        **({"direct_grant": row["direct_grant"]} if prefs.delivery == "direct" else {}),
        "workspace": row.get("workspace"),
        **prefs.model_dump(
            include={
                "recall",
                "reuse_grants",
                "discover_skills",
                "chat_skills",
                "commands",
                "source",
                "untracked",
                "delivery",
                "budget",
                "window",
            },
            exclude_none=True,
        ),
        "requirement_gate_mode": gate_info["effective"],
        "requirement_gate": gate_info,
        "harness": effective(prefs).model_dump(),
        "auto_title": prefs.auto_title,
        "native_search": prefs.native_search,
        "tavily": prefs.tavily,
        "key_versions": {k: item["version"] for k, item in row["web_secrets"].items()},
    }


def catalog(row: JSONDict, provider: str, enabled: frozenset[str]) -> tuple[list[JSONDict], str]:
    prefs = stored(row.get("web_preferences", {}))
    models, default = catalog_payload(
        provider, available_providers=enabled | set(row.get("web_secrets", {}))
    )
    for item in models:
        if item["id"] in prefs.efforts:
            item["default_thinking"] = prefs.efforts[item["id"]]
    return models, prefs.model if prefs.model and provider != "fake" else default


def write(
    engine: Engine,
    tenant: str,
    member: str,
    change: Update,
    provider: str,
    enabled: frozenset[str],
    *,
    workspace: str | None = None,
    window: int = 200000,
    can_sync: bool = False,
    can_writeback: bool = False,
    can_direct: bool = False,
) -> None:
    prefs = change.preferences
    if "requirement_completion_gate" in prefs.overrides:
        prefs = prefs.model_copy(
            update={
                "overrides": {
                    k: v for k, v in prefs.overrides.items() if k != "requirement_completion_gate"
                }
            }
        )
    row = read(engine, tenant, member)
    projects = dict(row["web_projects"])
    previous = stored(scoped_row(row, workspace)["web_preferences"]).model_dump()
    if change.revision != row["web_revision"]:
        raise HTTPException(409, "设置已在其他窗口更改，请刷新后再试。")
    defaults = stored(row["web_preferences"])
    if workspace:
        if change.reset:
            projects.pop(workspace, None)
            prefs = defaults
        else:
            values = prefs.model_dump()
            original = defaults.model_dump()
            pins = set(
                change.pins
                if change.pins is not None
                else project_fields(projects.get(workspace, {}))
            )
            diff = {
                k: v for k, v in project_fields(values).items() if original[k] != v or k in pins
            }
            if "profile" in diff or "overrides" in diff:
                diff.update(profile=prefs.profile, overrides=prefs.overrides)
            if diff:
                projects[workspace] = diff
            else:
                projects.pop(workspace, None)
    already_direct = bool(
        workspace
        and row["web_projects"].get(workspace, {}).get("delivery") == "direct"
        and row["web_projects"].get(workspace, {}).get("_direct_revision") is not None
    )
    if prefs.delivery == "direct" and not (
        workspace and can_direct and (change.confirm_direct or already_direct)
    ):
        raise HTTPException(403, "直接编辑仅限本机所有者在指定项目明确确认后启用。")
    current = stored(
        {**defaults.model_dump(), **projects.get(workspace, {})}
        if workspace
        else prefs.model_dump()
    ).model_dump()
    if workspace and prefs.delivery == "direct":
        # A disable/enable cycle cannot revive a stale request or queued successor.
        projects[workspace]["_direct_revision"] = (
            row["web_projects"].get(workspace, {}).get("_direct_revision", change.revision + 1)
        )
    history = [
        {
            "revision": change.revision + 1,
            "time": int(time.time()),
            "workspace": workspace,
            "schema_version": 2,
            "before_overrides": project_fields(row["web_projects"].get(workspace, {}))
            if workspace
            else {},
            "after_overrides": project_fields(projects.get(workspace, {})) if workspace else {},
            "before": previous,
            "changes": {k: v for k, v in current.items() if previous[k] != v},
            "reset": change.reset,
        },
        *row["web_history"][:29],
    ]
    if prefs.source == "local" and not can_sync:
        raise HTTPException(403, "当前部署不允许同步未提交修改。")
    if prefs.delivery != "isolated" and not can_writeback:
        raise HTTPException(403, "当前部署未授权写回。")
    if prefs.commands:
        isolation = Isolation.from_environment()
        choices = [tuple(cmd) for cmd in prefs.commands]
        if (
            not isolation
            or len(set(choices)) != len(choices)
            or not set(choices) <= set(isolation.commands)
        ):
            raise HTTPException(422, "只能选择部署登记的验证命令。")
    try:
        if prefs.window:
            from stellarweaver.web.models import build_web_model_config

            if prefs.window > window:
                raise ValueError()
            build_web_model_config(provider, prefs.window)
        effective(prefs)
        if prefs.model is not None:
            resolve_selection(
                provider, model=prefs.model, available_providers=enabled | set(row["web_secrets"])
            )
    except ValueError:
        raise HTTPException(422, "模型不可用或参数不兼容，请检查档位与失败阈值。") from None
    with db.scoped(engine, tenant) as conn:
        updated = conn.execute(
            text("""
            UPDATE sw.memberships SET web_history=CAST(:history AS jsonb),web_projects=CAST(:projects AS jsonb),web_preferences=CAST(:prefs AS jsonb),web_revision=web_revision+1
            WHERE id=:member AND tenant_id=:tenant AND web_revision=:revision RETURNING web_revision
        """),
            dict(
                member=member,
                tenant=tenant,
                revision=change.revision,
                projects=json.dumps(projects),
                history=json.dumps(history),
                prefs=(defaults if workspace else prefs).model_dump_json(),
            ),
        ).scalar()
        if updated is None:
            raise HTTPException(409, "设置已在其他窗口更改，请刷新后再试。")


def revoke_direct(engine: Engine, tenant: str, member: str, workspace: str) -> None:
    """Monotone permission reduction, independent of model, vault, checkout or tool validity."""
    with db.scoped(engine, tenant) as conn:
        params = dict(tenant=tenant, member=member, workspace=workspace)
        row = (
            conn.execute(
                text("""
            SELECT web_projects,web_revision,web_history FROM sw.memberships m
            WHERE tenant_id=:tenant AND id=:member AND role='admin' AND EXISTS(
                SELECT 1 FROM sw.workspace_grants g WHERE g.tenant_id=m.tenant_id AND g.member_id=m.id
                AND g.workspace_id=:workspace) FOR UPDATE
        """),
                params,
            )
            .mappings()
            .first()
        )
        if row is None:
            raise HTTPException(403, "无权管理此项目。")
        projects = dict(row["web_projects"])
        settings = dict(projects.get(workspace, {}))
        if settings.get("delivery") != "direct":
            return
        settings.pop("_direct_revision", None)
        settings["delivery"] = "isolated"
        projects[workspace] = settings
        history = [
            {
                "revision": row["web_revision"] + 1,
                "time": int(time.time()),
                "workspace": workspace,
                "revoked": True,
                "changes": {"delivery": "isolated"},
            },
            *row["web_history"][:29],
        ]
        conn.execute(
            text("""
            UPDATE sw.memberships SET web_projects=CAST(:projects AS jsonb),web_history=CAST(:history AS jsonb),
            web_revision=web_revision+1 WHERE tenant_id=:tenant AND id=:member
        """),
            {**params, "projects": json.dumps(projects), "history": json.dumps(history)},
        )


def key_action(
    engine: Engine, tenant: str, member: str, service: Service, change: KeyUpdate
) -> None:
    with db.scoped(engine, tenant) as conn:
        who = {"member": member, "tenant": tenant}
        row = (
            conn.execute(
                text("""
            SELECT web_history,web_secrets,web_probe,web_revision FROM sw.memberships
            WHERE tenant_id=:tenant AND id=:member FOR UPDATE
        """),
                who,
            )
            .mappings()
            .one()
        )
        if row["web_revision"] != change.revision:
            raise HTTPException(409, "配置已变化，请刷新。")
        keys = dict(row["web_secrets"])
        probe = row["web_probe"] or {}
        if change.action == "test":
            now = time.time()
            if now - probe.get("requested", 0) < 10:
                raise HTTPException(429, "请等待 10 秒后再测试。")
            probe = {"id": uuid4().hex, "service": service, "requested": now, "status": "pending"}
        else:
            if change.action == "replace":
                cipher = vault()
                if cipher is None:
                    raise HTTPException(503, "部署尚未启用密钥加密。")
                key = change.secret.get_secret_value().strip() if change.secret else ""
                if (
                    not 8 <= len(key) <= 1024
                    or not key.isascii()
                    or not key.isprintable()
                    or " " in key
                ):
                    raise HTTPException(422, "请输入有效密钥。")
                if service == "gemini" and WebModelSettings.from_env().gemini_base_url not in (
                    None,
                    GEMINI_OPENAI_BASE_URL,
                ):
                    raise HTTPException(409, "自定义 Gemini 地址不支持个人密钥。")
                version = uuid4().hex
                nonce = os.urandom(12)
                aad = f"{tenant}:{member}:{service}:{version}".encode()
                encrypted = nonce + cipher.encrypt(nonce, key.encode(), aad)
                keys[service] = {
                    "version": version,
                    "suffix": key[-4:],
                    "box": base64.b64encode(encrypted).decode(),
                }
            else:
                keys.pop(service, None)
            probe = {}
        conn.execute(
            text("""
            UPDATE sw.memberships SET web_history=CAST(:history AS jsonb),web_secrets=CAST(:keys AS jsonb), web_probe=CAST(:probe AS jsonb),
            web_revision=web_revision+:increment WHERE id=:member AND tenant_id=:tenant
        """),
            {
                **who,
                "history": json.dumps(
                    row["web_history"]
                    if change.action == "test"
                    else [
                        {
                            "revision": change.revision + 1,
                            "time": int(time.time()),
                            "service": service,
                            "action": change.action,
                        },
                        *row["web_history"][:29],
                    ]
                ),
                "keys": json.dumps(keys),
                "probe": json.dumps(probe),
                "increment": int(change.action != "test"),
            },
        )


def credential(
    keys: JSONDict, versions: JSONDict, tenant: str, member: str, service: str, fallback: str | None
) -> str | None:
    version = versions.get(service)
    if not version:
        return fallback
    item = keys.get(service)
    cipher = vault()
    if not item or item["version"] != version or not cipher:
        raise ValueError("Credential changed")
    if service == "gemini" and WebModelSettings.from_env().gemini_base_url not in (
        None,
        GEMINI_OPENAI_BASE_URL,
    ):
        raise ValueError("Unapproved endpoint")
    raw = base64.b64decode(item["box"], validate=True)
    try:
        return cipher.decrypt(
            raw[:12], raw[12:], f"{tenant}:{member}:{service}:{version}".encode()
        ).decode()
    except InvalidTag:
        raise ValueError("Credential unavailable") from None


def describe(
    engine: Engine,
    tenant: str,
    member: str,
    provider: str,
    enabled: frozenset[str],
    workspace: str | None = None,
) -> JSONDict:
    row = read(engine, tenant, member)
    defaults = stored(row["web_preferences"])
    overrides = project_fields(row["web_projects"].get(workspace, {})) if workspace else {}
    row = scoped_row(row, workspace)
    personal = row["web_secrets"]
    prefs = stored(row["web_preferences"])
    models, default = catalog_payload(provider, available_providers=enabled | set(personal))
    shared = set(enabled)
    if WebDeploymentSettings.from_env().tavily_enabled:
        shared.add("tavily")
    with db.scoped(engine, tenant) as conn:
        latest = (
            conn.execute(
                text("""
            SELECT r.mode,e.event->'payload' AS actual,
              (SELECT event->'payload'->'details'->'direct_lsp' FROM sw.events
               WHERE run_id=r.id AND event->>'type'='run.receipt' ORDER BY seq DESC LIMIT 1) AS direct_lsp
            FROM sw.runs r JOIN LATERAL (
              SELECT event FROM sw.events WHERE tenant_id=r.tenant_id AND run_id=r.id
                AND event->>'type'='run.settings' AND event->'payload'->>'purpose'='agent'
              ORDER BY seq LIMIT 1
            ) e ON true WHERE r.tenant_id=:tenant AND r.member_id=:member AND (CAST(:ws AS text) IS NULL OR EXISTS (SELECT 1 FROM sw.sessions s WHERE s.id=r.session_id AND s.workspace_id::text=:ws))
            ORDER BY r.created_at DESC LIMIT 1
        """),
                dict(tenant=tenant, member=member, ws=workspace),
            )
            .mappings()
            .first()
        )
    last = None
    if latest:
        actual = latest["actual"]
        fields = {
            **(actual.get("harness") or {}),
            **(actual.get("context") or {}),
            **(actual.get("retry") or {}),
        }
        caps = actual.get("capability_snapshot") or {}
        boundary = caps.get("execution_boundary") or {}
        last = {
            "tools": caps.get("model_visible_tools", []),
            "executor": boundary.get("backend"),
            "network": boundary.get("network"),
            "mode": latest["mode"],
            "direct_lsp": latest["direct_lsp"],
            "revision": actual.get("preferences", {}).get("revision"),
            "harness": {k: fields[k] for k in WebHarnessSettings.model_fields if k in fields},
        }
    return {
        "revision": row["web_revision"],
        "preferences": prefs.model_dump(),
        "requirement_gate": resolve_requirement_gate(row["web_preferences"]),
        "invalid_models": invalid_models(prefs),
        "personal_defaults": defaults.model_dump(),
        "project_fields": sorted(overrides),
        "history": [
            restore_options(entry, defaults, workspace)
            for entry in row.get("web_history", [])
            if entry.get("workspace") == workspace
        ],
        "overridden": bool(row.get("workspace")),
        "deployment": WebHarnessSettings.from_env().model_dump(),
        "builtin": WebHarnessSettings().model_dump(),
        "effective": effective(prefs).model_dump(),
        "profiles": profiles(),
        "bounds": BOUNDS,
        "models": models,
        "default_model": default,
        "last": last,
        "vault": vault() is not None and provider != "fake",
        "online": provider != "fake",
        "keys": {
            k: {
                "shared": k in shared,
                "personal": k in personal,
                "suffix": personal.get(k, {}).get("suffix"),
            }
            for k in SERVICES
        },
        "probe": {
            k: v
            for k, v in (row["web_probe"] or {}).items()
            if k in ("requested", "service", "status")
        },
    }


def probe_status(service: str, key: str | None) -> str:
    if not key:
        return "missing"
    urls = {
        "deepseek": "https://api.deepseek.com/models",
        "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
        "tavily": "https://api.tavily.com/usage",
    }
    headers = {"x-goog-api-key": key} if service == "gemini" else {"Authorization": f"Bearer {key}"}
    try:
        with httpx.stream(
            "GET", urls[service], headers=headers, timeout=6, follow_redirects=False
        ) as resp:
            if resp.status_code == 200:
                return "ok"
            return {401: "auth", 403: "auth", 429: "rate"}.get(resp.status_code, "error")
    except httpx.HTTPError:
        return "network"


def process_probes(engine: Engine, tenants: tuple[str, ...], key_map: Mapping[str, str]) -> None:
    for tenant in tenants:
        with db.scoped(engine, tenant) as conn:
            row = (
                conn.execute(
                    text("""
                SELECT id,web_secrets,web_probe FROM sw.memberships
                WHERE tenant_id=:tenant AND web_probe->>'status'='pending'
                ORDER BY web_probe->>'requested' LIMIT 1
            """),
                    dict(tenant=tenant),
                )
                .mappings()
                .first()
            )
        if not row:
            continue
        item = row["web_probe"]
        service = item["service"]
        keys = row["web_secrets"]
        status = "expired"
        if time.time() - item["requested"] < 60 and service in SERVICES:
            try:
                raw = configured_tavily_api_key() if service == "tavily" else key_map.get(service)
                key = credential(
                    keys,
                    {k: v["version"] for k, v in keys.items()},
                    tenant,
                    str(row["id"]),
                    service,
                    raw,
                )
                status = probe_status(service, key)
            except ValueError:
                status = "invalid"
        with db.scoped(engine, tenant) as conn:
            conn.execute(
                text("""
                UPDATE sw.memberships SET web_probe=CAST(:result AS jsonb)
                WHERE tenant_id=:tenant AND id=:member AND web_probe->>'id'=:probe
            """),
                dict(
                    tenant=tenant,
                    member=row["id"],
                    probe=item["id"],
                    result=json.dumps({**item, "status": status}),
                ),
            )
