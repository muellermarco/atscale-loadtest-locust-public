"""TLS settings shared by every HTTPS and TLS client of the load test.

Purpose
    One trust rule for all clients, so that `loadtest check` passes only when
    the Locust users will also trust the AtScale certificate:
      1. the operating system's trust store (on Windows the certificate
         store, so a company root CA that Windows trusts works as is);
      2. the certifi bundle, when certifi is installed (it is in .venv);
      3. CA_BUNDLE from config/.env, a PEM file with more CA certificates.
    The sources add up: CA_BUNDLE adds to the system store and certifi, it
    does not replace them.

Inputs
    CA_BUNDLE (optional, environment or config/.env).

Outputs
    ssl.SSLContext objects. CaBundleError when CA_BUNDLE cannot be loaded.

Run
    Imported by the pipeline scripts, lt_check.py, pgwire.py and locustfile.py.
"""
from __future__ import annotations

import os
import ssl
import sys
from typing import Callable

INSECURE_WARNING = "WARNING: TLS certificate verification is disabled (--insecure)."


class CaBundleError(Exception):
    """CA_BUNDLE is set but is not a readable PEM file of CA certificates."""


def extra_cafiles() -> list[str]:
    """certifi (when installed) and CA_BUNDLE (when set), in that order."""
    files = []
    try:
        import certifi
        files.append(certifi.where())
    except ImportError:
        pass  # system python without certifi: the system store and CA_BUNDLE still apply
    bundle = os.environ.get("CA_BUNDLE", "").strip()
    if bundle:
        files.append(bundle)
    return files


def context(insecure: bool = False,
            factory: Callable[[], ssl.SSLContext] = ssl.create_default_context) -> ssl.SSLContext:
    """A client context with the trust rule above. factory: ssl's or gevent.ssl's create_default_context.
    insecure: no certificate checks at all (self-signed demo instances only)."""
    ctx = factory()  # loads the operating system's trust store
    if insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    bundle = os.environ.get("CA_BUNDLE", "").strip()
    for cafile in extra_cafiles():
        try:
            ctx.load_verify_locations(cafile=cafile)
        except (OSError, ssl.SSLError) as exc:
            if cafile == bundle:
                raise CaBundleError(f"CA_BUNDLE={bundle} cannot be loaded: {exc}") from exc
            raise
    return ctx


def insecure_context(insecure: bool) -> ssl.SSLContext:
    """context(), printing the warning when checks are off."""
    if insecure:
        print(INSECURE_WARNING, file=sys.stderr)
    return context(insecure)


def describe() -> str:
    """Which trust sources apply, for `loadtest check`."""
    sources = ["system store"]
    try:
        import certifi  # noqa: F401
        sources.append("certifi")
    except ImportError:
        pass
    bundle = os.environ.get("CA_BUNDLE", "").strip()
    if bundle:
        sources.append(f"CA_BUNDLE {bundle}")
    return " + ".join(sources)
