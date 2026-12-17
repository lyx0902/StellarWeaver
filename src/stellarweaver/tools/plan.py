"""Read-only L0 task plan tool for real-time progress reporting in Web and CLI."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from stellarweaver.domain import JSONDict

if TYPE_CHECKING:
    from stellarweaver.tools.registry import PreparedTool, ToolContext, ToolRegistry

PlanStepStatus = Literal["pending", "in_progress", "completed"]


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    step: str = Field(min_length=1, max_length=160)
    status: PlanStepStatus

    @field_validator("step")
    @classmethod
    def non_empty_step(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Plan step must not be blank")
        return cleaned


class UpdatePlanArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    steps: list[PlanStep] = Field(min_length=1, max_length=12)
    explanation: str | None = Field(default=None, max_length=300)

    @field_validator("explanation")
    @classmethod
    def clean_explanation(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None

    @model_validator(mode="after")
    def at_most_one_in_progress(self) -> UpdatePlanArgs:
        active = sum(1 for item in self.steps if item.status == "in_progress")
        if active > 1:
            raise ValueError("At most one plan step may be in_progress at a time")
        return self


def register_plan_tool(registry: ToolRegistry) -> None:
    """Register the L0 read-only update_plan tool on a registry (idempotent)."""
    from stellarweaver.tools.registry import PreparedTool

    if any(schema.get("function", {}).get("name") == "update_plan" for schema in registry.schemas()):
        return

    revision_counter = [0]

    async def prepare(args: UpdatePlanArgs, ctx: ToolContext) -> PreparedTool:
        del ctx
        steps = [{"step": item.step, "status": item.status} for item in args.steps]
        completed = sum(1 for item in args.steps if item.status == "completed")
        in_progress = sum(1 for item in args.steps if item.status == "in_progress")
        total = len(steps)

        async def execute() -> JSONDict:
            revision_counter[0] += 1
            revision = revision_counter[0]
            return {
                "content": f"Plan updated (rev {revision}: {completed}/{total} completed).",
                "data": {
                    "revision": revision,
                    "explanation": args.explanation,
                    "steps": steps,
                    "completed": completed,
                    "in_progress": in_progress,
                    "total": total,
                },
            }

        return PreparedTool(
            {
                "steps": total,
                "completed": completed,
                "in_progress": in_progress,
            },
            execute,
        )

    registry.register(
        "update_plan",
        "Record or update a concise step-by-step plan (1-12 steps, at most one in_progress) so the user can track real-time progress and adjust direction.",
        UpdatePlanArgs,
        prepare,
        read_only=True,
    )
