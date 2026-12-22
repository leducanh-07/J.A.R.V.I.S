from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class AutonomousWorkflowSchema(BaseModel):
    """Schema for executing complex multi-step file-to-browser or cross-app workflows dynamically."""
    goal: str = Field(
        ...,
        description="High-level objective (e.g. 'Draw mindmap from file onto LMS tab', 'Fill form rows from spreadsheet')."
    )
    source_file: Optional[str] = Field(
        default="",
        description="Optional path to a structured input file (.xmind, .docx, .xlsx, .csv, .pdf, .json)."
    )
    url_hint: Optional[str] = Field(
        default="",
        description="Optional URL or title substring identifying the target Chrome tab."
    )
    workflow_mode: Literal["auto", "tree_diagram", "form_fill", "dom_plan"] = Field(
        default="auto",
        description="Execution pattern: 'auto' detects automatically from file & live UI framework."
    )
    allow_submit: bool = Field(
        default=False,
        description="Set True ONLY if Sir explicitly authorized final Tier-2 submission/commit (otherwise stops at Save Draft)."
    )


class DAGStepSpec(BaseModel):
    """Single node in a cross-app Goal-DAG execution plan."""
    step_id: str = Field(..., description="Unique step identifier (e.g. 'read_doc', 'solve_code', 'web_upload').")
    worker_type: Literal["browser", "os_file", "code_sandbox", "research"] = Field(
        ...,
        description="Specialized worker domain handling this step."
    )
    instruction: str = Field(..., description="Action or query, optionally referencing '{{prev_id.result}}'.")
    params: Dict[str, Any] = Field(default_factory=dict, description="Structured worker arguments.")
    depends_on: List[str] = Field(default_factory=list, description="Prerequisite step_ids that must finish first.")


class GoalDAGSchema(BaseModel):
    """Schema for running a parallel cross-app Goal-DAG workflow across Browser, OS/Files, Sandbox, and Search."""
    goal: str = Field(..., description="Overall cross-app goal description.")
    steps: List[DAGStepSpec] = Field(..., description="DAG nodes with dependency edges and data piping.")
