"""The metrics files' migrations (`migrator.migrate`): a host's file's baseline and steps."""
from .baseline import BASELINE
from .from_schema_0 import from_schema_0

__all__ = ["BASELINE", "STEPS"]

STEPS = [from_schema_0]
