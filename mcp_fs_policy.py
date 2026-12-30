"""Local MCP filesystem policy 1.0.0. Vendored verbatim across the server fleet."""
import contextlib
import contextvars
import ctypes
import errno
import functools
import inspect
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from typing import get_type_hints

VERSION = "1.0.0"
_request = contextvars.ContextVar("mcp_files", default=None)
_FIELDS = dict(input_root=None, output_root=None, include_hidden=False,
               allow_hydration=False, allow_appdata_write=False)


class Denied(ValueError):
    def __init__(self, code="path_denied"):
        self.code = code
        super().__init__(code)


def properties():
    return {k: {"type": "string" if v is None else "boolean"} for k, v in _FIELDS.items()}


def pop_options(arguments):
    return {k: arguments.pop(k) for k in _FIELDS if k in arguments}


@contextlib.contextmanager
def scope(**options):
    for key, value in options.items():
        if key not in _FIELDS or not (isinstance(value, bool) if _FIELDS[key] is False
                                      else value is None or isinstance(value, str)):
            raise Denied("invalid_argument")
    token = _request.set({**_FIELDS, **options})
    try:
        yield
    finally:
        proc = _request.get().get("bridge")
        _request.reset(token)
        if proc is not None:
            try:
                proc.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()


def scoped(fn):
    """Expose request options to MCPServer without changing the tool implementation."""
    hints = get_type_hints(fn, include_extras=True)
    sig = inspect.signature(fn)
    params = [p.replace(annotation=hints.get(p.name, p.annotation)) for p in sig.parameters.values()]
    for name, default in _FIELDS.items():
        hints[name] = str | None if default is None else bool
        params.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY,
                                        default=default, annotation=hints[name]))

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with scope(**pop_options(kwargs)):
            return fn(*args, **kwargs)
    wrapper.__signature__ = sig.replace(parameters=params, return_annotation=hints.get("return", sig.return_annotation))
    wrapper.__annotations__ = hints
    return wrapper


def publish(src, dest, *, dir_fd=None):
    """Atomic no-replace on local filesystems, including FAT without hard links."""
    try:
        if dir_fd is None:
            os.link(src, dest)
        else:
            os.link(src, dest, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
        return
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS) and getattr(exc, "winerror", None) not in (1, 50):
            raise
        if os.name == "nt":
            return os.rename(src, dest)
        libc = ctypes.CDLL(None, use_errno=True)
        if not sys.platform.startswith("linux") or not hasattr(libc, "renameat2"):
            raise
        fd = -100 if dir_fd is None else dir_fd
        if libc.renameat2(fd, os.fsencode(src), fd, os.fsencode(dest), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))


def _profile(path):
    if os.name == "nt":
        import mcp_windows
        return mcp_windows.profile_path(path)
    return path


def _under(path, parent):
    return path == parent or path.is_relative_to(parent)


def _select(path, roots):
    return max((root for root in roots if _under(path, root)), key=lambda p: len(p.parts), default=None)


def _safe_name(path):
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("//", "\\")):
        raise Denied()
    for name in path.parts[1:]:
        if (any(c in name for c in ":\\\x00") or name.endswith((" ", ".")) or
                (os.path.isreserved(name) if hasattr(os.path, "isreserved") and not set("*?") & set(name) else re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name)) or any(ord(c) < 32 for c in name)):
            raise Denied()


def _protect(path, ctx, output):
    names = [p.casefold() for p in path.parts]
    protected = {".ssh", ".aws", ".azure", ".kube", ".gnupg", ".password-store",
                 ".git-credentials", ".netrc", ".npmrc", ".pypirc", ".claude.json",
                 ".credentials.json", "credentials", "login data", "cookies", "key4.db",
                 "logins.json", "local state", "ntuser.dat", "system volume information",
                 "$recycle.bin", "credential manager", "keyrings", ".docker"}
    if any(p in protected or p == ".env" or p.startswith(".env.") for p in names):
        raise Denied("protected_path")
    text = "/".join(names) + "/"
    if any("/" + p + "/" in text for p in (
            ".codex/auth.json", ".codex/config.toml", ".claude/settings.json",
            ".config/gh", ".config/gcloud", ".config/chromium", ".config/google-chrome",
            ".mozilla/firefox", "microsoft/protect", "microsoft/vault", "microsoft/edge/user data",
            "google/chrome/user data", "mozilla/firefox/profiles", "code/user/mcp.json")):
        raise Denied("protected_path")
    if not ctx["include_hidden"] and any(name.startswith(".") for name in names[1:]):
        raise Denied("hidden")
    if output and not ctx["allow_appdata_write"] and "appdata" in names and (os.name == "nt" or ctx.get("drives")):
        if not any(_under(path, p) for p in ctx.get("temps", ())):
            raise Denied("appdata_write_denied")


def _unescape(field):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)


def _mounts():
    mounts = {}
    if sys.platform.startswith("linux"):
        for line in Path("/proc/self/mountinfo").read_text(errors="surrogateescape").splitlines():
            left, right = line.split(" - ", 1)
            _, _, dev, sub, point, *_ = left.split()
            kind, source, options = right.split()[:3]
            mounts[Path(_unescape(point))] = (kind, dev, _unescape(sub), _unescape(source), options)
    return mounts


def _removable(dev):
    try:
        node = Path("/sys/dev/block", dev).resolve(strict=True)
        for parent in [node, *node.parents]:
            if (parent / "removable").is_file() and (parent / "removable").read_text().strip() == "1":
                return True
            if (parent / "subsystem").resolve().name == "usb":
                return True
    except OSError:
        pass
    return False


def _drvfs(record):
    kind, _, sub, source, options = record
    if kind in ("9p", "drvfs") and sub == "/" and (kind == "drvfs" or "aname=drvfs" in options):
        if re.fullmatch(r"[a-zA-Z]:[\\/]?", source):
            return source[0].upper()
    return None


_LOCAL = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "tmpfs", "overlay",
          "vfat", "msdos", "exfat", "ntfs", "ntfs3", "f2fs", "hfsplus", "udf", "ramfs"}


def _external(mounts, drives):
    for path, rec in mounts.items():
        kind, dev, sub, source, _ = rec
        if path == Path("/") or sub != "/":
            continue
        letter = _drvfs(rec)
        if letter:
            if drives.get(letter) == "usb":
                yield path
        elif kind in _LOCAL and source.startswith("/dev/") and _removable(dev):
            yield path


def _windows(ctx, path=None):
    import mcp_windows
    if os.name == "nt":
        return mcp_windows.volumes() if path is None else mcp_windows.attributes(path)
    python = os.getenv("MCP_WSL_WINDOWS_PYTHON")
    if not python or not Path(python).is_absolute():
        raise Denied("windows_unavailable")
    import select
    proc = ctx.get("bridge")
    if proc is None:
        program = Path(mcp_windows.__file__).read_text(encoding="utf-8")
        proc = subprocess.Popen([python, "-I", "-S", "-u", "-c", program],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        ctx["bridge"] = proc
    proc.stdin.write((json.dumps(str(path) if path else None) + "\n").encode())
    proc.stdin.flush()
    if not select.select([proc.stdout], [], [], 5)[0]:
        proc.kill()
        raise Denied("windows_unavailable")
    result = json.loads(proc.stdout.readline())
    if result is None:
        raise Denied()
    return result


def _drive_info(ctx):
    if "drives" not in ctx:
        try:
            ctx["drives"], ctx["folders"] = _windows(ctx)
        except (Denied, OSError, ValueError):
            ctx["drives"], ctx["folders"] = {}, {}
    return ctx["drives"]


def _local(path, ctx):
    if os.name == "nt":
        if path.drive[0].upper() not in _drive_info(ctx):
            raise Denied()
        return path
    mounts = ctx["mounts"]
    mount = _select(path, mounts)
    if mount:
        rec = mounts[mount]
        drive = _drvfs(rec)
        if drive and drive in _drive_info(ctx):
            return PureWindowsPath(drive + ":/", *path.relative_to(mount).parts)
        if rec[0] not in _LOCAL or (rec[2] != "/" and rec[2] != str(mount) and rec[0] != "btrfs" and mount not in ctx.get("binds", ())):
            raise Denied()
    elif sys.platform.startswith("linux"):
        raise Denied()
    return None


def _attributes(rows, native, ctx, output, discover):
    import mcp_windows
    for name, row in zip(native.parts[1:], rows):
        attrs, tag, size = row
        if attrs & 4:
            raise Denied("system")
        if attrs & 2 and name.lower() != "appdata" and not ctx["include_hidden"]:
            raise Denied("hidden")
        if attrs & 0x400 and not mcp_windows.cloud(tag):
            raise Denied("link")
        if attrs & 0x441000 and not attrs & 16:
            if discover or output or not ctx["allow_hydration"]:
                raise Denied("hydration_required")
            charges = ctx.setdefault("hydration", {})
            charges[native] = size
            if sum(charges.values()) > 256 * 1024**2:
                raise Denied("hydration_limit")


def _inspect(path, ctx, output=False, discover=False, *, depth=0):
    if depth > 16:
        raise Denied("link")
    _safe_name(path)
    _protect(path, ctx, output)
    native = _local(path, ctx)
    if native:
        if any(c in str(native) for c in "*?"):
            raise Denied()
        _attributes(_windows(ctx, native), native, ctx, output, discover)
    if output and not ctx["allow_appdata_write"] and _select(path, ctx["appdata"]) and not _select(path, ctx["temps"]):
        raise Denied("appdata_write_denied")
    # Check each prefix before descending, including nested mounts.
    for node in [*reversed(path.parents), path]:
        if node in ctx["mounts"]:
            _local(node, ctx)
            if (node not in ctx.get("external", ()) and node not in ctx.get("binds", ())
                    and ctx["mounts"][node][2] != str(node)):
                if any(node != root and node.is_relative_to(root) for root in ctx["roots"]):
                    raise Denied()
        try:
            info = node.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode):
            if native or output or discover:
                raise Denied("link")
            target = Path(os.path.normpath(node.parent / os.readlink(node)))
            _inspect(target / path.relative_to(node), ctx, output, discover, depth=depth + 1)
            return
        elif not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise Denied("special")


def _permitted_root(root, ctx, *, configured=False):
    if not root.is_absolute() or root == Path(root.anchor):
        return False
    try:
        _safe_name(root)
        native = _local(root, ctx)
        if native:
            if len(native.parts) < 2 or native.parts[1].lower() in (
                    "windows", "program files", "program files (x86)", "programdata", "users") and (
                    len(native.parts) < 3 or native.parts[1].lower() != "users"):
                return False
        elif root.parts[1] in {"usr", "bin", "sbin", "etc", "sys", "proc", "dev", "lib", "lib64", "boot"}:
            return False
        if root in (Path("/home"), Path("/mnt"), Path("/var")) or root == Path("/media") and not configured:
            return False
        _inspect(root, ctx, discover=True)
        if root.is_symlink() or not root.is_dir() or root.resolve() != root:
            return False
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def _init(ctx):
    if "mounts" in ctx:
        return
    ctx.update(mounts=_mounts(), temps=[], appdata=[], roots=[])
    home = Path.home()
    candidates = [("home", home)]
    if os.name != "nt":
        candidates.append(("temp", Path("/tmp")))
    for name in ("TMPDIR", "TEMP", "TMP"):
        if os.getenv(name):
            candidates.append(("temp", _profile(Path(os.environ[name]))))
    mounts = ctx["mounts"]
    letters = {_drvfs(r): p for p, r in mounts.items() if _drvfs(r)}
    if os.name == "nt" or letters and os.getenv("MCP_WSL_WINDOWS_PYTHON"):
        drives = _drive_info(ctx)
        folders = dict(ctx["folders"], SYSTEM_TEMP="C:\\Temp")
        for k, raw in folders.items():
            if not raw:
                continue
            win = PureWindowsPath(raw)
            if not win.is_absolute() or win.drive[0].upper() not in drives:
                continue
            root = Path(raw) if os.name == "nt" else letters.get(win.drive[0].upper())
            if root:
                if os.name != "nt":
                    root = root.joinpath(*win.parts[1:])
                kind = "temp" if k in ("TEMP", "TMP", "SYSTEM_TEMP") else k.lower()
                candidates.append((kind, root))
        if os.name == "nt":
            ctx["external"] = [Path(k + ":/") for k, v in drives.items() if v == "usb"]
    if os.name != "nt":
        ctx["external"] = list(_external(mounts, ctx.get("drives", {})))
    for kind, root in candidates:
        if not _permitted_root(root, ctx):
            continue
        if kind == "temp":
            ctx["temps"].append(root)
        if kind in ("appdata", "localappdata"):
            ctx["appdata"].append(root)
        if root not in ctx["roots"]:
            ctx["roots"].append(root)
    ctx["roots"].extend(ctx["external"])


def _operation(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        try:
            if _request.get() is None:
                with scope():
                    return run(*args, **kwargs)
            ctx = _request.get()
            _init(ctx)
            return fn(ctx, *args, **kwargs)
        except Denied:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise Denied() from exc
    return run


@_operation
def check(ctx, path, *, output=False, discover=False):
    """Screen a candidate within an already authorized tree. See locate for grants."""
    path = _profile(Path(path))
    _inspect(path, ctx, output, discover)
    resolved = path.resolve()
    if resolved != path:
        _inspect(resolved, ctx, output, discover)


def _bases(ctx, roots):
    if roots is None:
        return ctx["roots"]
    result = [_profile(Path(p).absolute()) for p in roots]
    ctx.setdefault("binds", set()).update(result)
    if not result or not all(_permitted_root(p, ctx, configured=True) or p in ctx["external"] for p in result):
        raise Denied()
    return result


@_operation
def list_roots(ctx, inputs=None, outputs=None):
    """List the local directories available for this request. Refresh after mounting."""
    return dict(policy=VERSION, input_roots=list(map(str, _bases(ctx, inputs))),
                output_roots=list(map(str, _bases(ctx, outputs))),
                removable=[str(p) for p in ctx["external"] if p in _bases(ctx, inputs) + _bases(ctx, outputs)])


def _path(raw, base):
    if not raw or str(raw).startswith(("//", "\\\\")) or "\0" in str(raw):
        raise Denied()
    p = Path(raw)
    if p.drive and not p.is_absolute() or p.root and not p.is_absolute():
        raise Denied()
    if p.parts and p.parts[0] == "~":
        return Path.home().joinpath(*p.parts[1:])
    return _profile(base / p)


@_operation
def locate(ctx, raw, *, output=False, roots=None, glob=False, discover=False):
    """Return an authorized base and lexical relative path. Recheck expanded entries."""
    bases = _bases(ctx, roots)
    default = bases[0] if roots is not None else Path.home()
    override = ctx["output_root" if output else "input_root"]
    if override is not None:
        base = _path(override, default)
        if _select(base, bases) is None:
            raise Denied()
        check(base, output=output)
        if not base.is_dir() or base.resolve() != base:
            raise Denied()
        bases = [base]
        default = base
    path = _path(raw, default)
    base = _select(path, bases)
    if base is None:
        raise Denied()
    _safe_name(path)
    if glob and any(c in path.name for c in "*?"):
        path_to_check = path.parent
    else:
        path_to_check = path
    if any(c in str(path_to_check) for c in "*?"):
        raise Denied()
    check(path_to_check, output=output, discover=discover)
    if not path_to_check.resolve().is_relative_to(base):
        raise Denied()
    return base, path.relative_to(base)


def selection_options():
    """Return only the request settings for a snapshot, without runtime handles."""
    context = _request.get() or _FIELDS
    return {key: context[key] for key in _FIELDS}
