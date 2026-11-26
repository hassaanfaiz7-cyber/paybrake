"""PAYBRAKE_* settings from the environment, still accepting the old AGENTGUARD_* names (one warning each).

Standard library only: the lightweight client imports this too.
"""
import os
import warnings

_warned: set[str] = set()


def env(name: str, default: str | None = None) -> str | None:
    """Value of PAYBRAKE_<name>, else the old AGENTGUARD_<name> (with a one-time warning), else default.

    An empty value counts as unset, so `NAME=` in .env means "use the default".
    """
    value = os.environ.get(f"PAYBRAKE_{name}")
    if value:
        return value
    old = os.environ.get(f"AGENTGUARD_{name}")
    if old:
        if name not in _warned:
            _warned.add(name)
            warnings.warn(f"AGENTGUARD_{name} is deprecated; rename it to PAYBRAKE_{name}.",
                          DeprecationWarning, stacklevel=2)
            print(f"[PAYBRAKE] warning: AGENTGUARD_{name} is deprecated; rename it to PAYBRAKE_{name}.")
        return old
    return default
