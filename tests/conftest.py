"""Select a temporary catalog before any test imports Keepstack."""
import os
import tempfile

os.environ["KEEPSTACK_DATA_DIR"] = tempfile.mkdtemp(prefix="keepstack-test-")
os.environ["KEEPSTACK_AI_ENABLED"] = "false"
