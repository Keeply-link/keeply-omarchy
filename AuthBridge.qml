import QtQuick
import Quickshell.Io

QtObject {
  id: root

  property bool running: false
  property string error: ""
  property string token: ""
  property string stdoutBuffer: ""
  property string stderrBuffer: ""
  property bool outputOverflowed: false
  property bool timedOut: false

  // bin/keeply-auth gives up by itself after 300 seconds of waiting for the
  // browser plus 30 for the token exchange. This is the backstop for a helper
  // that doesn't, so signing in can never leave the UI waiting.
  property int watchdogInterval: 345000

  // A token-exchange result or error message is at most a few hundred
  // bytes; this bounds what the shared shell process will hold onto
  // regardless of what the helper script actually does.
  readonly property int maxBufferBytes: 65536

  signal success(string token)
  signal failed(string message)

  function start() {
    if (running) return;
    running = true;
    error = "";
    token = "";
    stdoutBuffer = "";
    stderrBuffer = "";
    outputOverflowed = false;
    timedOut = false;

    try {
      var scriptPath = String(Qt.resolvedUrl("bin/keeply-auth"));
      if (scriptPath.startsWith("file://")) {
        scriptPath = scriptPath.substring(7);
      }

      authProcess.command = ["python3", scriptPath];
      authProcess.running = true;
    } catch (e) {
      running = false;
      error = "Could not start auth helper: " + e;
      failed(error);
    }
  }

  // Bounds what a runaway or hostile helper process can make this
  // long-lived shell process hold in memory, independent of whatever the
  // script itself does. Terminates the process on overflow rather than
  // just discarding further output, so it can't keep running indefinitely.
  function appendStdout(value) {
    if (root.outputOverflowed) return;
    var next = root.stdoutBuffer + value;
    if (next.length > root.maxBufferBytes) {
      root.outputOverflowed = true;
      root.stdoutBuffer = next.substring(0, root.maxBufferBytes);
      if (authProcess.running) authProcess.signal(15); // SIGTERM
      return;
    }
    root.stdoutBuffer = next;
  }

  function appendStderr(value) {
    if (root.outputOverflowed) return;
    var next = root.stderrBuffer + value;
    if (next.length > root.maxBufferBytes) {
      root.outputOverflowed = true;
      root.stderrBuffer = next.substring(0, root.maxBufferBytes);
      if (authProcess.running) authProcess.signal(15); // SIGTERM
      return;
    }
    root.stderrBuffer = next;
  }

  property Timer watchdog: Timer {
    interval: root.watchdogInterval
    running: authProcess.running
    onTriggered: {
      root.timedOut = true;
      authProcess.signal(9); // SIGKILL: a stuck helper may not act on SIGTERM
    }
  }

  property Process authProcess: Process {
    id: authProcess
    stdout: SplitParser {
      // An empty splitMarker delivers whatever a single OS read returns,
      // instead of the default "\n" behavior of buffering an entire line
      // internally before onRead ever fires once. appendStdout already
      // accumulates and caps across multiple calls, so this only changes
      // how early each chunk is checked, catching a helper that emits one
      // huge unbroken line before the default delimiter search ever would.
      splitMarker: ""
      onRead: function(value) {
        root.appendStdout(value);
      }
    }
    stderr: SplitParser {
      splitMarker: ""
      onRead: function(value) {
        root.appendStderr(value);
      }
    }
    onRunningChanged: {
      if (!running) {
        root.running = false;

        if (root.timedOut) {
          root.error = "Signing in took too long";
          root.failed(root.error);
        } else if (root.outputOverflowed) {
          root.error = "Auth helper produced unexpectedly large output";
          root.failed(root.error);
        } else if (root.stdoutBuffer.trim().length > 0) {
          try {
            var result = JSON.parse(root.stdoutBuffer.trim());
            if (result.accessToken) {
              root.token = result.accessToken;
              root.success(root.token);
            } else {
              root.error = "Invalid response from auth helper";
              root.failed(root.error);
            }
          } catch (e) {
            root.error = "Invalid response from auth helper";
            root.failed(root.error);
          }
        } else if (root.stderrBuffer.trim().length > 0) {
          root.error = root.stderrBuffer.trim();
          root.failed(root.error);
        } else {
          root.error = "Auth helper exited unexpectedly";
          root.failed(root.error);
        }
      }
    }
  }
}
