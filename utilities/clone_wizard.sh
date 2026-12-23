#!/usr/bin/env bash
# clone_wizard.sh – utilities/pytv_clone.py, picked from menus.
#
#     utilities/clone_wizard.sh
#
# Every question is a menu: ↑/↓ (or j/k, or the option's number) and Enter.
# Nothing to type, except an address no menu has (a machine not in
# ~/.ssh/config, another port or folder), after picking "other…".
#
# It asks which way (this machine receives or sends), the other machine,
# its ssh port, what to bring – a web server (what the browser player
# sends), a machine for the local player (a kiosk, a Pi: every size, or
# one quality: one file a video), the originals, or the settings alone – and where the
# originals go.  PyTV is found on the other machine by itself, and the
# movies folders on both.  It then checks the receiving machine is set up
# and offers what is missing: PyTV itself (copied there, this commit, and
# its bootstrap.sh run) or bootstrap.sh.  Then it shows the look (what would come over, the import's
# plan) and asks before cloning for real; the end says "ready: plays in
# step" or what isn't.  Asked with the rest, before anything runs: after
# the clone, set the receiving machine up to run by itself – the web server
# (setup_server.sh: the web player as a service, nginx – with a domain or
# by its address) and/or autostart (setup_autostart.sh: the local player
# starts with the desktop, and again if it stops; the desktop logging in
# by itself on a Raspberry Pi).  A summary of the plan comes before the login:
# "Is this right?" – or change the machine, what it brings, or what is set up
# after, and see the plan again.  A login that fails (a mistyped machine, the
# wrong port) asks the same: change the machine or the port, or try again.
#
# ssh logs in once for the whole wizard – a key, or the password at ssh's
# own prompt (never seen or kept here) – and the look and the clone both go
# over that connection, closed when the wizard ends.
#
# Anything given on the command line isn't asked (scripts, tests):
#   --direction pull|push  --host user@host  --port N  --what web|local|everything|full|settings
#   --quality all|1080|720|480|360|180  --originals  --remote-repo PATH  --originals-to DIR
#   --ssh "ssh -i key"  --movies DIR  --remote-movies DIR  --yes
# Not at a terminal, a menu takes the option's number or name, one per line.
# (bash 3.2 and up: macOS too.)

set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
. "$HERE/leave_envs.sh"          # an active conda / venv: left out (PyTV's own .venv, or the system's python3)
PY="$ROOT/.venv/bin/python"; [ -x "$PY" ] || PY=python3
TOOL=("$PY" "$ROOT/utilities/pytv_clone.py")

direction="" host="" port="" what="" quality="" with_orig="" repo="" originals="" originals_set=0
ssh_cmd="ssh" movies="" remote_movies="" assume_yes=0
while [ $# -gt 0 ]; do
  case "$1" in
    --direction) direction="$2"; shift ;;
    --host) host="$2"; shift ;;
    --port) port="$2"; shift ;;
    --what) what="$2"; shift ;;
    --quality) quality="$2"; shift ;;
    --originals) with_orig=yes ;;
    --remote-repo) repo="$2"; shift ;;
    --originals-to) originals="$2"; originals_set=1; shift ;;
    --ssh) ssh_cmd="$2"; shift ;;
    --movies) movies="$2"; shift ;;
    --remote-movies) remote_movies="$2"; shift ;;
    --yes) assume_yes=1 ;;
    -h|--help) sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "⚠ unknown: $1 (--help)" >&2; exit 2 ;;
  esac
  shift
done

stopped() { printf '\nstopped – nothing changed\n'; exit 2; }
trap stopped INT

# menu RESULT "question" default key1 "label1" key2 "label2" …
# sets the variable RESULT to the key picked
menu() {
  local __var="$1" q="$2" def="$3"; shift 3
  local keys=() labels=() n=0 i=0 k
  while [ $# -gt 0 ]; do keys[n]="$1"; labels[n]="$2"; [ "$1" = "$def" ] && i=$n; n=$((n + 1)); shift 2; done
  if [ ! -t 0 ]; then                                  # a script, a test: a number or a name per line
    echo "$q"
    for ((k = 0; k < n; k++)); do echo "  $((k + 1)). ${labels[k]}"; done
    local got
    while true; do
      printf '  choice [%s]: ' "$((i + 1))"
      IFS= read -r got || stopped
      [ -z "$got" ] && got=$((i + 1))
      for ((k = 0; k < n; k++)); do
        if [ "$got" = "${keys[k]}" ]; then eval "$__var=\${keys[k]}"; return; fi
      done
      case "$got" in *[!0-9]*) ;; *) if [ "$got" -ge 1 ] && [ "$got" -le "$n" ]; then
        eval "$__var=\${keys[got-1]}"; return; fi ;; esac
      echo "  ⚠ 1–$n"
    done
  fi
  echo "$q  (↑/↓, Enter)"
  local first=1 key rest
  while true; do
    [ $first -eq 1 ] || printf '\033[%dA' "$n"
    first=0
    for ((k = 0; k < n; k++)); do
      if [ $k -eq $i ]; then printf '\r\033[2K\033[7m ❯ %d. %s\033[0m\n' "$((k + 1))" "${labels[k]}"
      else printf '\r\033[2K   %d. %s\n' "$((k + 1))" "${labels[k]}"; fi
    done
    IFS= read -rsn1 key || stopped
    if [ "$key" = $'\033' ]; then
      read -rsn2 rest; key="$key$rest"
    fi
    case "$key" in
      $'\033[A'|k) i=$(( (i - 1 + n) % n )) ;;
      $'\033[B'|j) i=$(( (i + 1) % n )) ;;
      [1-9]) [ "$key" -le "$n" ] && i=$((key - 1)) ;;
      "") eval "$__var=\${keys[i]}"; return ;;           # Enter
    esac
  done
}

# typed RESULT "what" check [default] – only after "other…" (and a domain)
typed() {
  local __var="$1" q="$2" check="$3" def="${4:-}" got
  while true; do
    if [ -n "$def" ]; then printf '  %s [%s – Enter keeps it]: ' "$q" "$def"; else printf '  %s: ' "$q"; fi
    IFS= read -r got || stopped
    [ -z "$got" ] && got="$def"
    if $check "$got"; then eval "$__var=\$got"; return; fi
  done
}
ok_host() { case "$1" in ""|-*|*" "*) echo "  ⚠ as ssh takes it, e.g. pi@kiosk.local"; return 1 ;; esac; }
ok_port() { case "$1" in ""|*[!0-9]*) echo "  ⚠ a number"; return 1 ;; esac
            [ "$1" -ge 1 ] && [ "$1" -le 65535 ] || { echo "  ⚠ 1–65535"; return 1; }; }
ok_path() { case "$1" in /*|"~"*) return 0 ;; esac; echo "  ⚠ a full path"; return 1; }

echo "PyTV clone – copy one machine's channels to another, so both play in step."
echo "(Ctrl-C stops at any point; nothing changes until you pick yes at the end.)"
echo

# The questions, each its own step: asked in turn, then again from the plan
# ("change …") or after a failed login, the answers so far the defaults.
ask_direction() {
  menu direction "Which way?" "${direction:-pull}" \
    pull "this machine RECEIVES (run it on the new machine)" \
    push "this machine SENDS (run it on the machine that has the channels)"
}

hosts=()                                                # the machines in ~/.ssh/config
if [ -r "$HOME/.ssh/config" ]; then
  while read -r -a words; do                            # (an array: "Host *" is never expanded)
    case "${words[0]:-}" in [Hh][Oo][Ss][Tt])
      for h in "${words[@]:1}"; do
        case "$h" in *[*?!]*) ;; *) case " ${hosts[*]-} " in *" $h "*) ;; *) hosts+=("$h") ;; esac ;; esac
      done ;;
    esac
  done < "$HOME/.ssh/config"
fi
ask_host() {
  local other opts=() title h known=0
  [ "$direction" = pull ] && other=sending || other=receiving
  for h in ${hosts[@]+"${hosts[@]}"}; do opts+=("$h" "$h"); [ "$h" = "$host" ] && known=1; done
  # one typed before: offered as itself (picked again, or other… to type it anew)
  [ -n "$host" ] && [ $known -eq 0 ] && opts=("$host" "$host (as typed)" ${opts[@]+"${opts[@]}"})
  title="The $other machine"; [ ${#hosts[@]} -eq 0 ] && title="$title (none in ~/.ssh/config)"
  menu host "$title" "${host:-${hosts[0]:-}}" ${opts[@]+"${opts[@]}"} "@other" "other… (type user@host)"
  [ "$host" = "@other" ] && typed host "user@host" ok_host
}
ask_port() {
  local opts=()
  [ -n "$port" ] && [ "$port" != 22 ] && opts=("$port" "$port (as typed)")
  menu port "Its ssh port" "${port:-22}" 22 "22 – the usual (or as ~/.ssh/config says)" \
    ${opts[@]+"${opts[@]}"} "@other" "other… (type it)"
  [ "$port" = "@other" ] && typed port "port" ok_port
}
# what to bring: $1 "again" asks what the command line gave too
ask_what() {
  local again="${1:-}"
  { [ -n "$again" ] || [ -z "$what" ]; } && menu what "What should it bring?" "${what:-web}" \
    web "a web server: what the browser player sends (copies up to the best picture)" \
    local "a machine for the local player (a kiosk, a Pi): every size, or one quality only" \
    everything "everything – every original, every copy, the static video: an exact copy (web server, kiosk, backup)" \
    full "the originals only" \
    settings "the channels and settings alone, no videos"
  if [ "$what" = local ]; then
    # one size: one file a video – the one a player set to that size plays (that size's copy,
    # else the next smaller; the original where it's no bigger)
    { [ -n "$again" ] || [ -z "$quality" ]; } && menu quality "Which quality to bring?" \
      "${quality:-all}" \
      all "every size – all originals and copies: it can play at any setting (the most to send)" \
      1080 "1080p only – one file a video" 720 "720p only – one file a video" \
      480 "480p only – one file a video: a Raspberry Pi" 360 "360p only – one file a video: a small, weak machine" \
      180 "180p only – one file a video"
  else
    quality=""
  fi
  # the originals too? (web and local up to a size bring copies; the rest has them already)
  if [ "$what" = web ] || { [ "$what" = local ] && [ "$quality" != all ]; }; then
    { [ -n "$again" ] || [ -z "$with_orig" ]; } && menu with_orig "Bring the original files as well?" \
      "${with_orig:-no}" \
      no "no – only what plays there (far less to send)" \
      yes "yes – every original too: that machine can serve them, make its own copies, keep a backup"
  else
    with_orig=""
  fi
}
ask_originals() {
  local opts=()
  [ "$what" = settings ] && return 0
  [ -n "$originals" ] && opts=("$originals" "$originals (as typed)")
  menu originals "Where the originals go on the receiving machine" "$originals" "" "where the last clone put them – else its movies/library (the usual)" \
    ${opts[@]+"${opts[@]}"} "@other" "other… (type a folder)"
  [ "$originals" = "@other" ] && typed originals "folder" ok_path
}
# after the clone: running by itself – the web server (and how it is reached) and/or autostart;
# asked with the rest, so nothing is asked once the work has begun
then="" how="" d="" lg=""
ask_then() {
  local def
  [ "$direction" = pull ] && recv="this machine" || recv="$host"
  case "$what" in web) def=server ;; local|full) def=autostart ;; everything) def=both ;; *) def=none ;; esac
  menu then "After the clone, set $recv up to run by itself?" "${then:-$def}" \
    server "the web server – setup_server.sh: the web player as a service, nginx" \
    autostart "autostart – the local player starts with the desktop, and again if it stops" \
    both "both" \
    none "nothing more (already set up, or later)"
  if [ "$then" = server ] || [ "$then" = both ]; then
    menu how "How is the web server reached?" "${how:-domain}" \
      domain "with a domain… (type it; its certificate with certbot)" ip "by its address (no domain, http only)"
    [ "$how" = domain ] && typed d "domain, e.g. tv.example.com" ok_host "$d"
  fi
  if [ "$then" = autostart ] || [ "$then" = both ]; then
    menu lg "Log the desktop in by itself at boot (a Raspberry Pi; sudo asks)?" "${lg:-yes}" \
      yes "yes – it plays after a power cut, nobody logs in" no "no – someone logs in"
  fi
}
# the steps after the clone, from the answers
make_steps() {
  steps=() plan_then=""
  [ "$direction" = pull ] && recv="this machine" || recv="$host"
  if [ "$then" = server ] || [ "$then" = both ]; then
    steps+=(--server)
    if [ "$how" = domain ]; then steps+=(--domain "$d"); plan_then="the web server at $d"
    else plan_then="the web server by its address"; fi
  fi
  if [ "$then" = autostart ] || [ "$then" = both ]; then
    steps+=(--autostart)
    [ "$lg" = yes ] && steps+=(--login)
    plan_then="${plan_then:+$plan_then, }autostart$( [ "$lg" = yes ] && echo ' (logs in by itself)')"
  fi
}

[ -n "$direction" ] || ask_direction
[ -n "$host" ] || ask_host
[ -n "$port" ] || ask_port
ask_what
[ $originals_set -eq 1 ] || ask_originals
ask_then

# the plan – right?  else change any part of it, then it is shown again
while true; do
  make_steps
  echo
  echo "── the plan ──"
  echo "  $direction: $( [ "$direction" = pull ] && echo "from $host to this machine" || echo "from this machine to $host" )$( [ -n "$port" ] && [ "$port" != 22 ] && echo " (port $port)")"
  echo "  bring: $what$( [ -n "$quality" ] && { [ "$quality" = all ] && echo ' (every size)' || echo " (${quality}p only – one file a video)"; })$( [ "$with_orig" = yes ] && echo ', every original too')$( [ -n "$originals" ] && echo ", the originals to $originals")"
  echo "  then: ${plan_then:-nothing more}"
  [ $assume_yes -eq 1 ] && break
  menu ok "Is this right?" go \
    go "yes – log in and look (nothing changes yet)" \
    machine "change the way, the machine or its port" \
    what "change what it brings, or where the originals go" \
    after "change what is set up after the clone" \
    stop "stop – nothing changed"
  case "$ok" in
    go) break ;;
    machine) ask_direction; ask_host; ask_port ;;
    what) ask_what again; ask_originals ;;
    after) ask_then ;;
    stop) echo "nothing changed"; exit 0 ;;
  esac
done

# the run's one ssh login: a private socket folder, closed at the end;
# if it fails: change the machine or the port, or try again
base_ssh="$ssh_cmd"
mux="$(mktemp -d /tmp/pytv-ssh-XXXXXX)"
cleanup() { $shared -O exit "$host" >/dev/null 2>&1; rm -rf "$mux"; }
trap 'cleanup; stopped' INT
trap cleanup EXIT
while true; do
  ssh_cmd="$base_ssh"
  [ -n "$port" ] && [ "$port" != 22 ] && ssh_cmd="$ssh_cmd -p $port"
  shared="$ssh_cmd -o ControlPersist=yes -o ControlPath=$mux/%C"
  echo
  echo "logging in to $host (once, for the look and the clone) …"
  # ssh's errors kept to pick the likely fix (its password prompt is on the terminal)
  if $shared -o ControlMaster=yes -N -f "$host" 2>"$mux/err"; then break; fi
  cat "$mux/err" >&2
  echo "⚠ can't log in to $host$( [ -n "$port" ] && [ "$port" != 22 ] && echo " (port $port)")" >&2
  [ $assume_yes -eq 1 ] && exit 2
  case "$(cat "$mux/err")" in
    *"resolve host"*|*"not known"*|*"Name or service"*) fix=host ;;
    *refused*|*"timed out"*|*"No route"*|*unreachable*) fix=port ;;
    *) fix=again ;;
  esac
  menu fix "What now?" "$fix" \
    host "change the machine (now $host)" \
    port "change the port (now ${port:-22})" \
    again "try again as it is (a password mistyped, the network back)" \
    stop "stop – nothing changed"
  case "$fix" in
    host) ask_host ;;
    port) ask_port ;;
    stop) echo "nothing changed"; exit 2 ;;
  esac
done

args=("$direction" "$host" --ssh "$shared -o ControlMaster=auto" --no-share)
[ -n "$repo" ] && args+=(--remote-repo "$repo")
case "$what" in
  settings) args+=(--preset web --no-media) ;;
  local) args+=(--preset local); [ -n "$quality" ] && [ "$quality" != all ] && args+=(--quality "$quality") ;;
  *) args+=(--preset "$what") ;;
esac
[ -n "$originals" ] && args+=(--originals-to "$originals")
[ "$with_orig" = yes ] && args+=(--originals)
[ -n "$movies" ] && args+=(--movies "$movies")
[ -n "$remote_movies" ] && args+=(--remote-movies "$remote_movies")

# is the receiving machine set up?  offer what is missing
echo
echo "── checking both machines ──"
"${TOOL[@]}" "${args[@]}" --check
rc=$?
while [ $rc -ne 0 ]; do
  case $rc in
    3) menu go "PyTV isn't on $host. Install it there?" yes \
         yes "yes – copy PyTV there (this commit) and run its bootstrap.sh (sudo asks its password there)" \
         no "no – stop here"
       [ "$go" = yes ] || { echo "nothing changed"; exit 0; }
       "${TOOL[@]}" "${args[@]}" --install --check ;;
    4) if [ "${boots:-0}" -eq 0 ]; then
         menu go "PyTV on $recv isn't set up. Run its bootstrap.sh now?" yes \
           yes "yes – bootstrap.sh (sudo asks its password)" no "no – stop here"
       else                                             # it ran, and still: not the same offer blindly
         echo
         menu go "bootstrap.sh ran, but $recv still isn't set up – the ⚠ above says what's missing." no \
           no "stop here – fix that, then run the wizard again" yes "run bootstrap.sh again"
       fi
       [ "$go" = yes ] || { echo "nothing changed"; exit 0; }
       boots=$(( ${boots:-0} + 1 ))
       "${TOOL[@]}" "${args[@]}" --install --bootstrap --check ;;
    5) break ;;                                         # the web server: set up after the clone, if picked
    *) echo; echo "it stopped (above) – nothing changed"; exit 2 ;;
  esac
  rc=$?
  # this machine's .venv made just now: the rest runs in it
  [ "$PY" != "$ROOT/.venv/bin/python" ] && [ -x "$ROOT/.venv/bin/python" ] && \
    PY="$ROOT/.venv/bin/python" && TOOL=("$PY" "$ROOT/utilities/pytv_clone.py")
done

echo
echo "── the look: nothing changes yet ──"
printf '$ pytv_clone.py'; printf ' %q' "${args[@]}"; printf '\n\n'
"${TOOL[@]}" "${args[@]}"
if [ $? -eq 2 ]; then echo; echo "it stopped (above) – nothing changed"; exit 2; fi

if [ $assume_yes -eq 0 ]; then
  echo
  menu go "Clone for real now?" no yes "yes – clone" no "no – stop here"
  if [ "$go" != yes ]; then echo "not cloned – nothing changed"; exit 0; fi
  menu clean "Remove the staging folders (.pytv-clone) afterwards?" yes yes "yes" no "no – keep them"
else
  clean=yes
fi
echo
echo "── cloning ──"
extra=(--apply); [ "$clean" = yes ] && extra+=(--clean)
"${TOOL[@]}" "${args[@]}" "${extra[@]}"
rc=$?
if [ $rc -eq 2 ]; then
  [ ${#steps[@]} -gt 0 ] && echo "(the clone stopped: $plan_then not set up)"
  exit 2
fi
[ ${#steps[@]} -eq 0 ] && exit $rc

echo
echo "── setting $recv up: $plan_then ──"
"${TOOL[@]}" "${args[@]}" "${steps[@]}" --check
case $? in 0|5) exit $rc ;; *) exit 2 ;; esac
