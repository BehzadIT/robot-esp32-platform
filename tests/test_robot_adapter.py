"""SDK selection tests use fixtures; they do not qualify installed tools."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('adapter', Path(__file__).resolve().parents[1] / 'tools/robot_adapter.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'tools').mkdir()
        (self.root / 'tools/idf.py').touch()
        (self.root / 'export.sh').touch()
        self.registry = self.root / 'registry.json'
        self.data = {'version': '3.0', 'idfSelectedId': 'chosen', 'idfInstalled': [
            {'id': 'chosen', 'name': 'v6.1.1', 'status': 'finished',
             'path': str(self.root), 'activationScript': str(self.root / 'export.sh')}]}

    def select(self):
        self.registry.write_text(json.dumps(self.data))
        return adapter.idf_selection({}, self.registry)

    def test_selected(self):
        self.assertEqual(self.select()[0], self.root)

    def test_override_precedence(self):
        self.assertEqual(adapter.idf_selection({'IDF_PATH': str(self.root)}, self.registry)[0], self.root)

    def test_invalid_override_never_falls_back(self):
        for value in ['', '/nonexistent/sdk']:
            with self.assertRaises(ValueError):
                adapter.idf_selection({'IDF_PATH': value}, self.registry)

    def test_bad_registry_states(self):
        for key, value in [('idfSelectedId', None), ('version', '2.0'), ('idfInstalled', [])]:
            original = self.data[key]
            self.data[key] = value
            with self.assertRaises(ValueError):
                self.select()
            self.data[key] = original
        for key, value in [('status', 'installing'), ('name', 'v5.5')]:
            original = self.data['idfInstalled'][0][key]
            self.data['idfInstalled'][0][key] = value
            with self.assertRaises(ValueError):
                self.select()
            self.data['idfInstalled'][0][key] = original

    def test_missing_malformed_registry(self):
        for text in [None, '{', 'null', '[]']:
            if text is not None:
                self.registry.write_text(text)
            with self.assertRaises(ValueError):
                adapter.idf_selection({}, self.registry)

    def test_exact_activated_version(self):
        import subprocess
        for version in ['5.5', '6.1.10', '6.1.1-dev', '6.2', '6.1.1']:
            result = subprocess.CompletedProcess([], 0, 'ESP-IDF v' + version + '\n', '')
            with patch.object(adapter, 'idf_selection', return_value=(self.root, self.root / 'export.sh')), patch.object(adapter.subprocess, 'run', return_value=result) as run:
                completed, _ = adapter.idf_run(['build'])
                self.assertEqual(completed.returncode == 0, version == '6.1.1')
                self.assertEqual(run.call_count, 2 if version == '6.1.1' else 1)

    def test_activation_failure_is_structured(self):
        import subprocess
        for error in [OSError('unavailable'), subprocess.TimeoutExpired(['bash'], 60)]:
            with patch.object(adapter, 'idf_selection', return_value=(self.root, self.root / 'export.sh')), patch.object(adapter.subprocess, 'run', side_effect=error):
                result, _ = adapter.idf_run(['build'])
                self.assertEqual(result.returncode, 127)
                self.assertIn('SDK activation failed', result.stderr)

    def test_doctor_reports_actual_wrong_version(self):
        import subprocess
        with patch.object(adapter, 'repo', return_value={}), patch.object(adapter, 'idf_root', return_value=self.root), patch.object(adapter, 'idf_run', return_value=(subprocess.CompletedProcess([], 127, 'ESP-IDF v6.2', 'Require 6.1.1'), 0)):
            result = adapter.doctor()
            self.assertEqual(result['outcome'], 'blocked')
            self.assertEqual(result['environment']['software_tools'][0]['version'], '6.2')
