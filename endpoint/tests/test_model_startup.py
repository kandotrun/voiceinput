import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


class ModelStartupTests(unittest.TestCase):
    def test_missing_torch_is_reported_by_health_without_blocking_import(self):
        base = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("endpoint_startup", base / "app.py")
        endpoint = importlib.util.module_from_spec(spec)
        with (
            patch.object(sys, "path", [str(base), *sys.path]),
            patch.dict(sys.modules, {"torch": None}),
            patch("threading.Thread.start"),
        ):
            spec.loader.exec_module(endpoint)
            endpoint._load_model()

        health = endpoint.health()
        self.assertFalse(health["model_loaded"])
        self.assertIn("torch", health["load_error"])
