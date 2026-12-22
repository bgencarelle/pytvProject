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
# sends), a machine for the local player (a kiosk, a Pi: all files or up
# to a max quality), the originals, or the settings alone – and where the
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
# by itself on a Raspberry Pi).  A summary of the plan comes before the login.
#
# ssh logs in once for the whole wizard – a key, or the password at ssh's
# own prompt (never seen or kept here) – and the look and the clone both go
# over that connection, closed when the wizard ends.
#
# Anything given on the command line isn't asked (scripts, tests):
#   --direction pull|push  --host user@host  --port N  --what web|local|full|settings
#   --quality all|1080|720|480|360|180  --originals  --remote-repo PATH  --originals-to DIR
#   --ssh "ssh -i key"  --movies DIR  --remote-movies DIR  --yes
# Not at a terminal, a menu takes the option's number or name, one per line.
# (bash 3.2 and up: macOS too.)

set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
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
    -h|--help) sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

# typed RESULT "what" check – only after "other…"
typed() {
  local __var="$1" q="$2" check="$3" got
  while true; do
    printf '  %s: ' "$q"
    IFS= read -r got || stopped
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

[ -n "$direction" ] || menu direction "Which way?" pull \
  pull "this machine RECEIVES (run it on the new machine)" \
  push "this machine SENDS (run it on the machine that has the channels)"
[ "$direction" = pull ] && other=sending || other=receiving

if [ -z "$host" ]; then
  hosts=()
  if [ -r "$HOME/.ssh/config" ]; then
    while read -r -a words; do                          # (an array: "Host *" is never expanded)
      case "${words[0]:-}" in [Hh][Oo][Ss][Tt])
        for h in "${words[@]:1}"; do
          case "$h" in *[*?!]*) ;; *) case " ${hosts[*]-} " in *" $h "*) ;; *) hosts+=("$h") ;; esac ;; esac
        done ;;
      esac
    done < "$HOME/.ssh/config"
  fi
  opts=()
  for h in ${hosts[@]+"${hosts[@]}"}; do opts+=("$h" "$h"); done
  title="The $other machine"; [ ${#hosts[@]} -eq 0 ] && title="$title (none in ~/.ssh/config)"
  menu host "$title" "${hosts[0]:-}" ${opts[@]+"${opts[@]}"} "@other" "other… (type user@host)"
  [ "$host" = "@other" ] && typed host "user@host" ok_host
fi

if [ -z "$port" ]; then
  menu port "Its ssh port" 22 22 "22 – the usual (or as ~/.ssh/config says)" "@other" "other… (type it)"
  [ "$port" = "@other" ] && typed port "port" ok_port
fi

[ -n "$what" ] || menu what "What should it bring?" web \
  web "a web server: what the browser player sends (copies up to the best picture)" \
  local "a machine for the local player (a kiosk, a Pi): all files, or up to a max quality" \
  full "the originals only" \
  settings "the channels and settings alone, no videos"


if [ "$what" = local ] && [ -z "$quality" ]; then
  menu quality "Max quality to bring (the less, the less to send)" all \
    all "all – every original and copy: plays any size" \
    1080 "1080p" 720 "720p" 480 "480p – a Raspberry Pi" 360 "360p – a small, weak machine" 180 "180p"
fi

# the originals too? (web and local up to a size bring copies; the rest has them already)
if [ -z "$with_orig" ] && { [ "$what" = web ] || { [ "$what" = local ] && [ "$quality" != all ]; }; }; then
  menu with_orig "Bring the original files as well?" no \
    no "no – only what plays there (far less to send)" \
    yes "yes – every original too: that machine can serve them, make its own copies, keep a backup"
fi

if [ $originals_set -eq 0 ] && [ "$what" != settings ]; then
  menu originals "Where the originals go on the receiving machine" "" "" "its movies/library – the usual" \
    "@other" "other… (type a folder)"
  [ "$originals" = "@other" ] && typed originals "folder" ok_path
fi

# after the clone: running by itself – the web server (and how it is reached) and/or autostart;
# asked now, with the rest, so nothing is asked once the work has begun
[ "$direction" = pull ] && recv="this machine" || recv="$host"
case "$what" in web) def=server ;; local|full) def=autostart ;; *) def=none ;; esac
menu then "After the clone, set $recv up to run by itself?" "$def" \
  server "the web server – setup_server.sh: the web player as a service, nginx" \
  autostart "autostart – the local player starts with the desktop, and again if it stops" \
  both "both" \
  none "nothing more (already set up, or later)"
steps=() plan_then=""
if [ "$then" = server ] || [ "$then" = both ]; then
  menu how "How is the web server reached?" domain \
    domain "with a domain… (type it; its certificate with certbot)" ip "by its address (no domain, http only)"
  steps+=(--server)
  if [ "$how" = domain ]; then
    typed d "domain, e.g. tv.example.com" ok_host; steps+=(--domain "$d"); plan_then="the web server at $d"
  else
    plan_then="the web server by its address"
  fi
fi
if [ "$then" = autostart ] || [ "$then" = both ]; then
  steps+=(--autostart)
  menu lg "Log the desktop in by itself at boot (a Raspberry Pi; sudo asks)?" yes \
    yes "yes – it plays after a power cut, nobody logs in" no "no – someone logs in"
  [ "$lg" = yes ] && steps+=(--login)
  plan_then="${plan_then:+$plan_then, }autostart${lg:+$( [ "$lg" = yes ] && echo ' (logs in by itself)')}"
fi

echo
echo "── the plan ──"
echo "  $direction: $( [ "$direction" = pull ] && echo "from $host to this machine" || echo "from this machine to $host" )"
echo "  bring: $what${quality:+ (max quality $quality)}$( [ "$with_orig" = yes ] && echo ', every original too')"
echo "  then: ${plan_then:-nothing more}"

# the run's one ssh login: a private socket folder, closed at the end
[ -n "$port" ] && [ "$port" != 22 ] && ssh_cmd="$ssh_cmd -p $port"
mux="$(mktemp -d /tmp/pytv-ssh-XXXXXX)"
shared="$ssh_cmd -o ControlPersist=yes -o ControlPath=$mux/%C"
cleanup() { $shared -O exit "$host" >/dev/null 2>&1; rm -rf "$mux"; }
trap 'cleanup; stopped' INT
trap cleanup EXIT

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

echo
echo "logging in to $host (once, for the look and the clone) …"
if ! $shared -o ControlMaster=yes -N -f "$host"; then
  echo "⚠ can't log in to $host" >&2
  exit 2
fi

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
    4) menu go "PyTV on $recv isn't set up. Run its bootstrap.sh now?" yes \
         yes "yes – bootstrap.sh (sudo asks its password)" no "no – stop here"
       [ "$go" = yes ] || { echo "nothing changed"; exit 0; }
       "${TOOL[@]}" "${args[@]}" --install --bootstrap --check ;;
    5) break ;;                                         # the web server: set up after the clone, if picked
    *) echo; echo "it stopped (above) – nothing changed"; exit 2 ;;
  esac
  rc=$?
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
