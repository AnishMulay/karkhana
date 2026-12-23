"""Turn a number of seconds into short text."""


def format_duration(seconds):
    """Return a duration as text, for example ``1m 5s``."""
    minutes, seconds = divmod(seconds, 60)
    if minutes:
        return "{}m {}s".format(minutes, seconds)
    return "{}s".format(seconds)
