"""Turn a number of seconds into short text."""


def format_duration(seconds):
    """Return a duration as text, for example ``1m 5s`` or ``1h 2m 5s``."""
    if seconds > 3600:
        hours, rest = divmod(seconds, 3600)
        minutes, seconds = divmod(rest, 60)
        return "{}h {}m {}s".format(hours, minutes, seconds)
    minutes, seconds = divmod(seconds, 60)
    if minutes:
        return "{}m {}s".format(minutes, seconds)
    return "{}s".format(seconds)
