#!/usr/bin/env python3
"""The QML process wrappers in a real Quickshell engine, against stub helpers.

ApiBridge and AuthBridge find their helper next to themselves (bin/...), so a
copy in a scratch directory can be given one that hangs. CredentialManager
gets a stub secret-tool on its PATH, so the real keyring is never touched.
Skipped without quickshell.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Ignores SIGTERM, so only a real kill ends it.
HANGING_HELPER = """
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(60)
"""

API_HARNESS = """
import QtQuick
import Quickshell
Item {
  ApiBridge { id: bridge; watchdogInterval: 1500 }
  Component.onCompleted: bridge.request("GET", "/x", "tok", null, function(result, message) {
    console.log("RESULT " + JSON.stringify([result, message]));
    Qt.exit(0);
  })
}
"""

AUTH_HARNESS = """
import QtQuick
import Quickshell
Item {
  AuthBridge {
    id: bridge
    watchdogInterval: 1500
    onSuccess: function(token) { console.log("RESULT success " + token); Qt.exit(0); }
    onFailed: function(message) { console.log("RESULT failed " + message + " running=" + bridge.running); Qt.exit(0); }
  }
  Component.onCompleted: bridge.start()
}
"""

# Signs out once the token is loaded, like a user would.
CREDENTIAL_HARNESS = """
import QtQuick
import Quickshell
Item {
  CredentialManager {
    id: manager
    onTokenLoaded: function(token) { manager.clear(); }
    onTokenCleared: { console.log("RESULT cleared token=[" + manager.token + "]"); Qt.exit(0); }
    onClearFailed: function(message) { console.log("RESULT failed token=[" + manager.token + "]"); Qt.exit(0); }
  }
}
"""

# A credential in a file. CLEAR says what `clear` does with it.
SECRET_TOOL = """#!/bin/sh
store="$(dirname "$0")/credential"
case "$1" in
  lookup)
    [ -e "$store.broken" ] && { echo "secret-tool: Could not connect" >&2; exit 1; }
    [ -e "$store" ] || exit 1
    cat "$store" ;;
  clear)
    %s ;;
esac
"""


@unittest.skipUnless(shutil.which("quickshell"), "quickshell is not installed")
class QmlBridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scratch = Path(tmp.name)
        (self.scratch / "bin").mkdir()

    def run_qml(self, component, harness):
        shutil.copy(REPO_ROOT / component, self.scratch)
        (self.scratch / "shell.qml").write_text(harness)
        env = dict(os.environ, PATH=f"{self.scratch / 'bin'}:{os.environ['PATH']}")
        result = subprocess.run(
            ["quickshell", "-p", str(self.scratch / "shell.qml")],
            capture_output=True, text=True, timeout=15, env=env,
        )
        return result.stdout + result.stderr

    def run_api(self, helper):
        (self.scratch / "bin" / "keeply-api").write_text(helper)
        return self.run_qml("ApiBridge.qml", API_HARNESS)

    def run_auth(self, helper):
        (self.scratch / "bin" / "keeply-auth").write_text(helper)
        return self.run_qml("AuthBridge.qml", AUTH_HARNESS)

    def run_sign_out(self, clear):
        (self.scratch / "bin" / "credential").write_text("tok")
        tool = self.scratch / "bin" / "secret-tool"
        tool.write_text(SECRET_TOOL % clear)
        tool.chmod(0o755)
        return self.run_qml("CredentialManager.qml", CREDENTIAL_HARNESS)

    def test_api_hanging_helper_is_killed_and_reported(self):
        self.assertIn('RESULT [null,"Keeply did not answer in time"]', self.run_api(HANGING_HELPER))

    def test_api_normal_answer_is_untouched(self):
        self.assertIn('RESULT [{"ok":true},null]', self.run_api("print('{\"ok\": true}')"))

    def test_auth_hanging_helper_is_killed_and_reported(self):
        self.assertIn("RESULT failed Signing in took too long running=false", self.run_auth(HANGING_HELPER))

    def test_auth_normal_answer_is_untouched(self):
        self.assertIn("RESULT success abc", self.run_auth("print('{\"accessToken\": \"abc\"}')"))

    def test_sign_out_when_the_credential_is_removed(self):
        self.assertIn("RESULT cleared token=[]", self.run_sign_out('rm "$store"'))

    def test_sign_out_fails_when_the_credential_is_kept(self):
        self.assertIn("RESULT failed token=[tok]", self.run_sign_out("exit 1"))

    def test_sign_out_fails_when_clear_claims_success_but_keeps_it(self):
        self.assertIn("RESULT failed token=[tok]", self.run_sign_out("exit 0"))

    def test_sign_out_fails_when_the_keyring_cannot_be_read(self):
        self.assertIn("RESULT failed token=[tok]", self.run_sign_out('touch "$store.broken"; exit 1'))


if __name__ == "__main__":
    unittest.main()
