"""`data.db`'s migrations (`migrator.migrate`): its baseline and its steps."""
from .baseline import BASELINE
from .from_schema_0 import from_schema_0
from .from_schema_1 import from_schema_1
from .from_schema_2 import from_schema_2
from .from_schema_3 import from_schema_3
from .from_schema_4 import from_schema_4
from .from_schema_5 import from_schema_5
from .from_schema_6 import from_schema_6
from .from_schema_7 import from_schema_7
from .from_schema_8 import from_schema_8
from .from_schema_9 import from_schema_9
from .from_schema_10 import from_schema_10
from .from_schema_11 import from_schema_11
from .from_schema_12 import from_schema_12

__all__ = ["BASELINE", "STEPS"]

STEPS = [from_schema_0, from_schema_1, from_schema_2, from_schema_3, from_schema_4, from_schema_5, from_schema_6,
         from_schema_7, from_schema_8, from_schema_9, from_schema_10, from_schema_11, from_schema_12]
