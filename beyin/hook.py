#!/usr/bin/env python3
"""Thin hook entry shim so the heavy hook implementation loads from <state>/pycache."""
import os
import sys

if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    def _guarded(folder):
        guard = type(sys)("beyin_v3_import_guard")
        guard.__file__ = os.path.join(folder, "beyin_v3_import_guard.py")
        with open(guard.__file__, "rb") as source:
            exec(compile(source.read(), guard.__file__, "exec", dont_inherit=True), guard.__dict__)
        if guard.protect(folder) is not True:
            return False
        sys.modules["beyin_v3_import_guard"] = guard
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
    if not raw_state:
        return
    try:
        sp = os.path.realpath(os.path.expanduser(raw_state))
        if raw_vault:
            vp = os.path.realpath(os.path.expanduser(raw_vault))
            if sp == vp or sp.startswith(vp + os.sep):
                return
        if os.path.islink(raw_state) or not os.path.isdir(sp):
            return
        cd = os.path.join(sp, "pycache")
        if os.path.islink(cd):
            return
        os.makedirs(cd, exist_ok=True)
        sys.pycache_prefix = cd
        sys.dont_write_bytecode = False
    except OSError:
        pass


if __name__ == "__main__":
    _setup_state_pycache(sys.argv[1:])
    import beyin.hook_impl as _impl
    sys.modules["beyin_v3_hook"] = _impl
    _impl.run_installed()
else:
    from beyin.hook_impl import *
