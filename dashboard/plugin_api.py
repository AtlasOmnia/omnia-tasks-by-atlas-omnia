"""Omnia Tasks backend entry point for Hermes dashboard mounting."""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

# After an update Hermes reloads this file, and with it every module that carries this name prefix and lives
# in this folder. That is why the backend sits in dashboard/ and is loaded under this name: an update then
# takes effect without restarting Hermes.
_PACKAGE = "hermes_dashboard_plugin_omnia-tasks_backend"


def _load_api():
    folder = Path(__file__).resolve().parent / "omnia_tasks"
    for name in [n for n in sys.modules if n == _PACKAGE or n.startswith(_PACKAGE + ".")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location(_PACKAGE, folder / "__init__.py",
                                                  submodule_search_locations=[str(folder)])
    package = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = package
    spec.loader.exec_module(package)
    return importlib.import_module(_PACKAGE + ".api")


router = _load_api().router

__all__ = ["router"]
