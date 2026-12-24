"""The two managed releases and the two independently maintained integrations."""

import re


CORE = "astrbot_plugin_sovereign"
VISUAL = "astrbot_plugin_visual_media"
SERIES_PLUGINS = (CORE, VISUAL)
EXTERNAL_PLUGINS = ("astrbot_plugin_fish_heart", "astrbot_plugin_livingmemory")
INTEGRATIONS = SERIES_PLUGINS + EXTERNAL_PLUGINS


# Also match renamed backups and journal sidecars on case-sensitive build hosts.
_STORE_FILE = re.compile(r"[.](?:db|sqlite3?|db3)(?:$|[-._~])", re.I)


def is_store_file(filename: str) -> bool:
    return bool(_STORE_FILE.search(filename))
