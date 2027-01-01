# ByteFlow Browser (private preview)

A separately launchable, branded native browser built on **Qt WebEngine**, an
open-source Chromium-derived engine embedded in the application. It does not
open an external Chrome process or send browsing through a paid cloud API.
Qt supplies the rendering subprocesses. This is not a Chromium fork.

## Start it

With a desktop Python environment and Qt's platform/runtime requirements installed:

```sh
python -m pip install ".[embedded-browser]"
byteflow-browser https://example.com
# or python -m byteflow.embedded_browser https://example.com
```

The optional dependency is large; basic ByteFlow still installs and starts without
it. The window supports a URL bar, up to 12 movable tabs, back/forward, reload,
and session-only history (100 entries). Ctrl+T / Ctrl+W / Ctrl+L / Ctrl+R are
the usual shortcuts. Close the window to discard profile state.

## Boundaries and security

- Each launch uses an unnamed off-the-record engine profile, memory-only HTTP
  cache, no persistent cookies, and disabled web local storage. Nothing is
  imported from the user's existing browser. This is not anonymity or a network
  sandbox; visited sites can observe connections.
- HTTP(S) navigation; non-web URL schemes, popups, downloads, file pickers,
  filesystem access, permission requests (e.g. camera/mic), client certificates
  and invalid TLS certificates are blocked. JavaScript remains available for
  ordinary sites, but clipboard access, screen capture, plugins and insecure
  mixed content are disabled.
- Does not expose a debug port, JavaScript-to-Python bridge, automation endpoint,
  credential vault, or any direct host action. Rejects Qt runtime environment
  overrides that could enable remote debugging or disable Chromium protections.
- Browser Lab (`byteflow/browser_control.py`) stays separate and unchanged:
  it is the current Playwright agent browser. This preview is **manual only**;
  connecting it to an AI agent requires a separate explicit permission,
  observation/action and confirmation design. No claims of task automation in
  this embedded window yet.
- No extensions, sync, password manager, persistent accounts, downloads, or
  general-purpose secure-browser guarantee. Keep Qt patched; review supported
  OS builds and sandbox availability before distributing.

## Verification

```sh
python -m unittest discover -s tests -p test_embedded_browser_policy.py -v
QT_QPA_PLATFORM=offscreen python tests/embedded_browser_smoke.py
```

Native integration smoke uses a local HTTP fixture and the real embedded
Chromium rendering engine. It covers address navigation, two tabs, back/forward,
private profile, rejected file URL, session history and clean closure. Cloud Linux
software rendering passed, while hardware GPU, Windows desktop distribution,
real-site compatibility, downloads and all denied-permission paths have not
been fully certified.

## Engine choice and licensing

- Qt WebEngine: https://doc.qt.io/qt-6.8/qtwebengine-overview.html
- Qt WebEngine licensing: https://doc.qt.io/qt-6.8/qtwebengine-licensing.html
- PySide6: https://doc.qt.io/qtforpython-6/licenses.html
- Electron's WebContentsView is a feasible alternative, but would introduce a
  separate Node runtime and app architecture:
  https://www.electronjs.org/docs/latest/api/web-contents-view
  and https://www.electronjs.org/docs/latest/tutorial/security/
- CEF offers C/C++ embedding but increases native packaging/integration complexity:
  https://cef-builds.spotifycdn.com/docs/156.0/index.html

Qt's WebEngine open-source licensing includes LGPLv3/GPL options and bundled
Chromium component licenses. This patch depends on separately installed
PySide6 binaries; it does not vendor Chromium/Qt binaries. Any future packaged
distribution must include appropriate Qt/PySide6 and Chromium third-party
license notices, corresponding source/relinking and other applicable obligations.
Inspect the exact versions shipped and plan security updates before release.
