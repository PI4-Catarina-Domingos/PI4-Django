"""Validate staging startup with synthetic values and no network."""
import os
import re
import runpy
import sys
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
os.environ["PI4_DB_TARGET"] = "test"
os.environ["PI4_STORAGE"] = "local"
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

from apps.core.test_release import RenderDeploymentTests

fixture = RenderDeploymentTests()
fixture.setUp()
blueprint = (root / "render.yaml").read_text(encoding="utf-8")
variables = re.findall(r"^      - key: (\w+)$", blueprint, re.M)
expected = fixture.env.keys() - {"RENDER"}
if set(variables) != expected or len(variables) != len(expected):
    raise SystemExit("Blueprint and staging.env.example have different keys.")
for key, value in re.findall(r'^      - key: (\w+)\n        value: "?([^"\n]+)"?$', blueprint, re.M):
    if fixture.env[key] != value:
        raise SystemExit(f"Unexpected value for {key}")
for line in (root / "requirements.txt").read_text().splitlines():
    package, pin = line.split("==")
    if version(package) != pin:
        raise SystemExit(f"Dependency mismatch for {package}")
print(f"Verified {len(variables)} staging keys and installed dependencies on Python {sys.version.split()[0]}")
with patch.dict(os.environ, fixture.env, clear=True), patch(
    "socket.socket.connect", side_effect=AssertionError("Network disabled")
):
    sys.argv = ["manage.py", "check", "--deploy", "--fail-level", "WARNING"]
    runpy.run_path(str(root / "manage.py"), run_name="__main__")
