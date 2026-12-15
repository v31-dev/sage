"""The log files' migrations (`migrator.migrate`): each kind's baseline and steps."""
from .application_baseline import APPLICATION_BASELINE
from .requests_baseline import REQUESTS_BASELINE
from .tasks_baseline import TASKS_BASELINE
from .tasks_from_schema_0 import tasks_from_schema_0

__all__ = ["APPLICATION_BASELINE", "APPLICATION_STEPS", "REQUESTS_BASELINE", "REQUESTS_STEPS", "TASKS_BASELINE", "TASKS_STEPS"]

APPLICATION_STEPS = []
REQUESTS_STEPS = []
TASKS_STEPS = [tasks_from_schema_0]
