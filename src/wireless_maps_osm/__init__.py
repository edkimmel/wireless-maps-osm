"""Builds the OpenStreetMap (ODbL) layers of an offline city map package."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("wireless-maps-osm")
except PackageNotFoundError:  # running from a source checkout without installing
    __version__ = "0.0.0+unknown"

REPO_URL = "https://github.com/edkimmel/wireless-maps-osm"
ATTRIBUTION = "© OpenStreetMap contributors"
DATA_LICENSE = "ODbL-1.0"
