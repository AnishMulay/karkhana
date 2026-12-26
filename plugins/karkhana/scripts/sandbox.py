"""Confine verify.sh on macOS, because it runs code the agent wrote.

It may use the network to install dependencies, so the point is that there is
nothing worth sending: no credentials, no Keychain, no other files of yours.
"""

import os
import sys
from pathlib import Path

# Tools that are commonly installed in the home folder.
TOOLCHAINS = (
    ".local/bin", ".local/share/uv", ".local/share/mise", ".local/share/fnm", ".nvm", ".volta",
    ".asdf", ".pyenv", ".rbenv", ".cargo/bin", ".rustup", ".bun/bin", ".deno/bin", "go/bin",
)

PROFILE = """
(version 1)
(deny default)
(allow process-exec process-fork)
(allow process-info* (target same-sandbox))
(allow signal (target same-sandbox))
(allow sysctl-read)
(allow system-socket)
(allow pseudo-tty)
(allow ipc-posix-shm* ipc-posix-sem*)
(allow mach-lookup
  (global-name "com.apple.system.notification_center")
  (global-name "com.apple.system.opendirectoryd.libinfo")
  (global-name "com.apple.system.opendirectoryd.membership")
  (global-name "com.apple.system.logger")
  (global-name "com.apple.logd")
  (global-name "com.apple.bsd.dirhelper")
  (global-name "com.apple.trustd")
  (global-name "com.apple.trustd.agent")
  (global-name "com.apple.SystemConfiguration.configd")
  (global-name "com.apple.SystemConfiguration.DNSConfiguration")
  (global-name "com.apple.dnssd.service")
  (global-name "com.apple.FSEvents"))
; Headless Chromium cannot start without its own Mach services, so no project
; could have a browser test.
(allow mach-register mach-lookup (global-name-regex #"^org\\.chromium\\."))

(allow network*)
(deny network-outbound (remote unix-socket))
(allow network-outbound (literal "/private/var/run/mDNSResponder"))

(allow file-read*)
(deny file-read-data (subpath (param "HOME")))
(allow file-write* file-ioctl
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty") (literal "/dev/ptmx")
  (regex #"^/dev/ttys[0-9]+$") (regex #"^/dev/fd/"))
"""


def confine(command, env, readable, writable, home, tmp):
    """Return the command and environment to use in place of the ones given.

    Outside macOS both come back unchanged, apart from the temporary home.
    """
    env = {k: v for k, v in env.items() if k != "SSH_AUTH_SOCK"}
    env.update(HOME=str(home), TMPDIR=str(tmp))
    if sys.platform != "darwin":
        return command, env

    real_home = Path.home().resolve()
    readable = [Path(p) for p in readable] + [real_home / name for name in TOOLCHAINS]
    profile, options = [PROFILE], ["-D", "HOME={}".format(real_home)]

    def allow(rule, paths, prefix):
        for number, path in enumerate(paths):
            name = "{}{}".format(prefix, number)
            options.extend(["-D", "{}={}".format(name, os.path.realpath(str(path)))])
            profile.append('(allow {} (subpath (param "{}")))'.format(rule, name))

    writable = list(writable) + [home, tmp]
    # file-read-data by name: a rule for file-read* would not override the denial above.
    allow("file-read* file-read-data", readable, "READ")
    allow("file-read* file-read-data file-write* file-ioctl", writable, "WRITE")
    for number in range(len(writable)):
        profile.append('(allow network-outbound (subpath (param "WRITE{}")))'.format(number))
    return ["/usr/bin/sandbox-exec", "-p", "\n".join(profile)] + options + command, env
