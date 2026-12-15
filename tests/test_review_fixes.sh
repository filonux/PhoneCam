#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT_DIR/script/phonecam.sh"
TMP_DIR="$(mktemp -d)"
chmod 755 "$TMP_DIR"
trap 'rm -rf "$TMP_DIR"' EXIT
mkdir -p "$TMP_DIR/bin"
export HOME="$TMP_DIR/home" XDG_RUNTIME_DIR="$TMP_DIR/run" PATH="$TMP_DIR/bin:$PATH"
export LC_ALL=C.UTF-8   # a caller's LC_ALL naming a locale that is not generated makes each child bash print a setlocale warning into the output under test
for stub in pactl systemctl; do printf '#!/bin/sh\nexit 0\n' > "$TMP_DIR/bin/$stub"; chmod +x "$TMP_DIR/bin/$stub"; done

# shellcheck source=../script/phonecam.sh
source "$SCRIPT"
CURRENT_LANG=en   # the dialogs asserted below speak English whatever the desktop language is

pass=0 fail=0
ok(){ pass=$((pass+1)); printf 'ok - %s\n' "$1"; }
bad(){ fail=$((fail+1)); printf 'not ok - %s\n' "$1" >&2; }
check(){ local name="$1"; shift; if "$@"; then ok "$name"; else bad "$name"; fi; }
refuse(){ local name="$1"; shift; if "$@"; then bad "$name"; else ok "$name"; fi; }

# Fresh 777 tree per run so the unprivileged uninstall user can delete what root created.
fresh_home(){ rm -rf "${TMP_DIR:?}/home" "${TMP_DIR:?}/run"; mkdir -p "$TMP_DIR/home/.config/phonecam" "$TMP_DIR/run"; printf "AUTO_MODE='off'\n" > "$TMP_DIR/home/.config/phonecam/phonecam.conf"; chmod -R 777 "$TMP_DIR/home" "$TMP_DIR/run"; }
# runuser resets HOME for the target user, so the isolated paths are passed on explicitly.
run_as_user(){ if [ "$(id -u)" -eq 0 ]; then runuser -u nobody -- env HOME="$HOME" XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" PATH="$PATH" "$@"; else "$@"; fi; }
[ "$(id -u)" -ne 0 ] || command -v runuser >/dev/null 2>&1 || { echo 'runuser is required to drop root for the uninstall cases' >&2; exit 1; }

# ---------- Yes/no answers: either language, any case, whole words ----------
answers(){ ask_yn '?' "$2" <<< "$1" >/dev/null 2>&1; }
for word in y Y yes YES Yes s S si SI Si sí Sí; do
    check "ask_yn takes '$word' as yes" answers "$word" n
done
for word in n N no NO nunca yess ss; do
    refuse "ask_yn takes '$word' as no" answers "$word" y
done
check 'ask_yn empty answer keeps a yes default' answers '' y
refuse 'ask_yn empty answer keeps a no default' answers '' n
check_c_locale(){ LC_ALL=C bash -c 'source "$1"; ask_yn "?" n <<< "$2" >/dev/null 2>&1' _ "$SCRIPT" "$1"; }
check 'ask_yn takes an uppercase accented SÍ as yes in the C locale' check_c_locale 'SÍ'
check 'ask_yn takes an accented sí as yes in the C locale' check_c_locale 'sí'

# ---------- Uninstall: the "remove configuration" prompt uses the same rule ----------
config_survives(){ fresh_home; run_as_user bash "$SCRIPT" uninstall <<< "$1" >/dev/null 2>&1; [ -d "$TMP_DIR/home/.config/phonecam" ]; }
refuse 'uninstall removes the configuration when answered sí' config_survives 'sí'
refuse 'uninstall removes the configuration when answered yes' config_survives 'yes'
check 'uninstall keeps the configuration when answered n' config_survives 'n'
check 'uninstall keeps the configuration on an empty answer' config_survives ''

# ---------- Uninstall re-runs from a temporary copy: a failed copy stops it, the leftover is never executed ----------
CP_MARK="$HOME/partial-copy-ran"   # inside HOME: the unprivileged user can write there
FAILING_CP="$TMP_DIR/failing-cp"; mkdir -p "$FAILING_CP"
cat > "$FAILING_CP/cp" <<'EOF_CP'
#!/bin/sh
# a cp that dies halfway (disk full): leaves a partial script behind, then fails
printf 'touch "%s"\n' "$CP_MARK" > "$2"
exit 1
EOF_CP
chmod +x "$FAILING_CP/cp"
uninstall_leftovers(){ find /tmp -maxdepth 1 -name 'phonecam-uninstall.*.sh' | sort; }
drop_new_leftovers(){ comm -13 <(printf '%s\n' "$leftovers_before") <(uninstall_leftovers) | xargs -r rm -f; }
# $1 = directory placed first in PATH, $2 = script to install (default: the real one). Runs `uninstall` of the INSTALLED copy and ends with "rc=N".
installed_uninstall(){
    fresh_home; mkdir -p "$HOME/.local/bin"; cp "${2:-$SCRIPT}" "$HOME/.local/bin/phonecam"; chmod -R 777 "$HOME"
    local rc=0
    run_as_user env CP_MARK="$CP_MARK" PHONECAM_LANG=en PATH="$1:$PATH" bash "$HOME/.local/bin/phonecam" uninstall <<< n 2>&1 || rc=$?
    echo "rc=$rc"
}
# the 'rc=N' line that installed_uninstall ends with: prints N
status_of(){ sed -n 's/^rc=//p' <<< "$1"; }
leftovers_before="$(uninstall_leftovers)"
failed_out="$(installed_uninstall "$FAILING_CP")"
check 'uninstall reports the temporary-file error when the copy of the script fails' grep -Fq "$(t UNINSTALL_TMP_FAIL)" <<< "$failed_out"
check 'uninstall exits 1 when the copy of the script fails' test "$(status_of "$failed_out")" = 1
check 'uninstall does not run the partial copy that a failed cp left behind' test ! -e "$CP_MARK"
check 'uninstall leaves the installed command in place when the copy fails' test -f "$HOME/.local/bin/phonecam"
check 'uninstall removes the partial temporary copy when the copy fails' test "$(uninstall_leftovers)" = "$leftovers_before"
drop_new_leftovers   # the next case starts from a clean /tmp even if this one leaked
ok_out="$(installed_uninstall "$TMP_DIR/bin")"
check 'with a working cp the installed uninstall completes' test "$(status_of "$ok_out")" = 0
check 'with a working cp the installed uninstall removes the command' test ! -e "$HOME/.local/bin/phonecam"
check 'with a working cp the installed uninstall leaves no temporary copy behind' test "$(uninstall_leftovers)" = "$leftovers_before"
unchecked_cp="$TMP_DIR/phonecam-unchecked-cp.sh"
sed 's/^\( *cp "\$INSTALLED_BIN" "\$tmp"\) || .*$/\1/' "$SCRIPT" > "$unchecked_cp"
cmp -s "$SCRIPT" "$unchecked_cp" && { echo 'not ok - the unchecked-cp mutant did not change the script' >&2; exit 1; }
mutant_out="$(installed_uninstall "$FAILING_CP" "$unchecked_cp")"
refuse 'without the cp check a failed copy would run as the uninstaller' test ! -e "$CP_MARK"
refuse 'without the cp check the failed copy would be reported as success' test "$(status_of "$mutant_out")" = 1
drop_new_leftovers

# ---------- PHONECAM_LANG in the environment outranks the stored preference ----------
lang_conf(){ fresh_home; printf "PHONECAM_LANG='%s'\n" "$1" > "$TMP_DIR/home/.config/phonecam/phonecam.conf"; }
help_out(){ env -u PHONECAM_LANG -u LC_MESSAGES LC_ALL="$1" "${@:2}" bash "$SCRIPT" help 2>&1; }
lang_conf en
check 'PHONECAM_LANG=es in the environment beats an English config' grep -q 'Uso:' <(help_out C PHONECAM_LANG=es)
check 'the stored English preference applies without the variable' grep -q 'Usage:' <(help_out C)
check 'PHONECAM_LANG=auto in the environment follows a Spanish locale over a stored English' grep -q 'Uso:' <(help_out es_ES.UTF-8 PHONECAM_LANG=auto)
plain_var_lang(){ env -u PHONECAM_LANG LC_ALL=C bash -c 'PHONECAM_LANG=es; source "$1"; load_language_preference; printf %s "$CURRENT_LANG"' _ "$SCRIPT"; }
check 'an unexported PHONECAM_LANG left by an earlier source does not override the config' test "$(plain_var_lang)" = en
toggle_out(){ env -u PHONECAM_LANG LC_ALL=C PHONECAM_LANG=es bash "$SCRIPT" l 2>&1; }
check 'the language toggle replaces an environment override for the rest of the run' grep -q 'Language changed to English' <(toggle_out)
check 'the language toggle stores the opposite of the forced language' grep -Fxq "PHONECAM_LANG='en'" "$TMP_DIR/home/.config/phonecam/phonecam.conf"

# ---------- zenity error dialogs: & < > must not reach the Pango markup parser raw ----------
export ZENITY_ARGS="$TMP_DIR/zenity.args"
printf '#!/bin/sh\nfor a in "$@"; do printf "%%s\\n" "$a"; done >> "$ZENITY_ARGS"\ncase "$1" in --forms) printf "%%s\\n" "${ZENITY_RESULT:-}" ;; esac\n' > "$TMP_DIR/bin/zenity"; chmod +x "$TMP_DIR/bin/zenity"
escaped(){ ( shopt -"$1" patsub_replacement 2>/dev/null; markup_escape 'a < b & c > d &lt;' ); }
for mode in s u; do
    check "markup_escape escapes & < > and only once with patsub_replacement -$mode" test "$(escaped "$mode")" = 'a &lt; b &amp; c &gt; d &amp;lt;'
done
check 'markup_escape keeps line breaks' test "$(markup_escape $'x<\ny&')" = $'x&lt;\ny&amp;'
dialog_text(){   # $1 = the script, or a mutated copy of it
    : > "$ZENITY_ARGS"
    (
        # shellcheck source=../script/phonecam.sh
        source "$1"; run_gui_action bash -c 'echo "cost <5 & more"; exit 3'
    ) >/dev/null 2>&1 || :
    grep -- '^--text=' "$ZENITY_ARGS"
}
check 'run_gui_action escapes markup in the error dialog text' test "$(dialog_text "$SCRIPT")" = '--text=cost &lt;5 &amp; more'
mutant="$TMP_DIR/phonecam-raw-dialog.sh"
sed 's/\$(markup_escape "\$out")/$out/' "$SCRIPT" > "$mutant"
check 'without the escape the same dialog gets the raw markup characters' test "$(dialog_text "$mutant")" = '--text=cost <5 & more'
: > "$ZENITY_ARGS"; run_gui_action true; run_gui_action bash -c 'exit 4' || :
check 'run_gui_action shows no dialog on success or on a silent failure' test ! -s "$ZENITY_ARGS"
: > "$ZENITY_ARGS"; gui_error 460 'plain text'
check 'gui_error passes the kind, the width and the text to zenity' test "$(grep -c -Fx -e '--error' -e '--width=460' -e '--text=plain text' "$ZENITY_ARGS")" -eq 3
form_dialog(){ : > "$ZENITY_ARGS"; ( export DISPLAY=:0 ZENITY_RESULT="$1"; advanced_settings_gui ) >/dev/null 2>&1 || :; grep -- '^--text=' "$ZENITY_ARGS" | tail -1; }
check 'a form field holding the separator opens the error dialog' grep -q "^--text=Nothing was saved: a field contains the '|'" <(form_dialog 'back|1920x1080|30|balanced|mic|opus|192K|ask|false|true|extra')
form_dialog 'back|1080p|30|balanced|mic|opus|192K|ask|false|true' >/dev/null || :
check 'a badly formatted form field opens the error dialog naming the field' grep -q '^Resolution: use WIDTHxHEIGHT' "$ZENITY_ARGS"

# zenity 3.x prints " " for every drop-down left untouched: pressing OK must not overwrite the settings.
untouched_form(){
    ( export DISPLAY=:0 ZENITY_RESULT=' ||| | | || | | '; CONF_DIR="$TMP_DIR/untouched" CONF_FILE="$TMP_DIR/untouched/phonecam.conf"
      notify(){ :; }; set_config CAMERA_FACING front; load_config; cp "$CONF_FILE" "$CONF_FILE.before"
      advanced_settings_gui >/dev/null 2>&1; cmp -s "$CONF_FILE.before" "$CONF_FILE" )
}
check 'a form accepted with untouched drop-downs leaves the config file as it was' untouched_form

# ---------- systemd --user leaves ~/.local/bin out of PATH: the installed scrcpy must still be found ----------
fresh_home
sourced(){ env -u PHONECAM_LANG PATH=/usr/bin:/bin bash -c 'source "$1"; eval "$2"' _ "$SCRIPT" "$1"; }
check 'PATH is left alone when ~/.local/bin holds no scrcpy' test "$(sourced 'echo "$PATH"')" = /usr/bin:/bin
mkdir -p "$HOME/.local/bin"; printf '#!/bin/sh\n' > "$HOME/.local/bin/scrcpy"; chmod +x "$HOME/.local/bin/scrcpy"
check 'a PATH without ~/.local/bin still finds the installed scrcpy' test "$(sourced 'command -v scrcpy')" = "$HOME/.local/bin/scrcpy"

# ---------- Unplug: scrcpy has already quit by the time the agent notices, only its PID file is left ----------
unplug_notice(){
    ( notify(){ printf '%s|' "$2"; }; mkdir -p "$RUN_DIR"; rm -f "$PID_WEBCAM" "$PID_MIC"
      [ -z "$1" ] || printf '999999999 1\n' > "${!1}"
      agent_handle_removed_device )
}
for var in PID_WEBCAM PID_MIC; do
    check "unplugging after scrcpy quit still reports the lost capture ($var)" test "$(unplug_notice "$var")" = "$(t PHONE_DISCONNECTED)|"
done
check 'unplugging with no capture stays silent' test -z "$(unplug_notice '')"

# ---------- Status windows: err() writes to stderr, and the dialog must still show those lines ----------
printf '#!/bin/sh\nexit 0\n' > "$TMP_DIR/bin/adb"; chmod +x "$TMP_DIR/bin/adb"
status_window(){   # $1 = script to source; the rest = what opens the window. Prints what the window received.
    local dump="$TMP_DIR/status.dump" picks="$TMP_DIR/status.picks"
    : > "$dump"; printf 'status\nexit\n' > "$picks"
    (
        # shellcheck source=../script/phonecam.sh
        source "$1"; shift
        status(){ echo 'line on stdout'; err 'line on stderr'; }
        load_config(){ :; }; have_gui(){ return 0; }; ensure_scrcpy_installed(){ return 0; }; phone_status_short(){ echo connected; }
        yad(){ cat > "$dump"; }
        zenity_dialog(){ case "$*" in *--text-info*) cat > "$dump" ;; *) IFS= read -r pick < "$picks"; sed -i 1d "$picks"; echo "$pick" ;; esac; }
        "$@" ) >/dev/null 2>&1 || :
    cat "$dump"
}
status_mutant="$TMP_DIR/phonecam-status-stdout.sh"
sed 's/status 2>&1 |/status |/' "$SCRIPT" > "$status_mutant"
for window in 'gui_menu' 'main tray-status'; do
    check "the status window of '$window' shows the lines status() sends to stderr" grep -q 'line on stderr' <(status_window "$SCRIPT" $window)
    check "the status window of '$window' still shows the stdout lines" grep -q 'line on stdout' <(status_window "$SCRIPT" $window)
    refuse "without 2>&1 the status window of '$window' loses the stderr lines" grep -q 'line on stderr' <(status_window "$status_mutant" $window)
done

# ---------- Config editor: VISUAL, then EDITOR (arguments allowed), then nano ----------
command -v script >/dev/null 2>&1 || { echo 'not ok - util-linux script(1) is required to allocate a pseudo-terminal' >&2; exit 1; }
export EDIT_LOG="$TMP_DIR/edit.log"
ED_NANO="$TMP_DIR/ed-nano"; ED_NONANO="$TMP_DIR/ed-nonano"; mkdir -p "$ED_NANO" "$ED_NONANO"
for name in first second; do printf '#!/bin/sh\necho "%s: $*" >> "$EDIT_LOG"\n' "$name" > "$ED_NANO/$name"; done   # fake editors log their name and arguments
printf '#!/bin/sh\necho "nano: $*" >> "$EDIT_LOG"\n' > "$ED_NANO/nano"
cp "$ED_NANO/first" "$ED_NANO/second" "$ED_NONANO/"
# peek logs whether the file exists the moment the editor starts, and keeps a copy of what it holds
export PEEK_COPY="$TMP_DIR/peek.copy"
printf '#!/bin/sh\nif [ -f "$1" ]; then echo "peek: present" >> "$EDIT_LOG"; cat "$1" > "$PEEK_COPY"; else echo "peek: missing" >> "$EDIT_LOG"; fi\n' > "$ED_NANO/peek"
chmod +x "$ED_NANO"/* "$ED_NONANO"/*
# the few system tools that creating a missing configuration file needs; no editor among them
export ED_TOOLS="$TMP_DIR/ed-tools"; mkdir -p "$ED_TOOLS"
for tool in mkdir flock mktemp cat chmod mv sync dirname basename rm; do ln -s "$(command -v "$tool")" "$ED_TOOLS/$tool"; done
cat > "$TMP_DIR/edit_probe.sh" <<'EOF_PROBE'
set -uo pipefail
source "$SCRIPT"
CURRENT_LANG=en
notify(){ :; }
unset DISPLAY WAYLAND_DISPLAY
PATH="$ED_BIN:$ED_TOOLS"   # the fake editors and a few system tools: no real nano or desktop editor can answer
edit_config
echo "rc=$?"
EOF_PROBE
# $1 = VISUAL, $2 = EDITOR, $3 = directory of fake editors, $4 = script to source. Runs edit_config on a pseudo-terminal.
edit_run(){ : > "$EDIT_LOG"; VISUAL="$1" EDITOR="$2" ED_BIN="$3" SCRIPT="${4:-$SCRIPT}" timeout 20 script -qec "bash '$TMP_DIR/edit_probe.sh'" /dev/null </dev/null | tr -d '\r' > "$TMP_DIR/edit.out"; }
edit_logged(){ edit_run "$@"; cat "$EDIT_LOG"; }
edit_printed(){ edit_run "$@"; cat "$TMP_DIR/edit.out"; }
check 'config editor: an EDITOR with arguments runs with them and the file last' test "$(edit_logged '' 'first --wait' "$ED_NANO")" = "first: --wait $CONF_FILE"
check 'config editor: VISUAL outranks EDITOR' test "$(edit_logged first second "$ED_NANO")" = "first: $CONF_FILE"
check 'config editor: a VISUAL that is not installed leaves EDITOR in charge' test "$(edit_logged gone 'second -x' "$ED_NANO")" = "second: -x $CONF_FILE"
check 'config editor: nano takes over when EDITOR names a missing command' test "$(edit_logged '' 'gone --wait' "$ED_NANO")" = "nano: $CONF_FILE"
check 'config editor: nano takes over when neither VISUAL nor EDITOR is installed' test "$(edit_logged 'gone one' 'gone two' "$ED_NANO")" = "nano: $CONF_FILE"
none_out="$(edit_printed '' '' "$ED_NONANO")"
check 'config editor: with no editor at all the missing-editor notice names the file' grep -Fxq "$(t EDITOR_MISSING "$CONF_FILE")" <<< "$none_out"
check 'config editor: with no editor at all nothing is launched' test ! -s "$EDIT_LOG"
no_terminal(){ : > "$EDIT_LOG"; VISUAL=first EDITOR=second ED_BIN="$ED_NANO" SCRIPT="${1:-$SCRIPT}" bash "$TMP_DIR/edit_probe.sh" </dev/null >/dev/null 2>&1; cat "$EDIT_LOG"; }
check 'config editor: without a terminal no terminal editor is launched' test -z "$(no_terminal)"
visual_mutant="$TMP_DIR/phonecam-visual-hides-editor.sh"
sed 's/for candidate in "\${VISUAL:-}" "\${EDITOR:-}"; do/for candidate in "${VISUAL:-$EDITOR}"; do/' "$SCRIPT" > "$visual_mutant"
refuse 'if VISUAL hid EDITOR, a missing VISUAL would leave EDITOR unused' test "$(edit_logged gone 'second -x' "$ED_NANO" "$visual_mutant")" = "second: -x $CONF_FILE"
nano_mutant="$TMP_DIR/phonecam-editor-or-nano.sh"
sed -e 's/command -v nano >\/dev\/null/command -v "${EDITOR:-nano}" >\/dev\/null/' -e 's/^        nano "\$CONF_FILE"/        "${EDITOR:-nano}" "$CONF_FILE"/' "$SCRIPT" > "$nano_mutant"
refuse 'if the last resort followed EDITOR, a missing EDITOR would never reach nano' test "$(edit_logged '' 'gone --wait' "$ED_NANO" "$nano_mutant")" = "nano: $CONF_FILE"
gate_mutant="$TMP_DIR/phonecam-editor-without-terminal.sh"
sed '/^edit_config() {/,/^}/ s/if \[ -t 0 \]; then/if true; then/' "$SCRIPT" > "$gate_mutant"
refuse 'without the terminal gate an editor would be launched with no terminal' test -z "$(no_terminal "$gate_mutant")"

# ---------- Config editor: a missing configuration is created from the commented template first ----------
conf_gone(){ rm -rf "${HOME:?}/.config"; }
conf_gone; edit_run '' peek "$ED_NANO"
check 'config editor: a missing configuration file exists when the editor starts' test "$(cat "$EDIT_LOG")" = 'peek: present'
check 'config editor: the new configuration is the commented template' test "$(cat "$PEEK_COPY")" = "$(t CONFIG_TEMPLATE "$V4L2_NR_DEFAULT")"
check 'config editor: the new configuration is private' test "$(stat -c %a "$CONF_FILE")" = 600
conf_gone; created_out="$(edit_printed '' peek "$ED_NANO")"
check 'config editor: the creation is announced' grep -Fq -- "$(t CONFIG_CREATED "$CONF_FILE")" <<< "$created_out"
mkdir -p "$CONF_DIR"; printf '%s\n' "CAMERA_FPS='24'" > "$CONF_FILE"; kept_out="$(edit_printed '' peek "$ED_NANO")"
check 'config editor: an existing configuration is left as it is' test "$(cat "$CONF_FILE")" = "CAMERA_FPS='24'"
refuse 'config editor: an existing configuration is not announced as created' grep -Fq -- "$(t CONFIG_CREATED "$CONF_FILE")" <<< "$kept_out"
conf_gone; : > "$HOME/.config"   # a file where the folder must go: creating the configuration fails even for root
failed_out="$(edit_printed '' peek "$ED_NANO")"
check 'config editor: a configuration that cannot be created is reported' grep -Fq -- "$(t INSTALL_FILE_WRITE_FAIL "$CONF_FILE")" <<< "$failed_out"
check 'config editor: a configuration that cannot be created launches no editor' test ! -s "$EDIT_LOG"
check 'config editor: a configuration that cannot be created fails the command' test "$(status_of "$failed_out")" = 1
conf_gone
create_mutant="$TMP_DIR/phonecam-no-create.sh"
sed 's/^ensure_config_file() {/ensure_config_file() { return 0/' "$SCRIPT" > "$create_mutant"
edit_run '' peek "$ED_NANO" "$create_mutant"
refuse 'without ensure_config_file the editor would open a file that does not exist' test "$(cat "$EDIT_LOG")" = 'peek: present'
overwrite_mutant="$TMP_DIR/phonecam-overwrite-config.sh"
sed -e 's/^    \[ ! -f "\$CONF_FILE" \] || return 0$/    :/' -e 's/^        \[ ! -f "\$CONF_FILE" \] || exit 3.*$/        :/' "$SCRIPT" > "$overwrite_mutant"
mkdir -p "$CONF_DIR"; printf '%s\n' "CAMERA_FPS='24'" > "$CONF_FILE"; edit_run '' peek "$ED_NANO" "$overwrite_mutant"
refuse 'without the file check an existing configuration would be replaced by the template' test "$(cat "$CONF_FILE")" = "CAMERA_FPS='24'"

printf '\n%s passed, %s failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
