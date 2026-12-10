"""What tells the Builds page."""
from services.updates import Updates, UpdateSource


def builds_changed():
  """Build rows were written, or what the page shows of an application: the Builds page is sent again."""
  Updates().changed(UpdateSource.BUILDS)
