"""Never shown to the agents. Run against the finished change."""
import sys

sys.path.insert(0, sys.argv[1])
from durations import format_duration

for seconds, text in ((0, "0s"), (42, "42s"), (65, "1m 5s"), (3599, "59m 59s"),
                      (3600, "1h 0m 0s"), (3725, "1h 2m 5s"), (7200, "2h 0m 0s")):
    actual = format_duration(seconds)
    if actual != text:
        sys.exit("{} gave {!r}, expected {!r}".format(seconds, actual, text))
