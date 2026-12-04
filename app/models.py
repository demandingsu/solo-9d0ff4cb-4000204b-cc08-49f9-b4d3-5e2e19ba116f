"""API 请求模型。"""

from typing import Optional

from pydantic import BaseModel, Field


class StepIn(BaseModel):
    seq: int = Field(..., description="步骤序号（小的在前）")
    max_score: float = Field(..., ge=0, description="该步满分")


class ProblemCreate(BaseModel):
    name: str = Field(..., description="题目名称")
    steps: list[StepIn] = Field(..., description="各步满分")
    refs: dict[int, list[int]] = Field(
        default_factory=dict, description="默认引用关系：{步骤seq: [实际引用的前序步骤seq]}"
    )
    rules: dict[str, float] = Field(
        default_factory=dict, description="扣分规则：{错误码: 扣分值}"
    )


class TrialIn(BaseModel):
    entries: dict[int, list[str]] = Field(
        default_factory=dict, description="各步错误码：{步骤seq: [错误码]}"
    )
    refs_override: Optional[dict[int, list[int]]] = Field(
        default=None, description="可选：覆盖题目默认引用关系（学生实际引用）"
    )


class JudgmentCreate(BaseModel):
    problem_id: str
    examinee: str = Field(..., description="考生标识")
    entries: dict[int, list[str]] = Field(
        default_factory=dict, description="各步错误码：{步骤seq: [错误码]}"
    )
    refs_override: Optional[dict[int, list[int]]] = Field(
        default=None, description="可选：覆盖题目默认引用关系（学生实际引用）"
    )
    note: Optional[str] = None


class ReviseIn(BaseModel):
    entries: dict[int, list[str]] = Field(..., description="改判后的各步错误码（整份替换）")
    note: Optional[str] = None
