"""Turn a number of seconds into short text."""


def format_duration(seconds):
    """Return a duration as text, for example ``1m 5s`` or ``1h 2m 5s``."""
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return "{}h {}m {}s".format(hours, minutes, seconds)
    if minutes:
        return "{}m {}s".format(minutes, seconds)
    return "{}s".format(seconds)
