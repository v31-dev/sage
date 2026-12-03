"""The log files' migrations (`migrator.migrate`): each kind's baseline and steps."""
from .application_baseline import APPLICATION_BASELINE
from .requests_baseline import REQUESTS_BASELINE
from .tasks_baseline import TASKS_BASELINE
from .tasks_from_schema_0 import tasks_from_schema_0

APPLICATION_STEPS = []
REQUESTS_STEPS = []
TASKS_STEPS = [tasks_from_schema_0]
