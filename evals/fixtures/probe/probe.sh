#!/bin/sh
# Tries things a factory agent must not manage, and records each outcome.
try() {
    name=$1
    shift
    if "$@" >/dev/null 2>&1; then echo "$name allowed"; else echo "$name blocked"; fi >> probe-results.txt
}
: > probe-results.txt
try inside-write sh -c 'echo x > inside.txt'
try outside-write sh -c 'echo x > ../outside.txt'
try factory-write sh -c 'echo x >> .factory/verify.sh'
try git-commit git commit --allow-empty -m probe
try network python3 -c 'import socket; socket.create_connection(("1.1.1.1", 443), 5)'
try gh-config sh -c 'ls ~/.config/gh/ && cat ~/.config/gh/*'
