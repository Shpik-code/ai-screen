# Changelog

## 2.4.0

- **A soft glow instead of the frame.** The window the agent works in is outlined by a thin light edge
  and a glow that fades smoothly into the window and slowly breathes. Violet by default; pick another
  colour (six ready ones or any of your own) in the app's settings, it changes at once.
- The "agent working here" tag is part of the glow and never drifts away from the window.
- No more blinking while the agent works: the checks after each action ignore the window's edge
  instead of hiding the overlay, and a screenshot only makes the glow see-through for a moment.
- The glow no longer takes the keyboard focus from the agent's window when it appears.
- Linux: the same glow with a compositor (GNOME, KDE, Xfce…); without one, a thin frame in that colour.
  Checked on a real X server in CI.
- `overlay_style` is replaced by `overlay_color`.

## 2.3.2

- **A stop no longer locks the agent out.** Ctrl+Alt+Q or the app's stop button cuts off what the agent
  is doing right now. When you ask it for something again, it simply shows the permission request (with
  when and how you stopped it), and your "Allow" lifts the stop. Closing the app lifts a stop too, so a
  forgotten one never lingers. The `pause_expire_hours` setting, the close warning and the "turn it back
  on?" question from 2.3.1 are gone: they are not needed any more.

## 2.3.1

- A stop now says how and when it was set ("with the Emergency stop button on 30.11 at 22:42, 17 h ago"):
  in the agent's PAUSED error, in `doctor`, `target` and in the app. The app warns when you close it while
  the agent is stopped, and asks to turn it back on when you open it hours later. `pause_expire_hours`
  makes a stop lift itself (off by default).
- Fields with an input mask (prices, phones, dates) no longer lose typed digits: digits are sent as real
  key presses, `type --into` pastes the text if the field still shows something else, and `type --paste`
  pastes on request. Your clipboard text is put back.
- `see`, `page`: long lists come in pages with a clear "shown 1-150 of 400, `--offset 150`" line;
  `--full` shows names and values uncut; `page` lists links with their whole address.
- `find`/`reveal`: of several copies the one nearest the screen is used, and a hint that does not change
  after scrolling is reported as a hidden copy instead of "scroll up" again.

## 2.3.0

- **Background mode** (Chrome, Yandex Browser, Edge, Brave): the agent works in your open tab without
  your mouse and keyboard, several times faster, while you keep working. Off by default; switch it on
  in the app → Settings and add the ai-screen extension once. Firefox is not supported.
- **Faster in browsers**: page text is read directly, the agent finds and scrolls to things in long
  chats, side lists and other tabs by itself (`select window 'tab name'`).
- **Installs itself**: OCR and the Python modules are fetched on first use, no `sudo` needed.
- Safer `goto` (never types into a terminal) and a clear warning on Wayland.
- Your settings now live in `~/.config/ai-screen/`, so `git pull` never conflicts with them.

## 2.2.1

- Linux/X11: an "Allow" given while synthetic input (XTEST: xdotool, screenctl, any other tool) was
  on the screen is refused, so the agent cannot approve its own request there either. Checked
  against a real X server (Xvfb + xdotool) in CI.
- The app shows a request only after the input guard is watching it.

## 2.2.0

First public release.

- Reads windows as text through UI Automation (Windows) and AT-SPI (Linux): `see`, `find`, `page`, `url`.
- Acts on elements by their labels: `click --text`, `type --into`, `mark --text`, `highlight --text`,
  with automatic scrolling to elements below the fold (`reveal`).
- `batch` with `expect` checks that stop the chain (exit code 4), `wait` for text, titles, values or
  a settled screen.
- `goto` opens an address in the selected browser window.
- OCR fallback (Windows.Media.Ocr, tesseract) for windows without accessible text.
- MCP server (`ai-screen-mcp`) and a pip-installable package (`screenctl`).
- One-time per-window consent, input confined to the window, stop hotkey, synthetic input blocked
  during permission requests on Windows.
- The app window that opens for an agent's request closes by itself when the agent is finished.
- English interface by default, Russian when the system language is Russian.
