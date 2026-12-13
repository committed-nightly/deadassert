"""Say which of your CI assertions pass whether or not the thing they name is true."""

from importlib.metadata import PackageNotFoundError, version

try:
    # Whatever the installed distribution says, which hatch-vcs took from the
    # git tag at build time (logbook#114). Not a literal: a literal is what
    # said 0.1.0 through five releases.
    __version__ = version("deadassert")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0+unknown"
