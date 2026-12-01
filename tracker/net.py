"""urlopen with the certifi CA bundle (python.org builds on macOS ship without system certificates)."""
import ssl
import urllib.request

import certifi

_CTX = ssl.create_default_context(cafile=certifi.where())


def urlopen(req, timeout: int = 60):
    return urllib.request.urlopen(req, timeout=timeout, context=_CTX)
