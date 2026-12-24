"""Live vault source authorization against privacy and index exclusions."""
from pathlib import Path
from vesper.util import _safe_regular_file

def source_filter(vault: Path, state: Path | None, *, index_walk_skips=()):
    """Authorize live evidence against privacy and index exclusions, accounting for any supplied scan skips."""
    from vesper.core_text import sensitive_source
    from vesper.index import dir_key, exclusions, root_keys
    from vesper.triage import _scan_allowed

    # Resolve the trusted root once, leaving each candidate component for lstat.
    vault = Path(vault).resolve()
    keys, report = exclusions(state, vault) if state is not None else (frozenset(), None)
    rkeys = root_keys(report)
    if report and report.get('error'):
        raise ValueError('Could not read folder privacy settings.')

    def allowed(source, *, reference=False):
        relative = Path(source)
        if not relative.parts or relative.is_absolute() or relative.drive:
            return False
        if any(part.startswith('.') for part in relative.parts) or sensitive_source(source):
            return False
        # A receipt used as evidence can describe other withheld sources.
        # Its own public header alone cannot authorize a second-hand claim.
        if reference and dir_key(relative.parts[0]) == 'receipts':
            return False
        path = vault / relative
        return _safe_regular_file(path, vault) and _scan_allowed(
            path, vault, keys, index_walk_skips=index_walk_skips, root_excluded=rkeys)

    return allowed

