from dataclasses import asdict, dataclass, field
from enum import Enum


class Status(str, Enum):
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    TIMEOUT = "timeout"


@dataclass
class TimelineEvent:
    name: str
    started: float
    ended: float | None = None
    status: str = "running"
    detail: str = ""


@dataclass
class TaskResult:
    game: str
    status: Status = Status.RUNNING
    account: str = ""
    round: int = 1
    attempt: int = 1
    progress: int = 0
    total: int = 1
    duration: float = 0
    error: str = ""
    warnings: list[str] = field(default_factory=list)
    subtask_failures: dict[str, str] = field(default_factory=dict)
    timeline: list[TimelineEvent] = field(default_factory=list)
    phase: str = ""
    subtask_status: dict[str, str] = field(default_factory=dict)
    subtask_attempts: dict[str, int] = field(default_factory=dict)
    subtask_plan_confirmed: bool = False
    task_plan: list[str] = field(default_factory=list)
    attempt_results: list[dict] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


@dataclass
class RunResult:
    status: Status = Status.RUNNING
    started: str = ""
    duration: float = 0
    tasks: list[TaskResult] = field(default_factory=list)
    error: str = ""
    expected_accounts: list[str] = field(default_factory=list)
    ai_usage: dict[str, object] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)
