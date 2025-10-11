"""
Rembayung takeaway booking runner.

This reuses the working booking engine in `rembayung.py` and switches the
service mode to takeaway without changing the existing DINE IN runner.
"""

import config


# Override the service mode before importing the shared booking engine.
config.REMBAYUNG_SERVICE_MODE = "takeaway"

import rembayung


if __name__ == "__main__":
    rembayung.main()
