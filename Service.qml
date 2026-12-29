import QtQuick
import Quickshell.Io
import qs.Commons

import "Model.js" as Model

QtObject {
  id: root

  property bool isLoggedIn: false
  property bool loading: false
  property string errorMessage: ""
  property string user: ""
  property string query: ""
  property var recentBookmarks: []
  property var currentResults: []

  // Credential manager — declared as a property, not inline child
  property CredentialManager credentialManager: CredentialManager {
    id: credManager
    onTokenLoaded: function(token) {
      if (token.length > 0) {
        root.verifyAndConnect(token);
      }
    }
    onTokenCleared: {
      root.isLoggedIn = false;
      root.user = "";
      root.recentBookmarks = [];
      root.currentResults = [];
    }
    // The credential may still be there and would be loaded on the next
    // startup, so don't show this as signed out.
    onClearFailed: function(message) {
      root.errorMessage = message;
    }
  }

  // API bridge — runs each request in a short-lived helper process
  // (bin/keeply-api) instead of QML's own XMLHttpRequest, since Qt
  // materializes the entire response into responseText inside this
  // long-lived shell process as it streams in, before any JS callback
  // can inspect or bound it. See ApiBridge.qml.
  property ApiBridge apiBridge: ApiBridge {
    id: api
  }

  // Auth bridge for OAuth flow
  property AuthBridge authBridge: AuthBridge {
    id: bridge
    onSuccess: function(token) {
      credManager._pendingToken = token;
      credManager.store(token);
      root.verifyAndConnect(token);
    }
    onFailed: function(message) {
      root.loading = false;
      root.errorMessage = message;
    }
  }

  function login() {
    root.loading = true;
    root.errorMessage = "";
    bridge.start();
  }

  function logout() {
    root.errorMessage = "";
    credManager.clear();
  }

  function verifyAndConnect(token) {
    root.loading = true;
    root.errorMessage = "";
    api.verifyToken(token, function(result, err) {
      root.loading = false;
      if (result) {
        root.isLoggedIn = true;
        root.user = result.email || result.name || "";
        root.fetchRecent();
      } else {
        root.isLoggedIn = false;
        root.user = "";
        if (err === "Request failed (401)" || err === "Request failed (403)") {
          // The server has definitively rejected this token (revoked,
          // expired, or otherwise no longer valid) — holding onto it
          // serves no purpose.
          credManager.clear();
        } else {
          // Anything else (network unreachable, a 5xx, a timeout) says
          // nothing about whether the token itself is still good. Clearing
          // it here would force a full new OAuth flow over what might be
          // a one-off blip; keep it and let retryIfNeeded() try again the
          // next time the panel opens.
          root.errorMessage = err || "Could not verify your Keeply account.";
        }
      }
    });
  }

  function fetchRecent() {
    if (!root.isLoggedIn) return;
    var token = credManager.token;
    root.loading = true;
    api.fetchBookmarks(token, 1, 20, "date-desc", function(result, err) {
      root.loading = false;
      if (result && result.data) {
        root.errorMessage = "";
        var rows = Model.bookmarksToRows(result.data);
        root.recentBookmarks = rows;
        if (root.query.length === 0) {
          root.currentResults = rows;
        }
      } else {
        root.errorMessage = err || "Could not load your bookmarks.";
      }
    });
  }

  // Called whenever the panel opens. fetchRecent() and verifyAndConnect()
  // otherwise only ever run once, right at startup — if that one attempt
  // hits a transient failure, nothing would retry it short of restarting
  // the whole shell, and reopening the panel would silently show a
  // half-connected or empty state indefinitely.
  function retryIfNeeded() {
    if (root.loading) return;
    if (root.isLoggedIn) {
      if (root.recentBookmarks.length === 0) {
        root.fetchRecent();
      }
    } else if (credManager.token.length > 0) {
      root.verifyAndConnect(credManager.token);
    }
  }

  function search(q) {
    if (!root.isLoggedIn) return;
    root.query = q;

    if (q.length === 0) {
      // The reply to a running search is ignored from here on, so it won't reset this.
      root.loading = false;
      root.errorMessage = "";
      root.currentResults = root.recentBookmarks;
      return;
    }

    var token = credManager.token;
    root.loading = true;
    api.searchBookmarks(token, q, 1, 30, function(result, err) {
      // A faster keystroke may have already superseded this request.
      if (root.query !== q) return;
      root.loading = false;
      if (result && result.hits) {
        var rows = Model.bookmarksToRows(result.hits);
        root.errorMessage = "";
        root.currentResults = rows;
      } else {
        root.errorMessage = err || "Could not search your bookmarks.";
        root.currentResults = [];
      }
    });
  }

  function openBookmark(url) {
    // Bookmark URLs come from the server, not user input typed here, but
    // never hand an arbitrary scheme to the platform's URL handler — only
    // plain web links should ever come out of a bookmark manager.
    var scheme = String(url || "").match(/^([a-zA-Z][a-zA-Z0-9+.-]*):/);
    if (!scheme || (scheme[1].toLowerCase() !== "http" && scheme[1].toLowerCase() !== "https")) {
      root.errorMessage = "Refused to open a non-web link.";
      return;
    }
    Qt.openUrlExternally(url);
  }

  Component.onCompleted: {
    credManager.lookup();
  }
}
