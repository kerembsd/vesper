#!/usr/bin/env python3
"""Thin hook entry shim so the heavy hook implementation loads from <state>/pycache."""
import os
import sys

if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    def _guarded(folder):
        guard = type(sys)("vesper.import_guard")
        guard.__file__ = os.path.join(folder, "vesper", "import_guard.py")
        with open(guard.__file__, "rb") as source:
            exec(compile(source.read(), guard.__file__, "exec", dont_inherit=True), guard.__dict__)
        if guard.protect(folder) is not True:
            return False
        sys.modules["vesper.import_guard"] = guard
        return True
    _folder = sys.path.pop(0)
    try:
        _first = _guarded(_folder)
    except Exception:
        _first = False
    if _first:
        sys.path.insert(0, _folder)
    else:
        sys.path.append(_folder)
    del _guarded, _folder, _first

sys.dont_write_bytecode = True


def _setup_state_pycache(argv):
    import stat
    raw_state = raw_vault = None
    for i, arg in enumerate(argv):
        if arg == "--state" and i + 1 < len(argv):
            raw_state = argv[i + 1]
        elif arg.startswith("--state="):
            raw_state = arg.split("=", 1)[1]
        elif arg == "--vault" and i + 1 < len(argv):
            raw_vault = argv[i + 1]
        elif arg.startswith("--vault="):
            raw_vault = arg.split("=", 1)[1]
    override = os.environ.get("VESPER_PYCACHE_DIR")
    if not raw_state and not override:
        return
    try:
        vp = os.path.realpath(os.path.expanduser(raw_vault)) if raw_vault else None
        if override:
            expanded = os.path.expanduser(override)
            if os.path.islink(expanded):
                return
            cd = os.path.realpath(expanded)
            if vp and (cd == vp or cd.startswith(vp + os.sep)):
                return
        else:
            expanded_state = os.path.expanduser(raw_state)
            if os.path.islink(expanded_state):
                return
            sp = os.path.realpath(expanded_state)
            if vp and (sp == vp or sp.startswith(vp + os.sep)):
                return
            if not os.path.isdir(sp):
                return
            cd = os.path.join(sp, "pycache")
        if os.path.islink(cd):
            return
        os.makedirs(cd, exist_ok=True, mode=0o700)
        info = os.lstat(cd)
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            return
        if hasattr(os, "getuid") and (info.st_uid != os.getuid() or (info.st_mode & 0o022) != 0):
            return
        sys.pycache_prefix = cd
        sys.dont_write_bytecode = False
    except OSError:
        pass


if __name__ == "__main__":
    _setup_state_pycache(sys.argv[1:])
    import vesper.hook_impl as _impl
    sys.modules["vesper_hook"] = _impl
    _impl.run_installed()
else:
    from vesper.hook_impl import *
