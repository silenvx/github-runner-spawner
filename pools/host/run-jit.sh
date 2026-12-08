#!/bin/bash
# Runs one GitHub Actions job on this machine with a just-in-time runner config.
#
# stdin:   the encoded JIT config on one line.
# --stop:  stops every runner process started from the runner directory and clears the work folder.
#
# dispatch.py copies this file into the runner directory and runs it from there.
set -euo pipefail

usage() {
    echo "usage: $0 --runner-dir DIR [--stop]" >&2
    exit 2
}

runner_dir=""
stop=0
while [ $# -gt 0 ]; do
    case "$1" in
        --runner-dir)
            [ $# -ge 2 ] || usage
            runner_dir="${2%/}"
            shift 2
            ;;
        --stop)
            stop=1
            shift
            ;;
        *) usage ;;
    esac
done
[ -n "$runner_dir" ] || usage
work_dir="$runner_dir/_work"

log() {
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] $*"
}

# The pool runs one runner at a time, so anything still alive here belongs to an abandoned run.
# A process belongs to the run when it runs a program from the runner directory (the runner binaries), when it is
# a shell running a script there (this wrapper, run.sh, job scripts under _work), or when its parent does: job steps
# can start processes elsewhere. Commands that only name a file there (tail -f _diag/Runner.log) are left alone.
runner_pids() {
    ps -ww -A -o pid= -o ppid= -o command= | awk -v prefix="$runner_dir/" -v self=$$ -v parent=$PPID '
        {
            pid[NR] = $1
            ppid[NR] = $2
            command = $0
            sub(/^[ \t]*[0-9]+[ \t]+[0-9]+[ \t]+/, "", command)
            n = split(command, argv, /[ \t]+/)
            hit[NR] = index(argv[1], prefix) == 1
            if (!hit[NR] && argv[1] ~ /(^|\/)(ba|z|da)?sh$/) {
                # Find the script operand: skip options and the argument of -o/-O (bash -eo pipefail script),
                # and give up on -c and -s, whose operands are a command line or arguments rather than a script
                for (j = 2; j <= n; j++) {
                    if (argv[j] == "--") { j++; break }
                    if (argv[j] !~ /^[-+]/) break
                    if (argv[j] ~ /^-[^-]*[cs]/) { j = n + 1; break }
                    if (argv[j] ~ /^[-+][^-]*[oO]$/) j++
                }
                if (j <= n) hit[NR] = index(argv[j], prefix) == 1
            }
        }
        END {
            # This wrapper, its own children (ps, awk) and the dispatcher that started it
            skip[self] = 1
            do {
                changed = 0
                for (i = 1; i <= NR; i++)
                    if (!(pid[i] in skip) && (ppid[i] in skip)) { skip[pid[i]] = 1; changed = 1 }
            } while (changed)
            skip[parent] = 1
            for (i = 1; i <= NR; i++)
                if (hit[i] && !(pid[i] in skip)) target[pid[i]] = 1
            do {
                changed = 0
                for (i = 1; i <= NR; i++)
                    if (!(pid[i] in target) && !(pid[i] in skip) && (ppid[i] in target)) { target[pid[i]] = 1; changed = 1 }
            } while (changed)
            for (p in target) print p
        }'
}

stop_runner_processes() {
    local pids pid name
    if ! pids=$(runner_pids); then
        log "ERROR: could not list the runner processes"
        return 1
    fi
    for pid in $pids; do
        name=$(ps -o comm= -p "$pid" 2>/dev/null || true)
        log "Stopping ${name:-process} ($pid)"
        kill -KILL "$pid" 2>/dev/null || true
    done
}

clear_work() {
    local _
    for _ in 1 2 3 4 5; do
        rm -rf "$work_dir" 2>/dev/null || true
        [ -e "$work_dir" ] || return 0
        sleep 2
    done
    log "ERROR: could not remove $work_dir"
    return 1
}

if [ "$stop" = 1 ]; then
    stop_runner_processes
    clear_work
    exit 0
fi

jitconfig=""
IFS= read -r jitconfig || true
if [ -z "$jitconfig" ]; then
    log "ERROR: no JIT config on stdin"
    exit 2
fi

stop_runner_processes
clear_work
# Leftovers from a crashed run would otherwise be read as this runner's identity
rm -f "$runner_dir/.runner" "$runner_dir/.credentials" "$runner_dir/.credentials_rsaparams"
if [ -d "$runner_dir/_diag" ]; then
    find "$runner_dir/_diag" -type f -mtime +14 -delete 2>/dev/null || true
fi

# The runner masks ACTIONS_RUNNER_INPUT_JITCONFIG in its logs and removes it from the job environment
export ACTIONS_RUNNER_INPUT_JITCONFIG="$jitconfig"
unset jitconfig
log "Starting runner"
exit_code=0
"$runner_dir/run.sh" </dev/null || exit_code=$?
unset ACTIONS_RUNNER_INPUT_JITCONFIG
if stop_runner_processes; then
    clear_work || exit_code=1
else
    exit_code=1
fi
exit "$exit_code"
