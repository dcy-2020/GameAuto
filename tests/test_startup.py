"""Source launch checks without running tasks or requesting administrator access."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main as startup


@unittest.skipUnless(os.name == 'nt', 'Windows file association handoff')
class ProjectRuntimeTests(unittest.TestCase):
    def environment(self, directory):
        root = Path(directory)
        scripts = root / '.venv/Scripts'
        scripts.mkdir(parents=True)
        for name in ('python.exe', 'pythonw.exe'):
            (scripts / name).touch()
        return root

    def test_system_python_hands_off_arguments_and_return_code_to_project_runtime(self):
        with tempfile.TemporaryDirectory(prefix='GameAuto startup ') as directory:
            root = self.environment(directory)
            args = ['--validate', '--config', str(root / 'config with spaces.json')]
            with patch.object(startup, '__file__', str(root / 'main.py')), \
                 patch.object(sys, 'prefix', str(root / 'system')), \
                 patch.object(sys, 'executable', str(root / 'system/python.exe')), \
                 patch.object(startup.subprocess, 'call', return_value=7) as child:
                self.assertEqual(startup.project_runtime(args), 7)
            child.assert_called_once_with([str(root / '.venv/Scripts/python.exe'), str(root / 'main.py'), *args], shell=False)

    def test_windowed_file_association_keeps_the_windowed_interpreter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.environment(directory)
            with patch.object(startup, '__file__', str(root / 'main.py')), \
                 patch.object(sys, 'prefix', str(root / 'system')), \
                 patch.object(sys, 'executable', str(root / 'system/pythonw.exe')), \
                 patch.object(startup.subprocess, 'call', return_value=0) as child:
                self.assertEqual(startup.project_runtime([]), 0)
            self.assertEqual(child.call_args.args[0][0], str(root / '.venv/Scripts/pythonw.exe'))

    def test_project_interpreter_does_not_relaunch_itself(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.environment(directory)
            with patch.object(startup, '__file__', str(root / 'main.py')), \
                 patch.object(sys, 'prefix', str(root / '.venv')), \
                 patch.object(startup.subprocess, 'call') as child:
                self.assertIsNone(startup.project_runtime([]))
            child.assert_not_called()

    def test_missing_project_interpreter_and_frozen_app_do_not_relaunch(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(startup, '__file__', str(Path(directory) / 'main.py')), \
                 patch.object(startup.subprocess, 'call') as child:
                self.assertIsNone(startup.project_runtime([]))
                with patch.object(sys, 'frozen', True, create=True):
                    self.assertIsNone(startup.project_runtime([]))
            child.assert_not_called()


class StartupTests(unittest.TestCase):
    def test_local_launchers_use_source_even_if_dist_exists(self):
        for name in ('launch-local.bat', 'launch-v3.bat'):
            script = (Path(startup.__file__).parent / name).read_text(encoding='utf8')
            self.assertNotIn('GameAutoDaily.exe', script)
            self.assertIn(r'".venv\Scripts\pythonw.exe" main.py --config "%~dp0config.json"', script)

    def test_successful_handoff_does_not_run_main_again(self):
        with patch.object(startup, 'project_runtime', return_value=0) as runtime, \
             patch.object(startup, 'main') as main:
            self.assertEqual(startup.entrypoint(['--validate']), 0)
        runtime.assert_called_once_with(['--validate'])
        main.assert_not_called()

    def test_local_entrypoint_forwards_arguments_to_main(self):
        with patch.object(startup, 'project_runtime', return_value=None), \
             patch.object(startup, 'main', return_value=2) as main:
            self.assertEqual(startup.entrypoint(['--config', 'profile.json']), 2)
        main.assert_called_once_with(['--config', 'profile.json'])

    def test_tk_uses_local_scripts_instead_of_inherited_foreign_libraries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ('tcl/tcl8.6/init.tcl', 'tcl/tk8.6/tk.tcl'):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with patch.object(sys, 'prefix', str(root)), \
                 patch.dict(os.environ, {'TCL_LIBRARY': 'foreign-tcl', 'TK_LIBRARY': 'foreign-tk'}):
                startup.setup_tk()
                self.assertEqual(os.environ['TCL_LIBRARY'], str(root / 'tcl/tcl8.6'))
                self.assertEqual(os.environ['TK_LIBRARY'], str(root / 'tcl/tk8.6'))

    def test_missing_tk_scripts_do_not_replace_existing_library_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(sys, 'prefix', directory), \
                 patch.dict(os.environ, {'TCL_LIBRARY': 'existing-tcl', 'TK_LIBRARY': 'existing-tk'}):
                startup.setup_tk()
                self.assertEqual(os.environ['TCL_LIBRARY'], 'existing-tcl')
                self.assertEqual(os.environ['TK_LIBRARY'], 'existing-tk')

    def test_frozen_app_keeps_its_bundled_tk_settings(self):
        with patch.object(sys, 'frozen', True, create=True), \
             patch.dict(os.environ, {'TCL_LIBRARY': 'bundled-tcl', 'TK_LIBRARY': 'bundled-tk'}):
            startup.setup_tk()
            self.assertEqual(os.environ['TCL_LIBRARY'], 'bundled-tcl')
            self.assertEqual(os.environ['TK_LIBRARY'], 'bundled-tk')


@unittest.skipUnless(os.name == 'nt', 'Requires a Windows desktop')
class GUIStartupTests(unittest.TestCase):
    def test_project_gui_builds_with_no_inherited_tk_library_variables(self):
        from gameauto.config import normalize_config
        from gui import GameAutoGUI
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ), \
             patch.object(GameAutoGUI, '_refresh_schedule_status'):
            os.environ.pop('TCL_LIBRARY', None)
            os.environ.pop('TK_LIBRARY', None)
            startup.setup_tk()
            app = GameAutoGUI(normalize_config({}, directory))
            try:
                app.withdraw()
                app.update_idletasks()
                self.assertTrue(app.winfo_exists())
                self.assertIn('GameAuto', app.title())
                self.assertIsNone(app._runner)
            finally:
                app.destroy()
