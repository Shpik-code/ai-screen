"""Python modules screenctl needs on Linux, fetched without root when the system lacks them.

Pillow and python-xlib (+ six) are usually there as distro packages (python3-pil, python3-xlib). When
they are not, a fresh machine would stop at "sudo apt install …", which an agent cannot do. So the
wheels are fetched from PyPI over HTTPS, checked against PyPI's sha256, and unpacked into
<skill>/pydeps. That folder is appended to sys.path: the system's own copies always win. Pillow's
manylinux wheels carry their own libraries, so no system libraries are needed either.
"""

import importlib.util
import os
import platform
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PYDEPS = os.path.join(os.path.dirname(HERE), "pydeps")
NEEDS = (("PIL", "pillow"), ("Xlib", "python-xlib"), ("six", "six"))  # (module, PyPI project)
TIMEOUT_S = 30
RETRY_AFTER_S = 300  # after a failed fetch (offline?) commands do not wait on the network again
TRIES = 3
MAX_WHEEL_BYTES = 30 * 1024 * 1024
FAILED = os.path.join(PYDEPS, ".failed")
LEGACY = {"manylinux1": (2, 5), "manylinux2010": (2, 12), "manylinux2014": (2, 17)}


def add_path():
    if os.path.isdir(PYDEPS) and PYDEPS not in sys.path:
        sys.path.append(PYDEPS)  # appended: never shadows the user's own packages


def missing():
    add_path()
    return [(mod, proj) for mod, proj in NEEDS if importlib.util.find_spec(mod) is None]


def _glibc():
    try:
        name, ver = os.confstr("CS_GNU_LIBC_VERSION").split()
        major, minor = ver.split(".")[:2]
        return (int(major), int(minor)) if name == "glibc" else None
    except (ValueError, OSError, AttributeError):
        return None


def _platform_ok(tag, glibc, arch):
    if tag == "any":
        return True
    if glibc is None or not tag.endswith("_" + arch):
        return False
    head = tag[:-len(arch) - 1]
    if head in LEGACY:
        return LEGACY[head] <= glibc
    parts = head.split("_")
    if len(parts) == 3 and parts[0] == "manylinux" and parts[1].isdigit() and parts[2].isdigit():
        return (int(parts[1]), int(parts[2])) <= glibc
    return False


def wheel_fits(filename, py=None, glibc=None, arch=None):
    """Can this interpreter use the wheel? Tags: name-ver(-build)-python-abi-platform.whl."""
    if not filename.endswith(".whl"):
        return False
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return False
    py = py or sys.version_info[:2]
    glibc = glibc if glibc is not None else _glibc()
    arch = arch or platform.machine()
    pys, abis, plats = parts[-3].split("."), parts[-2].split("."), parts[-1].split(".")
    cp = f"cp{py[0]}{py[1]}"
    abi3 = "abi3" in abis and any(p.startswith("cp3") and p[3:].isdigit() and int(p[3:]) <= py[1] for p in pys)
    ok_py = (cp in pys and cp in abis) or ("none" in abis and "py3" in pys) or abi3
    return ok_py and any(_platform_ok(p, glibc, arch) for p in plats)


def _get(url):
    import urllib.request  # only when something is fetched: every command starts without the network stack
    req = urllib.request.Request(url, headers={"User-Agent": "ai-screen-deps"})
    for attempt in range(TRIES):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                data = r.read(MAX_WHEEL_BYTES + 1)
            break
        except OSError:
            if attempt + 1 == TRIES:
                raise
            time.sleep(1 + attempt)
    if len(data) > MAX_WHEEL_BYTES:
        raise OSError(f"{url}: larger than {MAX_WHEEL_BYTES} bytes")
    return data


def _pick(project):
    import json
    info = json.loads(_get(f"https://pypi.org/pypi/{project}/json"))
    files = [f for f in info.get("urls", []) if f.get("packagetype") == "bdist_wheel"
             and not f.get("yanked") and wheel_fits(f["filename"])]
    if not files:
        raise OSError(f"no {project} wheel on PyPI for Python {sys.version_info[0]}.{sys.version_info[1]} "
                      f"on {platform.machine()}")
    return files[0]


def _install(project):
    import hashlib
    import io
    import zipfile
    f = _pick(project)
    if not f["url"].startswith("https://files.pythonhosted.org/"):
        raise OSError(f"unexpected download host for {project}: {f['url']}")
    data = _get(f["url"])
    if hashlib.sha256(data).hexdigest() != f["digests"]["sha256"]:
        raise OSError(f"{f['filename']}: sha256 does not match PyPI")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():  # a wheel's paths stay inside the folder it is unpacked into
            if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
                raise OSError(f"{f['filename']}: unsafe path {name}")
        z.extractall(PYDEPS)
    return f["filename"]


def ensure(log=None):
    """Fetch what is missing (Linux). Returns the projects still missing: [] when everything imports."""
    need = missing()
    if not need or not sys.platform.startswith("linux"):
        return [proj for _, proj in need]
    try:
        if time.time() - os.stat(FAILED).st_mtime < RETRY_AFTER_S:
            return [proj for _, proj in need]
    except OSError:
        pass
    os.makedirs(PYDEPS, exist_ok=True)
    print(f"ai-screen: fetching {', '.join(p for _, p in need)} from PyPI (once, no root)…", file=sys.stderr)
    problems = []
    for _, proj in need:
        try:
            got = _install(proj)
            if log:
                log(f"deps: installed {got} into {PYDEPS}")
        except Exception as e:  # offline, a bad download, an odd wheel: report it, never stop the command
            problems.append(f"{proj}: {e}")
    importlib.invalidate_caches()
    add_path()
    still = [proj for mod, proj in NEEDS if importlib.util.find_spec(mod) is None]
    if still:
        with open(FAILED, "w") as fh:
            fh.write("\n".join(problems or still))
        print("ai-screen: could not fetch " + "; ".join(problems or still), file=sys.stderr)
        return still
    try:
        os.remove(FAILED)
    except OSError:
        pass
    return []
