# Changelog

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
