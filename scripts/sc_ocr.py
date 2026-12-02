"""OCR fallback for finding text when the accessibility tree has nothing (canvas, games, old apps).

    available() -> "winrt" | "powershell" | "tesseract" | None
    ocr(img, lang=None) -> list of {"text", "x", "y", "w", "h", "kind": "line" | "word"}  (image px)

Windows: the built-in Windows.Media.Ocr engine. In process through the optional `winrt`
packages when they can be imported (fast: ~50 ms for 1280x720), otherwise through a
PowerShell script (~1 s, no dependencies). The `winrt` packages are looked up in the
normal path and in `<skill>/pydeps`; nothing is installed here.
Linux: the `tesseract` command line tool (rus+eng). When it is not installed, ensure() fetches it
once, without root: `apt-get download` from the system's own (signed) package sources, unpacked
with `dpkg-deb -x` into ~/.local/share/ai-screen/tesseract (~25 MB, ~2 s). Debian/Ubuntu only.
Russian is preferred, then English: the Russian engine reads Latin text as well.
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
IS_WIN = sys.platform == "win32"
PS_TIMEOUT_S = 30
PREFERRED_LANGS = ("ru", "en-US", "en")


class OcrError(Exception):
    pass


# ---------------------------------------------------------------- winrt (optional, in process)

_winrt = None  # module namespace once imported, False when unavailable


def _winrt_mods():
    global _winrt
    if _winrt is not None:
        return _winrt or None
    if not IS_WIN:
        _winrt = False
        return None
    for extra in (os.path.join(os.path.dirname(HERE), "pydeps"),):  # only the skill's own folder
        if os.path.isdir(extra) and extra not in sys.path:
            sys.path.append(extra)  # appended: never shadows the user's own packages
    try:
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
        from winrt.windows.storage.streams import DataWriter
        from winrt.windows.globalization import Language
    except Exception:
        _winrt = False
        return None
    _winrt = {"OcrEngine": OcrEngine, "SoftwareBitmap": SoftwareBitmap, "BitmapPixelFormat": BitmapPixelFormat,
              "BitmapAlphaMode": BitmapAlphaMode, "DataWriter": DataWriter, "Language": Language}
    return _winrt


_engines = {}


def _winrt_engine(lang):
    m = _winrt_mods()
    key = lang or "auto"
    if key in _engines:
        return _engines[key]
    eng = None
    for tag in ([lang] if lang else list(PREFERRED_LANGS)):
        try:
            language = m["Language"](tag)
            if m["OcrEngine"].is_language_supported(language):
                eng = m["OcrEngine"].try_create_from_language(language)
        except Exception:
            eng = None
        if eng:
            break
    if eng is None:
        eng = m["OcrEngine"].try_create_from_user_profile_languages()
    if eng is None:
        raise OcrError("no OCR language is installed (Settings > Time & Language > Language)")
    _engines[key] = eng
    return eng


def _ocr_winrt(img, lang):
    import asyncio
    m = _winrt_mods()
    eng = _winrt_engine(lang)
    rgba = img.convert("RGBA")
    w = m["DataWriter"]()
    w.write_bytes(rgba.tobytes("raw", "BGRA"))
    bmp = m["SoftwareBitmap"].create_copy_from_buffer(w.detach_buffer(), m["BitmapPixelFormat"].BGRA8,
                                                      rgba.width, rgba.height, m["BitmapAlphaMode"].PREMULTIPLIED)

    async def run():
        return await eng.recognize_async(bmp)

    res = asyncio.run(run())
    lines = []
    for ln in res.lines:
        words = [{"text": wd.text, "x": wd.bounding_rect.x, "y": wd.bounding_rect.y,
                  "w": wd.bounding_rect.width, "h": wd.bounding_rect.height} for wd in ln.words]
        lines.append({"text": ln.text, "words": words})
    return lines


# ---------------------------------------------------------------- PowerShell (Windows, no dependencies)

_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and
  $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
$engine = $null
foreach ($tag in $env:SC_OCR_LANGS.Split(',')) {
  if (-not $tag) { continue }
  $l = New-Object Windows.Globalization.Language $tag
  if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($l)) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l); break }
}
if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
if (-not $engine) { throw 'no OCR language installed' }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:SC_OCR_IMG)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
$stream.Dispose()
$out = @(foreach ($ln in $res.Lines) {
  @{ text = $ln.Text; words = @(foreach ($w in $ln.Words) { $r = $w.BoundingRect;
     @{ text = $w.Text; x = $r.X; y = $r.Y; w = $r.Width; h = $r.Height } }) }
})
ConvertTo-Json -InputObject $out -Depth 5 -Compress
"""


def _powershell():
    """The system's own PowerShell by absolute path: never a `powershell.exe` planted in PATH or cwd."""
    p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                     "powershell.exe")
    return p if os.path.isfile(p) else None


def _ocr_powershell(img, lang):
    ps = _powershell()
    fd, path = tempfile.mkstemp(prefix="sc-ocr-", suffix=".png")
    os.close(fd)
    try:
        img.convert("RGB").save(path, compress_level=1)
        env = dict(os.environ, SC_OCR_IMG=path, SC_OCR_LANGS=lang or ",".join(PREFERRED_LANGS))
        enc = base64.b64encode(_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
        try:
            r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                "-EncodedCommand", enc], capture_output=True, env=env, timeout=PS_TIMEOUT_S,
                               creationflags=0x08000000)  # CREATE_NO_WINDOW
        except subprocess.TimeoutExpired:
            raise OcrError(f"PowerShell OCR took longer than {PS_TIMEOUT_S} s")
        out = r.stdout.decode("utf-8", "replace").strip()
        if r.returncode != 0 or not out:
            err = r.stderr.decode("utf-8", "replace").strip().splitlines()
            raise OcrError("PowerShell OCR failed: " + (err[0] if err else f"exit {r.returncode}"))
        data = json.loads(out)
        if isinstance(data, dict):  # PowerShell 5 unwraps one-element arrays
            data = [data]
        for ln in data:
            if isinstance(ln.get("words"), dict):
                ln["words"] = [ln["words"]]
        return data
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------- tesseract (Linux)

LOCAL_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                         "ai-screen", "tesseract")
TESS_PACKAGES = ("tesseract-ocr", "tesseract-ocr-rus", "tesseract-ocr-eng", "tesseract-ocr-osd")
RETRY_AFTER_S = 3600  # a failed fetch (offline, no apt) is not retried on every `see`
MAX_PACKAGES = 25


def _local_tess():
    """(argv0, env) of the user-local tesseract, or None."""
    exe = os.path.join(LOCAL_DIR, "usr", "bin", "tesseract")
    if not os.access(exe, os.X_OK):
        return None
    libs = [os.path.join(LOCAL_DIR, "usr", "lib", d) for d in os.listdir(os.path.join(LOCAL_DIR, "usr", "lib"))
            if os.path.isdir(os.path.join(LOCAL_DIR, "usr", "lib", d))] \
        if os.path.isdir(os.path.join(LOCAL_DIR, "usr", "lib")) else []
    data = next((os.path.dirname(os.path.join(r, f)) for r, _, fs in os.walk(os.path.join(LOCAL_DIR, "usr", "share"))
                 for f in fs if f == "eng.traineddata"), None)
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.pathsep.join(libs + [env["LD_LIBRARY_PATH"]] if env.get("LD_LIBRARY_PATH") else libs)
    if data:
        env["TESSDATA_PREFIX"] = data
    return exe, env


def _tess():
    exe = shutil.which("tesseract")
    return (exe, None) if exe else _local_tess()


def _installed(pkg):
    r = subprocess.run(["dpkg-query", "-W", "-f=${Status}", pkg], capture_output=True, text=True)
    return r.returncode == 0 and "install ok installed" in r.stdout


def _missing_packages():
    """tesseract and the libraries it needs that the system does not have yet (first-level alternatives)."""
    todo, seen, out = list(TESS_PACKAGES), set(), []
    while todo:
        pkg = todo.pop(0)
        if pkg in seen:
            continue
        seen.add(pkg)
        if _installed(pkg):
            continue
        out.append(pkg)
        if len(out) > MAX_PACKAGES:
            raise OcrError("tesseract needs too many packages here; install it with apt instead")
        r = subprocess.run(["apt-cache", "depends", "--no-recommends", "--no-suggests", "--no-conflicts",
                            "--no-breaks", "--no-replaces", "--no-enhances", pkg], capture_output=True, text=True,
                           env=dict(os.environ, LC_ALL="C"))  # "Зависит:" on a Russian system
        group = []
        for ln in r.stdout.splitlines()[1:] + ["  Depends: <end>"]:
            ln = ln.strip()
            alt = ln.startswith("|")
            if ":" not in ln or not ln.lstrip("|").startswith(("Depends:", "PreDepends:")):
                continue
            name = ln.split(":", 1)[1].strip()
            group.append(name)
            if alt:
                continue
            real = [n for n in group if not n.startswith("<") and n != "<end>"]
            group = []
            if real and not any(_installed(n) for n in real):
                todo.append(real[0])
    return out


def ensure(log=None):
    """Make an OCR engine available if it can be done without root. Returns available()."""
    if available() or IS_WIN or not (shutil.which("apt-get") and shutil.which("dpkg-deb")):
        return available()
    parent = os.path.dirname(LOCAL_DIR)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    mark = os.path.join(parent, "tesseract.failed")
    try:
        if time.time() - os.path.getmtime(mark) < RETRY_AFTER_S:
            return None
    except OSError:
        pass
    work = tempfile.mkdtemp(prefix="tesseract-", dir=parent)
    try:
        pkgs = _missing_packages()
        debs = os.path.join(work, "debs")
        os.mkdir(debs)
        r = subprocess.run(["apt-get", "download"] + pkgs, cwd=debs, capture_output=True, text=True, timeout=180)
        if r.returncode != 0:
            raise OcrError("apt-get download failed: " + r.stderr.strip()[-300:])
        root = os.path.join(work, "root")
        for f in sorted(os.listdir(debs)):
            subprocess.run(["dpkg-deb", "-x", os.path.join(debs, f), root], check=True, capture_output=True)
        shutil.rmtree(debs)
        if os.path.exists(LOCAL_DIR):
            shutil.rmtree(LOCAL_DIR)
        os.rename(root, LOCAL_DIR)
        t = _local_tess()
        ok = t and subprocess.run([t[0], "--list-langs"], env=t[1], capture_output=True, timeout=20).returncode == 0
        if not ok:
            shutil.rmtree(LOCAL_DIR, ignore_errors=True)
            raise OcrError("the fetched tesseract does not start (a library is missing)")
        if log:
            log(f"ocr: fetched tesseract into {LOCAL_DIR} ({', '.join(pkgs)})")
        return available()
    except (OSError, subprocess.SubprocessError, OcrError) as e:
        with open(mark, "w") as f:
            f.write(str(e))
        if log:
            log(f"ocr: could not fetch tesseract: {e}")
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _ocr_tesseract(img, lang):
    fd, path = tempfile.mkstemp(prefix="sc-ocr-", suffix=".png")
    os.close(fd)
    try:
        img.convert("RGB").save(path, compress_level=1)
        langs = lang or "rus+eng"
        exe, env = _tess() or ("tesseract", None)
        r = subprocess.run([exe, path, "stdout", "-l", langs, "tsv"], capture_output=True, timeout=60, env=env)
        if r.returncode != 0:  # the Russian pack may be missing: retry with whatever is installed
            r = subprocess.run([exe, path, "stdout", "tsv"], capture_output=True, timeout=60, env=env)
        if r.returncode != 0:
            raise OcrError("tesseract failed: " + r.stderr.decode("utf-8", "replace").strip()[:200])
        return _parse_tsv(r.stdout.decode("utf-8", "replace"))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _parse_tsv(tsv):
    lines = {}
    rows = tsv.splitlines()
    for row in rows[1:]:
        f = row.split("\t")
        if len(f) < 12 or f[0] != "5":
            continue
        text = f[11].strip()
        if not text:
            continue
        key = (f[2], f[3], f[4])  # block, paragraph, line
        lines.setdefault(key, []).append({"text": text, "x": int(f[6]), "y": int(f[7]),
                                          "w": int(f[8]), "h": int(f[9])})
    return [{"text": " ".join(w["text"] for w in words), "words": words} for words in lines.values()]


# ---------------------------------------------------------------- public

def available():
    if IS_WIN:
        if _winrt_mods():
            return "winrt"
        return "powershell" if _powershell() else None
    return "tesseract" if _tess() else None


def _flatten(lines, k):
    """Lines with nested words -> flat list of line and word boxes in the caller's image px."""
    out = []
    for ln in lines:
        words = [w for w in ln.get("words") or [] if str(w.get("text", "")).strip()]
        boxes = []
        for w in words:
            x, y, ww, hh = (float(w[c]) / k for c in ("x", "y", "w", "h"))
            boxes.append((x, y, x + ww, y + hh))
            out.append({"text": str(w["text"]), "x": round(x), "y": round(y), "w": max(1, round(ww)),
                        "h": max(1, round(hh)), "kind": "word"})
        text = str(ln.get("text") or " ".join(str(w["text"]) for w in words)).strip()
        if boxes and text:
            x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
            x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
            out.append({"text": text, "x": round(x0), "y": round(y0), "w": max(1, round(x1 - x0)),
                        "h": max(1, round(y1 - y0)), "kind": "line"})
    return out


MAX_SIDE = 4000  # Windows OCR refuses images over OcrEngine.MaxImageDimension (10000); smaller is faster


def ocr(img, lang=None):
    """Recognise text on a PIL image. Boxes are in that image's pixels."""
    how = available()
    if not how:
        raise OcrError("no OCR engine: on Windows PowerShell is needed; on Linux install tesseract-ocr "
                       "(and tesseract-ocr-rus)")
    k = 1.0
    if max(img.size) > MAX_SIDE:
        k = MAX_SIDE / max(img.size)
        img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))))
    if how == "winrt":
        try:
            lines = _ocr_winrt(img, lang)
        except OcrError:
            raise
        except Exception:  # a broken winrt install: the PowerShell route still works
            lines = _ocr_powershell(img, lang)
    elif how == "powershell":
        lines = _ocr_powershell(img, lang)
    else:
        lines = _ocr_tesseract(img, lang)
    return _flatten(lines, k)
