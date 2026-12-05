"""UI and subprocess regressions without changing the host network or Student."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt5.QtCore import QEventLoop, QProcess, QTimer
from PyQt5.QtWidgets import QApplication, QMessageBox

import jiyu_toolbox as toolbox


def sample_status(module_loaded=False):
    return {
        "module_loaded": module_loaded,
        "guard_pids": [],
        "student": [],
        "halfscreen_issues": [],
        "os_name": "Test Linux",
        "arch": "aarch64",
        "user": "test-user",
    }


class ToolboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(toolbox, "write_file_log"))
        self.stack.enter_context(patch.object(toolbox.StatusMonitor, "start"))
        self.collect = self.stack.enter_context(
            patch.object(toolbox, "collect_status", return_value=sample_status())
        )
        self.window = toolbox.MainWindow()
        self.addCleanup(self.window.close)
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.object(toolbox, "RUNTIME_DIR", Path(self.temp)))

    def wait_until(self, predicate):
        loop = QEventLoop()
        ticker = QTimer()
        ticker.setInterval(10)
        ticker.timeout.connect(lambda: loop.quit() if predicate() else None)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        ticker.start()
        timeout.start(5000)
        if not predicate():
            loop.exec_()
        ticker.stop()
        timeout.stop()
        self.assertTrue(predicate(), "Timed out waiting for Qt subprocess completion")

    @staticmethod
    def accept_dialog(box):
        for button in box.buttons():
            if box.buttonRole(button) == QMessageBox.YesRole:
                button.click()
                return
        raise AssertionError("Expected a confirmation button")

    def test_action_script_preserves_success_and_failure_exit_codes(self):
        # Original code raises TypeError here before a terminal can be opened.
        for code in (0, 7):
            with self.subTest(code=code):
                script = self.window._new_action_script(
                    "解除断网限制", "bash -c 'exit %d'" % code
                )
                self.assertEqual(script.stat().st_mode & 0o777, 0o700)
                result = subprocess.run(
                    ["bash", str(script)], input="\n", stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, universal_newlines=True,
                    env=dict(os.environ, TERM="xterm"), timeout=5,
                )
                self.assertEqual(result.returncode, code)
                self.assertIn("操作完成" if code == 0 else "命令返回 7", result.stdout)

    def test_network_confirmation_generates_script_and_launches_terminal(self):
        self.collect.return_value = sample_status(module_loaded=True)
        with patch.object(QMessageBox, "exec_", self.accept_dialog), \
                patch.object(toolbox.shutil, "which", return_value="/fake/deepin-terminal"), \
                patch.object(toolbox.subprocess, "Popen") as popen:
            self.window.action_network()
        argv = popen.call_args[0][0]
        self.assertEqual(argv[0], "/fake/deepin-terminal")
        self.assertIn("-e", argv)
        script = next(Path(self.temp).glob("action-*.sh"))
        self.assertEqual(subprocess.run(["bash", "-n", str(script)]).returncode, 0)
        content = script.read_text(encoding="utf-8")
        self.assertIn("cms_nf", content)
        self.assertIn("sudo ", content)
        self.assertIn('命令返回 %s', content)
        self.assertIn("已打开终端：解除断网限制", self.window.log_view.toPlainText())

    def test_network_cancel_does_not_launch(self):
        self.collect.return_value = sample_status(module_loaded=True)
        with patch.object(QMessageBox, "exec_"), \
                patch.object(self.window, "_launch_terminal") as launch:
            self.window.action_network()
        launch.assert_not_called()

    def test_unloaded_module_does_not_launch(self):
        with patch.object(QMessageBox, "information") as info, \
                patch.object(self.window, "_launch_terminal") as launch:
            self.window.action_network()
        info.assert_called_once()
        launch.assert_not_called()

    def test_terminal_script_write_failure_is_reported(self):
        with patch.object(toolbox.shutil, "which", return_value="/fake/xterm"), \
                patch.object(self.window, "_new_action_script", side_effect=PermissionError("read-only")), \
                patch.object(QMessageBox, "critical") as critical, \
                patch.object(toolbox.subprocess, "Popen") as popen:
            self.assertFalse(self.window._launch_terminal("解除断网限制", "true"))
        critical.assert_called_once()
        popen.assert_not_called()

    def test_missing_terminal_is_reported(self):
        with patch.object(toolbox.shutil, "which", return_value=None), \
                patch.object(QMessageBox, "critical") as critical, \
                patch.object(self.window, "_new_action_script") as script:
            self.assertFalse(self.window._launch_terminal("解除断网限制", "true"))
        critical.assert_called_once()
        script.assert_not_called()

    def test_terminal_spawn_failure_is_reported(self):
        with patch.object(toolbox.shutil, "which", return_value="/fake/terminal"), \
                patch.object(toolbox.subprocess, "Popen", side_effect=OSError("cannot start")), \
                patch.object(QMessageBox, "critical") as critical:
            self.assertFalse(self.window._launch_terminal("解除断网限制", "true"))
        critical.assert_called_once()

    def test_halfscreen_help_includes_commands_and_dependency_issues(self):
        with patch.object(toolbox, "halfscreen_environment_issues", return_value=["missing xdotool"]), \
                patch.object(QMessageBox, "information") as info:
            self.window.card_halfscreen.secondary_button.click()
        text = info.call_args[0][2]
        for term in ("50%", "--watch", "--fullscreen", "--size", "missing xdotool"):
            self.assertIn(term, text)

    def test_halfscreen_preflight_does_not_spawn_when_unavailable(self):
        with patch.object(toolbox, "halfscreen_environment_issues", return_value=["missing DISPLAY"]), \
                patch.object(QMessageBox, "warning") as warning, \
                patch.object(self.window, "_run_capture") as run:
            self.window.action_halfscreen()
        run.assert_not_called()
        warning.assert_called_once()
        self.assertTrue(self.window.card_halfscreen.button.isEnabled())

    def test_halfscreen_calls_bundled_script_and_blocks_duplicate_click(self):
        with patch.object(toolbox, "halfscreen_environment_issues", return_value=[]), \
                patch.object(self.window, "_run_capture") as run:
            self.window.card_halfscreen.button.click()
            self.window.action_halfscreen()
            self.window._on_status(sample_status())
        run.assert_called_once()
        self.assertEqual(run.call_args[0][0], [sys.executable, "-u", str(toolbox.HALFSCREEN_SCRIPT)])
        self.assertFalse(self.window.card_halfscreen.button.isEnabled())
        self.assertEqual(self.window.card_halfscreen.button.text(), "调整中…")
        self.assertEqual(self.window.card_halfscreen.status_label.text(), "正在调整…")

    def run_halfscreen_stub(self, code, text):
        # A real QProcess runs this harmless script; no X11 or network action occurs.
        stub = Path(self.temp) / "half screen.py"
        stub.write_text("print(%r)\nraise SystemExit(%d)\n" % (text, code), encoding="utf-8")
        with patch.object(toolbox, "HALFSCREEN_SCRIPT", stub), \
                patch.object(toolbox, "halfscreen_environment_issues", return_value=[]), \
                patch.object(QMessageBox, "warning") as warning:
            self.window.action_halfscreen()
            self.wait_until(lambda: not self.window._halfscreen_busy)
        self.assertTrue(self.window.card_halfscreen.button.isEnabled())
        self.assertEqual(self.window.card_halfscreen.button.text(), "运行半屏")
        self.assertFalse(self.window._procs)
        self.assertIn(text, self.window.log_view.toPlainText())
        return warning

    def test_halfscreen_success_captures_output_and_restores_button(self):
        warning = self.run_halfscreen_stub(0, "屏幕广播已窗口化：960x540")
        warning.assert_not_called()

    def test_halfscreen_failure_explains_no_broadcast_and_restores_button(self):
        warning = self.run_halfscreen_stub(1, "没有找到屏幕广播窗口")
        warning.assert_called_once()
        self.assertIn("没有找到屏幕广播窗口", warning.call_args[0][2])

    def test_process_failed_to_start_completes_callback_and_cleans_up(self):
        results = []
        self.window._run_capture(
            [str(Path(self.temp) / "missing-executable")],
            lambda code, process: results.append((code, process.state())),
        )
        self.wait_until(lambda: bool(results))
        self.app.processEvents()
        self.assertEqual(results, [(-1, QProcess.NotRunning)])
        self.assertFalse(self.window._procs)

    def test_environment_checks_script_commands_and_display(self):
        with patch.object(toolbox, "HALFSCREEN_SCRIPT", Path(self.temp) / "missing.py"), \
                patch.object(toolbox.shutil, "which", return_value=None), \
                patch.dict(os.environ, {"DISPLAY": ""}):
            issues = toolbox.halfscreen_environment_issues()
        self.assertEqual(len(issues), 4)
        self.assertTrue(any("xdotool" in item for item in issues))
        self.assertTrue(any("xprop" in item for item in issues))
        self.assertTrue(any("DISPLAY" in item for item in issues))


if __name__ == "__main__":
    unittest.main()
