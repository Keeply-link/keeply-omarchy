import QtQuick
import Quickshell.Io

QtObject {
  id: root

  property string token: ""

  readonly property string schema: "io.github.rolfkoenders.keeply"

  // A real API key here is a short hex string; this rejects an absurdly
  // large keyring value instead of accepting it as a token, independent
  // of whatever wrote it there.
  readonly property int maxTokenLength: 4096

  signal tokenLoaded(string token)
  signal tokenCleared()
  signal clearFailed(string message)
  signal error(string message)

  function lookup() {
    lookupProcess.buf = "";
    lookupProcess.overflowed = false;
    lookupProcess.command = ["secret-tool", "lookup", "application", root.schema];
    lookupProcess.running = true;
  }

  function store(newToken) {
    storeProcess.command = ["secret-tool", "store", "--label=Keeply for Omarchy", "application", root.schema];
    storeProcess.stdinEnabled = true;
    storeProcess.running = true;
  }

  // Reports tokenCleared() only once the keyring confirms the credential is
  // gone. The exit code of `secret-tool clear` can't tell: it is 1 without a
  // message both when there was nothing to remove and when a match was left in
  // place (a locked keyring). So a lookup afterwards decides.
  function clear() {
    if (clearProcess.running || verifyClearedProcess.running) return;
    clearProcess.command = ["secret-tool", "clear", "application", root.schema];
    clearProcess.running = true;
  }

  property Process lookupProcess: Process {
    id: lookupProcess
    property string buf: ""
    property bool overflowed: false

    stdout: SplitParser {
      // An empty splitMarker delivers whatever a single OS read returns,
      // rather than the default "\n" behavior of buffering an entire line
      // internally before onRead ever fires once. With the default, a
      // keyring value with no embedded newline would be fully buffered by
      // SplitParser itself — outside this file's control — before the
      // length check below ever got a chance to run, exactly the
      // post-materialization gap already fixed for API responses.
      splitMarker: ""
      onRead: function(value) {
        if (lookupProcess.overflowed) return;
        var next = lookupProcess.buf + value;
        if (next.length > root.maxTokenLength) {
          lookupProcess.overflowed = true;
          if (lookupProcess.running) lookupProcess.signal(15); // SIGTERM
          return;
        }
        lookupProcess.buf = next;
      }
    }
    onRunningChanged: {
      if (running) return;
      if (lookupProcess.overflowed) {
        root.token = "";
        root.error("Stored credential is invalid");
      } else {
        var val = lookupProcess.buf.trim();
        if (val.length > 0) {
          root.token = val;
          root.tokenLoaded(root.token);
        } else {
          root.token = "";
        }
      }
    }
  }

  property Process storeProcess: Process {
    stdinEnabled: true
    onStarted: {
      storeProcess.write(root._pendingToken + "\n");
      storeProcess.stdinEnabled = false;
    }
    onRunningChanged: {
      if (!running) {
        root.lookup();
      }
    }
  }

  property Process clearProcess: Process {
    id: clearProcess
    onRunningChanged: {
      if (running) return;
      verifyClearedProcess.exitCode = -1;
      verifyClearedProcess.sawOutput = false;
      verifyClearedProcess.command = ["secret-tool", "lookup", "application", root.schema];
      verifyClearedProcess.running = true;
    }
  }

  property Process verifyClearedProcess: Process {
    id: verifyClearedProcess
    property int exitCode: -1 // stays -1 when secret-tool could not start
    property bool sawOutput: false

    // Only whether there is output matters, so none of it is kept. On stdout
    // it is the credential, on stderr the reason the keyring can't be read.
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(value) { if (value.length > 0) verifyClearedProcess.sawOutput = true; }
    }
    stderr: SplitParser {
      splitMarker: ""
      onRead: function(value) { if (value.length > 0) verifyClearedProcess.sawOutput = true; }
    }
    onExited: function(exitCode, exitStatus) {
      verifyClearedProcess.exitCode = exitCode;
    }
    onRunningChanged: {
      if (running) return;
      // "No such credential" is exit code 1 without any output.
      if (verifyClearedProcess.exitCode === 1 && !verifyClearedProcess.sawOutput) {
        root.token = "";
        root.tokenCleared();
      } else {
        root.clearFailed("Could not remove your sign-in from the keyring. Unlock it and try again.");
      }
    }
  }

  property string _pendingToken: ""

  Component.onCompleted: {
    lookup();
  }
}
