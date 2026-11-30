"""Keep test runs out of the operator's real ~/.moses-governance."""
import os
import tempfile

os.environ["MOSES_GOVERNANCE_HOME"] = tempfile.mkdtemp(prefix="moses-gov-home-")
