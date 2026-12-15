#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT_DIR/script/phonecam.sh"
TMP_DIR="$(mktemp -d)"
trap 'jobs -pr | xargs -r kill 2>/dev/null || true; [ ! -s "$HOME/tray.pid" ] || kill "$(cat "$HOME/tray.pid")" 2>/dev/null || true; rm -rf "$TMP_DIR"' EXIT
export HOME="$TMP_DIR/home" XDG_RUNTIME_DIR="$TMP_DIR/run" SCRIPT
mkdir -p "$HOME" "$XDG_RUNTIME_DIR"
unset DISPLAY WAYLAND_DISPLAY
export LC_ALL=C   # the agents and children started below speak English whatever the desktop language is

# shellcheck source=../script/phonecam.sh
source "$SCRIPT"
CURRENT_LANG=en
mkdir -p "$RUN_DIR"

pass=0
fail=0
ok(){ pass=$((pass+1)); printf 'ok - %s\n' "$1"; }
bad(){ fail=$((fail+1)); printf 'not ok - %s\n' "$1" >&2; }
check(){ local label="$1"; shift; if "$@"; then ok "$label"; else bad "$label"; fi; }
check_eq(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', expected '$3')"; fi; }
gone(){ ! kill -0 "$1" 2>/dev/null; }
comm_is(){ [ "$(cat "/proc/$1/comm" 2>/dev/null)" = "$2" ]; }
# Gone, or a zombie nobody has reaped: kill -0 still succeeds on one, and a process orphaned where PID 1 does not reap stays one.
exited(){ local state; state="$(sed -n 's/^[0-9]* (.*) \(.\) .*/\1/p' "/proc/$1/stat" 2>/dev/null)"; [ -z "$state" ] || [ "$state" = Z ]; }
# Waits up to ~5 s (POLL_TRIES x 0.1 s) for "$@" and always returns 0: the check that follows judges, so a failed start or stop never hangs.
poll(){ local _i; for _i in $(seq 1 "${POLL_TRIES:-50}"); do if "$@"; then break; fi; /bin/sleep 0.1; done; }
# Run code in a fresh shell that has sourced the script; $2.. are its positional args.
# CHILD_SCRIPT swaps in a mutated copy of the script.
in_child(){ local code="$1"; shift; bash -c 'source "${CHILD_SCRIPT:-$SCRIPT}"; CURRENT_LANG=en; '"$code" _ "$@"; }

# ---------- agent_claim ----------------------------------------------------------
rm -f "$PID_AGENT"
rc=0; agent_claim || rc=$?
check_eq 'agent_claim succeeds when no agent is running' "$rc" 0
check_eq 'agent_claim records the calling shell as the agent' "$(pidfile_pid "$PID_AGENT")" "$BASHPID"

check 'agent_claim leaves no lock held afterwards' bash -c 'exec 5>>"$1" && flock -n 5' _ "$RUN_DIR/agent.lock"

rc=0; agent_claim || rc=$?
check_eq 'agent_claim lets the current owner claim again' "$rc" 0

/bin/sleep 300 & live=$!
write_pidfile "$PID_AGENT" "$live"
rc=0; agent_claim || rc=$?
check_eq 'agent_claim refuses while another agent is alive' "$rc" 2
check_eq 'agent_claim keeps the live agent recorded' "$(pidfile_pid "$PID_AGENT")" "$live"

printf '%s 1\n' "$live" > "$PID_AGENT"
rc=0; agent_claim || rc=$?
check_eq 'agent_claim ignores a pidfile whose start time differs' "$rc" 0

/bin/sleep 300 & dead=$!
write_pidfile "$PID_AGENT" "$dead"
kill "$dead"; wait "$dead" 2>/dev/null || true
rc=0; agent_claim || rc=$?
check_eq 'agent_claim replaces the pidfile of a dead agent' "$rc" 0
check_eq 'agent_claim records itself over the dead agent' "$(pidfile_pid "$PID_AGENT")" "$BASHPID"

# Six real processes race for the slot; the winner stays alive so the others must lose.
rm -f "$PID_AGENT"
racers=()
for i in 1 2 3 4 5 6; do
    in_child 'rc=0; agent_claim || rc=$?; printf "%s\n" "$rc" > "$1"; /bin/sleep 2' "$TMP_DIR/race.$i" &
    racers+=("$!")
done
for pid in "${racers[@]}"; do wait "$pid"; done
check_eq 'concurrent claims produce exactly one winner' "$(cat "$TMP_DIR"/race.* | grep -c '^0$')" 1
check_eq 'concurrent claims make every loser report exit 2' "$(cat "$TMP_DIR"/race.* | grep -c '^2$')" 5

# ---------- run_agent ----------------------------------------------------------
STUBS='agent_tray_icon(){ echo TRAY; }; agent_watcher_loop(){ printf "LOOP %s %s\n" "$BASHPID" "$(pidfile_pid "$PID_AGENT")"; }; '
write_pidfile "$PID_AGENT" "$live"
out="$(in_child "$STUBS"'run_agent; echo "rc=$?"')"
check 'run_agent announces that another agent is running' grep -Fq "$(t AGENT_ALREADY)" <<<"$out"
check 'run_agent returns 0 so systemd does not restart-loop' grep -Fxq 'rc=0' <<<"$out"
check 'run_agent starts neither tray nor watcher when refused' bash -c '! grep -Eq "^(TRAY|LOOP)" <<<"$1"' _ "$out"
check_eq 'run_agent leaves the live agent recorded when refused' "$(pidfile_pid "$PID_AGENT")" "$live"

rm -f "$PID_AGENT"
out="$(in_child "$STUBS"'run_agent; echo "rc=$?"')"
check 'run_agent starts tray and watcher when it owns the slot' bash -c 'grep -Fxq TRAY <<<"$1" && grep -Eq "^LOOP [0-9]+ [0-9]+$" <<<"$1"' _ "$out"
read -r _ loop_pid recorded <<<"$(grep '^LOOP ' <<<"$out")"
check_eq 'run_agent registers its own pid before the watcher loop' "$recorded" "$loop_pid"
check 'run_agent removes its pidfile on exit' test ! -e "$PID_AGENT"

# ---------- agent_cleanup / agent_tray_stop --------------------------------------
write_pidfile "$PID_AGENT" "$live"
in_child 'agent_cleanup'
check_eq 'agent_cleanup keeps a pidfile owned by another agent' "$(pidfile_pid "$PID_AGENT")" "$live"
in_child 'write_pidfile "$PID_AGENT" "$BASHPID"; agent_cleanup'
check 'agent_cleanup removes the pidfile it owns' test ! -e "$PID_AGENT"
check_eq 'agent_nap forgets its pause once it is over' "$(in_child 'agent_nap 0.1; printf "[%s]" "$AGENT_NAP_PID"')" '[]'
/bin/sleep 300 & pause=$!
in_child 'AGENT_NAP_PID=$1; agent_cleanup' "$pause"
poll exited "$pause"
check 'agent_cleanup takes the pause in progress down' exited "$pause"
kill -9 "$pause" 2>/dev/null || true; wait "$pause" 2>/dev/null || true

/bin/sleep 300 & TRAY_PID=$!
tray=$TRAY_PID
poll comm_is "$tray" sleep   # a signal that lands before the exec is lost
agent_tray_stop
poll gone "$tray"
check 'agent_tray_stop terminates the tray process' gone "$tray"
kill -9 "$tray" 2>/dev/null || true; wait "$tray" 2>/dev/null || true
check_eq 'agent_tray_stop clears TRAY_PID' "$TRAY_PID" ''
TRAY_PID=''; check 'agent_tray_stop accepts an empty TRAY_PID' agent_tray_stop
TRAY_PID=2147483; check 'agent_tray_stop accepts a pid that no longer exists' agent_tray_stop; TRAY_PID=''

# ---------- agent_stop -----------------------------------------------------------
systemctl(){ printf '%s\n' "$*" >> "$TMP_DIR/systemctl.log"; return "${SYSTEMCTL_RC:-0}"; }
bash -c 'while :; do /bin/sleep 0.1; done' & outside=$!
write_pidfile "$PID_AGENT" "$outside"
t0=$SECONDS
rc=0; SYSTEMCTL_RC=0 agent_stop || rc=$?
stop_secs=$((SECONDS - t0))
poll gone "$outside"
check 'agent_stop stops an agent running outside systemd when systemctl succeeds' gone "$outside"
kill -9 "$outside" 2>/dev/null || true; wait "$outside" 2>/dev/null || true
# the stopped fake agent never removes its pidfile: the wait for the slot to free must not run to its 12 s bound
check 'agent_stop does not wait out its bound when the stopped agent leaves a stale pidfile' test "$stop_secs" -lt 6
check 'agent_stop asks systemd to stop the user service' grep -Fxq -- '--user stop phonecam-agent.service' "$TMP_DIR/systemctl.log"

# an agent whose parent never reaps it stays a zombie once killed; the slot is free all the same (as agent_claim sees it)
python3 -c 'import os, time
pid = os.fork()
if pid == 0:
    os.execvp("bash", ["bash", "-c", "while :; do /bin/sleep 0.1; done"])
print(pid, flush=True)
time.sleep(60)' > "$TMP_DIR/zombie.pid" & zparent=$!
poll test -s "$TMP_DIR/zombie.pid"
zombie=$(cat "$TMP_DIR/zombie.pid")
write_pidfile "$PID_AGENT" "$zombie"
t0=$SECONDS
rc=0; SYSTEMCTL_RC=0 agent_stop || rc=$?
stop_secs=$((SECONDS - t0))
kill "$zparent" 2>/dev/null || true
wait "$zparent" 2>/dev/null || true
check 'agent_stop does not wait out its bound for a stopped agent left as a zombie' test "$stop_secs" -lt 6

bash -c 'while :; do /bin/sleep 0.1; done' & outside=$!
write_pidfile "$PID_AGENT" "$outside"
rc=0; SYSTEMCTL_RC=5 agent_stop || rc=$?
poll gone "$outside"
check 'agent_stop stops the agent itself when systemctl fails' gone "$outside"
check_eq 'agent_stop reports success after stopping the agent itself' "$rc" 0
kill -9 "$outside" 2>/dev/null || true; wait "$outside" 2>/dev/null || true

rm -f "$PID_AGENT"
rc=0; SYSTEMCTL_RC=5 agent_stop || rc=$?
check_eq 'agent_stop passes systemctl failure through when no agent is alive' "$rc" 5
rc=0; SYSTEMCTL_RC=0 agent_stop || rc=$?
check_eq 'agent_stop succeeds quietly when nothing is running' "$rc" 0

# ---------- pidfile_matches_script: comm depends on how the script was launched ----
# Executing a "#!/bin/bash" script directly gives comm = script name, not "bash".
SELF_SAVE="$SELF_PATH"
for name in phonecam-dev.sh phonecam-a-very-long-name.sh; do
    fake="$TMP_DIR/$name"
    printf '#!/bin/bash\nwhile :; do /bin/sleep 0.2; done\n' > "$fake"; chmod +x "$fake"
    "$fake" & fpid=$!
    poll comm_is "$fpid" "${name:0:15}"
    SELF_PATH="$fake"
    write_pidfile "$TMP_DIR/fake.pid" "$fpid"
    check "matching on comm bash alone misses a directly executed $name" in_child '! pidfile_matches_process "$1" bash' "$TMP_DIR/fake.pid"
    check "pidfile_matches_script recognises a directly executed $name" pidfile_matches_script "$TMP_DIR/fake.pid"
    SELF_PATH="$SELF_SAVE"
    kill "$fpid" 2>/dev/null || true
    wait "$fpid" 2>/dev/null || true
done
/bin/sleep 300 & other=$!
write_pidfile "$TMP_DIR/other.pid" "$other"
check 'pidfile_matches_script rejects an unrelated live process' in_child '! pidfile_matches_script "$1"' "$TMP_DIR/other.pid"
kill "$other" 2>/dev/null || true
wait "$other" 2>/dev/null || true
write_pidfile "$TMP_DIR/self.pid" "$BASHPID"
check 'pidfile_matches_script accepts a bash interpreter process' pidfile_matches_script "$TMP_DIR/self.pid"

# ---------- End to end: real agents, no stubbed kill ------------------------------
mkdir -p "$TMP_DIR/bin"
printf '#!/bin/sh\nexit 0\n' > "$TMP_DIR/bin/adb"; chmod +x "$TMP_DIR/bin/adb"
# Stand-in for the yad tray icon (a real one would appear in the panel of whoever runs the suite): records its PID and arguments (one line per drawing), stays up like a tray.
printf '#!/bin/sh\necho $$ > "$HOME/tray.pid"\nprintf "%%s %%s\\n" "$$" "$*" >> "$HOME/tray.args"\nexec /bin/sleep 60\n' > "$TMP_DIR/bin/yad"; chmod +x "$TMP_DIR/bin/yad"
export PATH="$TMP_DIR/bin:$PATH"
agent_ready(){ local i; for i in $(seq 1 50); do pidfile_matches_process "$PID_AGENT" && return 0; /bin/sleep 0.1; done; return 1; }
direct_copy="$TMP_DIR/phonecam-e2e.sh"
{ printf '#!/bin/bash\n'; tail -n +2 "$SCRIPT"; } > "$direct_copy"; chmod +x "$direct_copy"
rm -f "$PID_AGENT"
for launch in interpreter direct; do
    if [ "$launch" = direct ]; then
        "$direct_copy" agent > "$TMP_DIR/e2e.$launch.out" 2>&1 & agent=$!
        SELF_PATH="$direct_copy"
    else
        bash "$SCRIPT" agent > "$TMP_DIR/e2e.$launch.out" 2>&1 & agent=$!
    fi
    rm -f "$HOME/tray.pid"
    check "a real agent started by $launch registers itself" agent_ready
    poll test -s "$HOME/tray.pid"
    check "the agent started by $launch has put its tray icon up" test -s "$HOME/tray.pid"
    tray="$(cat "$HOME/tray.pid" 2>/dev/null || echo 0)"
    check_eq "the agent registered by $launch is the launched process" "$(pidfile_pid "$PID_AGENT")" "$agent"

    dup_rc=0; PHONECAM_LANG=en timeout 10 bash "$SCRIPT" agent > "$TMP_DIR/dup.$launch.out" 2>&1 || dup_rc=$?   # a second agent that is not refused would stay up
    check_eq "a second agent next to the $launch one exits 0" "$dup_rc" 0
    check "a second agent next to the $launch one reports that one is running" grep -Fq "$(t AGENT_ALREADY)" "$TMP_DIR/dup.$launch.out"
    check_eq "a second agent leaves the $launch pidfile alone" "$(pidfile_pid "$PID_AGENT")" "$agent"

    rc=0; SYSTEMCTL_RC=0 agent_stop || rc=$?
    poll gone "$agent"
    check "agent_stop terminates a real agent started by $launch" gone "$agent"
    check "a stopped agent started by $launch removes its own pidfile" test ! -e "$PID_AGENT"
    poll gone "$tray"
    check "a stopped agent started by $launch takes its tray icon down with it" gone "$tray"
    kill -9 "$agent" 2>/dev/null || true   # a failed stop must not leave the agent running or hang wait
    wait "$agent" 2>/dev/null || true
    SELF_PATH="$SELF_SAVE"
done

# ---------- The agent's pause ends with the agent ----------
# A stand-in sleep turns the agent's 2 s pause into 30 s: a pause that outlives the agent is then still there when it is looked for.
mkdir -p "$TMP_DIR/slow"
printf '#!/bin/sh\n[ "$1" = 2 ] && set -- 30\nexec /bin/sleep "$@"\n' > "$TMP_DIR/slow/sleep"; chmod +x "$TMP_DIR/slow/sleep"
find_pause(){ pause="$(pgrep -P "$1" -f '^/bin/sleep 30$' | head -n 1)" || pause=""; [ -n "$pause" ]; }
# $1 = script to run as the agent. Prints exited, alive (the pause outlived the agent) or no-pause (the agent never paused).
pause_after_stop(){
    local agent pause=""
    rm -f "$PID_AGENT"
    PATH="$TMP_DIR/slow:$PATH" bash "$1" agent > "$TMP_DIR/e2e.pause.out" 2>&1 & agent=$!
    poll find_pause "$agent"
    if [ -z "$pause" ]; then echo no-pause; kill -9 "$agent" 2>/dev/null || true; wait "$agent" 2>/dev/null || true; return 0; fi
    kill -TERM "$agent"
    poll gone "$agent"
    POLL_TRIES=20 poll exited "$pause"
    if exited "$pause"; then echo exited; else echo alive; fi
    kill -9 "$agent" "$pause" 2>/dev/null || true
    wait "$agent" 2>/dev/null || true
}
check_eq 'a stopped real agent takes its pause down with it' "$(pause_after_stop "$SCRIPT")" exited
pause_kept="$TMP_DIR/phonecam-pause-kept.sh"
sed '/^agent_cleanup() {/,/^}/ { /AGENT_NAP_PID/d; }' "$SCRIPT" > "$pause_kept"
cmp -s "$SCRIPT" "$pause_kept" && { echo 'not ok - the pause-kept mutant did not change the script' >&2; exit 1; }
check_eq 'an agent whose cleanup forgets its pause leaves it running' "$(pause_after_stop "$pause_kept")" alive

# ---------- The tray follows a language change made while the agent runs ----------
store_lang(){ mkdir -p "$CONF_DIR"; printf "PHONECAM_LANG='%s'\n" "$1" > "$CONF_FILE"; }
tray_draws(){ [ "$(wc -l 2>/dev/null < "$HOME/tray.args" || echo 0)" -ge "$1" ]; }   # 2>/dev/null first: `< file 2>/dev/null` reports a missing file before it silences
# $1 = TRAY_PID, $2 = CURRENT_LANG, $3 = language the menu was drawn in. The tray functions are stubs that only announce themselves.
refresh_stubbed(){ in_child 'PHONECAM_LANG_ENV=""; agent_tray_stop(){ echo STOP; }; agent_tray_icon(){ echo DRAW; }; TRAY_PID=$1; CURRENT_LANG=$2; TRAY_LANG=$3; agent_refresh_language; echo "lang=$CURRENT_LANG"' "$@" 2>&1 | tr '\n' ' '; }
store_lang es
check_eq 'agent_refresh_language redraws a menu drawn in another language than the stored one' "$(refresh_stubbed 4242 en en)" 'STOP DRAW lang=es '
check_eq 'agent_refresh_language redraws a menu left behind when load_config had already switched the notices' "$(refresh_stubbed 4242 es en)" 'STOP DRAW lang=es '
check_eq 'agent_refresh_language only switches the notice language when no tray is up' "$(refresh_stubbed '' en '')" 'lang=es '
store_lang en
check_eq 'agent_refresh_language leaves the menu alone while the stored language is the one it was drawn in' "$(refresh_stubbed 4242 en en)" 'lang=en '
printf 'if\n' > "$CONF_FILE"   # half-written config: a syntax error whatever the text
check_eq 'agent_refresh_language ignores a broken config without a word' "$(refresh_stubbed 4242 en en)" 'lang=en '

# Real tray (the stand-in yad) and real refresh: the new menu is drawn once, the old icon goes down, and a second call changes nothing.
# Each icon must have logged its line before the next step stops it, hence drew; the 0.5 s pause lets a wrongly repeated redraw show up.
real_refresh(){
    rm -f "$HOME/tray.args"; store_lang es
    CHILD_SCRIPT="${1:-$SCRIPT}" in_child 'PHONECAM_LANG_ENV=""
        drew(){ local i; for i in $(seq 100); do [ "$(wc -l 2>/dev/null < "$HOME/tray.args" || echo 0)" -ge "$1" ] && return 0; /bin/sleep 0.05; done; }
        agent_tray_icon; drew 1
        agent_refresh_language; drew 2
        agent_refresh_language; /bin/sleep 0.5
        agent_tray_stop'
}
real_refresh
check_eq 'a language change redraws the tray once and the next refresh leaves it alone' "$(wc -l < "$HOME/tray.args")" 2
old_menu="$(sed -n 1p "$HOME/tray.args")"; new_menu="$(sed -n 2p "$HOME/tray.args")"
check 'the first menu is drawn in the language in force' grep -Fq "$(t TRAY_STOP)" <<<"$old_menu"
check 'the redrawn menu is in the stored language' grep -Fq "$(CURRENT_LANG=es; t TRAY_STOP)" <<<"$new_menu"
check 'the redrawn menu keeps nothing of the previous language' bash -c '! grep -Fq "$1" <<<"$2"' _ "$(t TRAY_STOP)" "$new_menu"
poll gone "${old_menu%% *}"
check 'the redraw takes the previous tray icon down' gone "${old_menu%% *}"
kill -9 "${old_menu%% *}" "${new_menu%% *}" 2>/dev/null || true
unrecorded="$TMP_DIR/phonecam-tray-lang-unrecorded.sh"
sed '/^agent_tray_icon() {/,/^}/ s/^    TRAY_LANG="\$CURRENT_LANG"$/    :/' "$SCRIPT" > "$unrecorded"
cmp -s "$SCRIPT" "$unrecorded" && { echo 'not ok - the unrecorded-language mutant did not change the script' >&2; exit 1; }
real_refresh "$unrecorded"
check_eq 'a tray that forgets the language it was drawn in is redrawn on every refresh' "$(wc -l < "$HOME/tray.args")" 3
mapfile -t stale < <(cut -d' ' -f1 "$HOME/tray.args"); kill -9 "${stale[@]}" 2>/dev/null || true

# End to end: the real agent redraws its own tray after the user's language toggle (`phonecam l`).
rm -f "$PID_AGENT" "$HOME/tray.args" "$HOME/tray.pid"; store_lang en
env -u PHONECAM_LANG bash "$SCRIPT" agent > "$TMP_DIR/e2e.lang.out" 2>&1 & lang_agent=$!
poll tray_draws 1
check 'a real agent draws its tray menu in the stored language' grep -Fq "$(t TRAY_STOP)" <<<"$(sed -n 1p "$HOME/tray.args")"
env -u PHONECAM_LANG bash "$SCRIPT" l > /dev/null 2>&1
POLL_TRIES=150 poll tray_draws 2   # the watcher looks every 2 s
check 'a real agent redraws its tray after the language toggle' tray_draws 2
check 'a real agent redraws its tray in the new language' grep -Fq "$(CURRENT_LANG=es; t TRAY_STOP)" <<<"$(sed -n 2p "$HOME/tray.args")"
old_tray="$(sed -n 1p "$HOME/tray.args")"; old_tray="${old_tray%% *}"; new_tray="$(sed -n 2p "$HOME/tray.args")"; new_tray="${new_tray%% *}"
poll gone "$old_tray"
check 'a real agent takes the old tray icon down when it redraws' gone "$old_tray"
check 'the language toggle leaves the real agent running' kill -0 "$lang_agent"
rc=0; SYSTEMCTL_RC=0 agent_stop || rc=$?
poll gone "$lang_agent"
poll gone "$new_tray"
check 'the redrawn tray goes down with the agent' gone "$new_tray"
kill -9 "$lang_agent" "$new_tray" 2>/dev/null || true   # a failed stop must not leave either running or hang wait
wait "$lang_agent" 2>/dev/null || true
SELF_PATH="$SELF_SAVE"

kill "$live" 2>/dev/null || true
printf '\n%s passed, %s failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
