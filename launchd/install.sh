#!/bin/bash
# Registers dispatch.py as a LaunchAgent: it starts at login and launchd starts it again whenever it exits.
#
# usage: launchd/install.sh [config.toml]
#
# Run it from a shell where `gh auth token` works: the agent's PATH and GH_CONFIG_DIR are built from this shell.
set -euo pipefail

LABEL="local.github-runner-spawner"
repo_dir=$(cd "$(dirname "$0")/.." && pwd)
plist="$HOME/Library/LaunchAgents/$LABEL.plist"
log_dir="$HOME/Library/Logs/github-runner-spawner"
domain="gui/$(id -u)"

die() {
    echo "Error: $*" >&2
    exit 1
}

[ "$(uname -s)" = Darwin ] || die "launchd is macOS only"
config_arg=${1:-$repo_dir/config.toml}
[ -f "$config_arg" ] || die "$config_arg not found"
config="$(cd "$(dirname "$config_arg")" && pwd)/$(basename "$config_arg")"
# Replacing a running agent would stop it, and with it any job its runners are running
if launchctl print "$domain/$LABEL" >/dev/null 2>&1; then
    die "$LABEL is already loaded. Run launchd/uninstall.sh first"
fi

if uv=$(command -v uv); then
    program=("$uv" run --script "$repo_dir/dispatch.py" --config "$config")
elif python=$(command -v python3) && "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    program=("$python" "$repo_dir/dispatch.py" --config "$config")
else
    die "uv or Python 3.11+ is required"
fi

# launchd starts agents with a bare PATH; jobs on a host pool inherit this one too
path=""
add_path() {
    [ -d "$1" ] || return 0
    case ":$path:" in *":$1:"*) return 0 ;; esac
    path="${path:+$path:}$1"
}
for tool in uv gh docker; do
    if found=$(command -v "$tool"); then
        add_path "$(dirname "$found")"
    fi
done
for dir in /opt/homebrew/bin "/etc/profiles/per-user/$USER/bin" /run/current-system/sw/bin \
    /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do
    add_path "$dir"
done

# The agent does not get GH_TOKEN or GITHUB_TOKEN, so check gh with only the variables this script gives the agent
gh_config_dir=${GH_CONFIG_DIR:-${XDG_CONFIG_HOME:+$XDG_CONFIG_HOME/gh}}
agent_env=(HOME="$HOME" USER="$USER" PATH="$path")
if [ -n "$gh_config_dir" ]; then
    agent_env+=(GH_CONFIG_DIR="$gh_config_dir")
fi
env -i "${agent_env[@]}" gh auth token >/dev/null 2>&1 ||
    die "gh auth token fails in the agent's environment (${agent_env[*]}). Run: gh auth login"

mkdir -p "$log_dir" "$(dirname "$plist")"
tmp=$(mktemp "$plist.XXXXXX")
trap 'rm -f "$tmp"' EXIT
plutil -create xml1 "$tmp"
plutil -insert Label -string "$LABEL" "$tmp"
plutil -insert ProgramArguments -array "$tmp"
for arg in "${program[@]}"; do
    plutil -insert ProgramArguments -string "$arg" -append "$tmp"
done
plutil -insert WorkingDirectory -string "$repo_dir" "$tmp"
plutil -insert EnvironmentVariables -dictionary "$tmp"
plutil -insert EnvironmentVariables.PATH -string "$path" "$tmp"
if [ -n "$gh_config_dir" ]; then
    plutil -insert EnvironmentVariables.GH_CONFIG_DIR -string "$gh_config_dir" "$tmp"
fi
plutil -insert RunAtLoad -bool true "$tmp"
plutil -insert KeepAlive -bool true "$tmp"
plutil -insert ThrottleInterval -integer 30 "$tmp"
# SIGTERM makes the dispatcher drain: running jobs get this long to finish before launchd sends SIGKILL
plutil -insert ExitTimeOut -integer 3600 "$tmp"
plutil -insert StandardOutPath -string "$log_dir/dispatch.log" "$tmp"
plutil -insert StandardErrorPath -string "$log_dir/dispatch.log" "$tmp"
plutil -lint "$tmp" >/dev/null
mv "$tmp" "$plist"
trap - EXIT

# A plist left in LaunchAgents would still be loaded at the next login
if ! launchctl bootstrap "$domain" "$plist"; then
    rm -f "$plist"
    die "launchctl bootstrap failed"
fi
echo "Loaded $LABEL"
echo "  config: $config"
echo "  log:    $log_dir/dispatch.log"
