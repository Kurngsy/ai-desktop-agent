"""Small wall-clock helpers shared by resident background monitors."""

import time


def now_ms():
    return int(time.time() * 1000)
