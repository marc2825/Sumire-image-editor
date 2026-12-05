"""Sumīre: local image finishing. No telemetry; the network is used only when the user presses
「更新を確認」 or 「ダウンロードして更新」 (update_net.py)."""

# Shown to people (the app, the readmes, the Windows version resource and the ZIP name).
# From 1.1.0 it is the same as the package version in pyproject.toml; 1.00.0 was
# shown with two digits in the middle (PEP 440: 1.0.0).
DISPLAY_VERSION = "1.8.0"
__version__ = "1.8.0"

# The format of the settings and records this version reads and writes. Raised only when an older
# version could no longer use them safely; going back to a version with a lower number is refused
# (update_service.previous). Additions that older versions ignore do not raise it.
DATA_FORMAT = 1
