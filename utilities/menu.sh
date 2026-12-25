# menu.sh – questions for the scripts here (sourced: clone_wizard.sh,
# get_updates.sh, which define stopped()).  bash 3.2 and up.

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
