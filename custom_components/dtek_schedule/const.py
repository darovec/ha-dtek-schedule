"""Constants for DTEK Schedule."""

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "dtek_schedule"
KYIV = ZoneInfo("Europe/Kyiv")
UPDATE_INTERVAL = timedelta(minutes=30)
BINDING_INTERVAL = 3600
