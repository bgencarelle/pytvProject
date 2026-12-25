#!/usr/bin/env bash
#
# machines.sh – on the main server: which kiosks and backup web servers may
# fetch the channels from here, over SSH.
#
#   sudo bash machines.sh                    # a menu: who may, take one off, turn it all off
#   sudo bash machines.sh --add NAME 'KEY'   # let one in (get_updates.sh there does this by itself)
#
# They all use the account pytv-sync, each with a key of its own.  That account
# has no password and no files; every key in it is tied to one small script of
# root's (sync-gate), which may do one thing: run sync_server.py as the user
# PyTV runs as.  So a key fetches channel files and nothing else – no login, no
# other file, no change here.
set -u
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
REPO="$PWD"
stopped() { printf '\nstopped\n'; exit 2; }
trap stopped INT
. utilities/menu.sh
. utilities/packages.sh

ACCOUNT=pytv-sync HOME_DIR=/var/lib/pytv-sync GATE=/usr/local/lib/pytv/sync-gate SUDOERS=/etc/sudoers.d/pytv-sync
UNIT=/etc/systemd/system/pytv-web.service TEST=""
if [ -n "${PYTV_SYNC_TEST:-}" ] && [ "$(id -u)" -ne 0 ]; then      # the tests: a folder instead of the system
    TEST="$PYTV_SYNC_TEST"; HOME_DIR="$TEST/home" GATE="$TEST/sync-gate" SUDOERS="$TEST/sudoers" UNIT="$TEST/pytv-web.service"
elif [ "$(id -u)" -ne 0 ]; then
    exec sudo bash "$REPO/machines.sh" "$@"
fi
KEYS="$HOME_DIR/.ssh/authorized_keys"

ok_name() { case "$1" in ""|-*|*[!A-Za-z0-9_-]*) return 1 ;; esac; [ ${#1} -le 31 ]; }
names() { [ -f "$KEYS" ] && sed -n 's/^restrict,command="[^" ]* \([A-Za-z0-9_-]*\)" .*/\1/p' "$KEYS"; }

setup() {                 # the account, its gate and what the gate may do; again: brought up to date
    local user movies py
    user="$(stat -c %U "$REPO")"
    movies="$(sed -n 's/^ExecStart=.* --movies //p' "$UNIT" 2>/dev/null | sed 's/ --build$//' | tail -1)"
    movies="${movies:-$REPO/movies}"; py="$REPO/.venv/bin/python"
    [ -x "$py" ] || { echo "⚠ PyTV isn't installed here (no .venv) – bash bootstrap.sh"; exit 1; }
    case "$REPO$movies" in *[!A-Za-z0-9/._-]*) echo "⚠ a folder with spaces or signs in its name: $REPO, $movies – can't be used here"; exit 1 ;; esac
    if [ -z "$TEST" ]; then
        [ "$user" != root ] || { echo "⚠ PyTV's folder belongs to root here – it should belong to the user it runs as"; exit 1; }
        local need=""
        command -v rsync >/dev/null || need="rsync"
        [ -x /usr/sbin/sshd ] || need="$need openssh-server"
        # shellcheck disable=SC2086
        [ -z "$need" ] || packages_install $need || exit 1
        if ! getent passwd "$ACCOUNT" >/dev/null; then
            useradd --system --home-dir "$HOME_DIR" --no-create-home --shell /bin/sh --comment "PyTV: machines fetching the channels" "$ACCOUNT" || exit 1
            usermod -p '*' "$ACCOUNT"                 # no password at all: keys only
        fi
    fi
    # root's: the account can't change its own keys
    install -d -m 755 "$HOME_DIR" "$HOME_DIR/.ssh" "$(dirname "$GATE")" || exit 1
    [ -f "$KEYS" ] || install -m 644 /dev/null "$KEYS"
    local as="sudo -n -u $user -- "; [ -z "$TEST" ] || as=""
    cat > "$GATE.new" <<GATE
#!/bin/sh
# Written by pytvProject/machines.sh.  The one thing pytv-sync's keys can do.
exec $as$py -I $REPO/sync_server.py $movies "\$1" "\${SSH_ORIGINAL_COMMAND:-}"
GATE
    chmod 755 "$GATE.new" && mv "$GATE.new" "$GATE"
    cat > "$SUDOERS.new" <<SUDO
# Written by pytvProject/machines.sh: pytv-sync runs this one program, as $user.
Defaults:$ACCOUNT !use_pty, !requiretty
$ACCOUNT ALL=($user) NOPASSWD: $py -I $REPO/sync_server.py $movies *
SUDO
    chmod 440 "$SUDOERS.new"
    if ! "$(command -v visudo || echo /usr/sbin/visudo)" -cqf "$SUDOERS.new"; then
        rm -f "$SUDOERS.new"; echo "⚠ sudo doesn't take the rule – nothing set up"; exit 1
    fi
    mv "$SUDOERS.new" "$SUDOERS"
    [ -z "$TEST" ] || return 0
    if [ "$(sshd_says allowusers)$(sshd_says allowgroups)" ]; then
        echo "⚠ this server's SSH only lets certain accounts in (AllowUsers / AllowGroups): add $ACCOUNT there"
    fi
    # does it work, all the way, as that account?
    if ! runuser -u "$ACCOUNT" -- env SSH_ORIGINAL_COMMAND="pytv-list 480" "$GATE" self-test 2>&1 | head -c 12 | grep -q '^{"version"'; then
        echo "⚠ the account is there, but fetching the list doesn't work yet:"
        runuser -u "$ACCOUNT" -- env SSH_ORIGINAL_COMMAND="pytv-list 480" "$GATE" self-test 2>&1 >/dev/null | head -5
        exit 1
    fi
}
sshd_says() { /usr/sbin/sshd -T 2>/dev/null | sed -n "s/^$1 //p"; }

add() {
    local name="$1" key="$2" go=yes type blob
    ok_name "$name" || { echo "⚠ a machine's name: letters, digits, - and _ (up to 31)"; exit 1; }
    read -r type blob _ <<< "$key"
    case "$type" in ssh-ed25519) ;; *) echo "⚠ that isn't a key get_updates.sh made (ssh-ed25519 …)"; exit 1 ;; esac
    case "$blob" in ""|*[!A-Za-z0-9+/=]*) echo "⚠ that key isn't whole"; exit 1 ;; esac
    setup
    if grep -qF " $type $blob " "$KEYS" && [ "$(names | grep -cxF "$name")" = 1 ]; then echo "✓ $name may fetch the channels (it could already)"; return; fi
    if names | grep -qxF "$name"; then
        menu go "There is a machine called \"$name\" already. Is this the same one, set up again?" no no "no, stop – I'll pick another name" yes "yes, its old key stops working"
        [ "$go" = yes ] || { echo "Nothing changed."; exit 3; }
    fi
    { grep -vE "^restrict,command=\"[^\" ]* $name\" " "$KEYS" | grep -vF " $type $blob "
      echo "restrict,command=\"$GATE $name\" $type $blob pytv-$name"; } > "$KEYS.new"
    chmod 644 "$KEYS.new" && mv "$KEYS.new" "$KEYS"
    echo "✓ $name may fetch the channels"
}

drop() {
    grep -vE "^restrict,command=\"[^\" ]* $1\" " "$KEYS" > "$KEYS.new"
    chmod 644 "$KEYS.new" && mv "$KEYS.new" "$KEYS"
    [ -n "$TEST" ] || pkill -u "$ACCOUNT" 2>/dev/null       # what it is fetching right now (others go on at their next run)
    echo "✓ $1 is off: it keeps playing what it has, and gets nothing more from here"
}

off() {
    local go
    menu go "No machine can fetch anything from here any more. Sure?" no no "no" yes "yes, remove the account and all keys"
    [ "$go" = yes ] || return
    rm -f "$SUDOERS" "$GATE" "$KEYS"; rmdir "$HOME_DIR/.ssh" "$HOME_DIR" 2>/dev/null
    [ -n "$TEST" ] || { pkill -u "$ACCOUNT" 2>/dev/null; userdel "$ACCOUNT" 2>/dev/null; }
    echo "✓ gone"
}

case "${1:-}" in
    --add) [ $# -eq 3 ] || { echo "sudo bash machines.sh --add NAME 'KEY'"; exit 2; }; add "$2" "$3"; exit ;;
    -h|--help) sed -n '2,/^set -u/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit ;;
    "") ;;
    *) echo "⚠ unknown: $1 (--help)"; exit 2 ;;
esac
while true; do
    list=($(names))
    echo
    if [ ${#list[@]} -eq 0 ]; then
        echo "No machine fetches the channels from here.  On a kiosk or backup server:  bash get_updates.sh"; exit
    fi
    opts=()
    for n in "${list[@]}"; do
        last="$(grep -E "  $n  " pytv-sync.log 2>/dev/null | tail -1 | cut -c1-16)"
        opts+=("$n" "$n – last asked: ${last:-never}")
    done
    menu pick "Machines that may fetch the channels. Pick one to take it off" "@end" "${opts[@]}" "@off" "turn it off for all" "@end" "done"
    case "$pick" in
        @end) exit ;;
        @off) off; exit ;;
        *) menu go "Take $pick off?" no no "no" yes "yes, its key stops working"; [ "$go" = yes ] && drop "$pick" ;;
    esac
done
