#!/bin/bash
#
# backup.sh – back up a PyTV library, and bring a backup back.  Interactive:
#
#   bash backup.sh                       # asks what to do
#   bash backup.sh --movies /srv/films   # another library than the service's
#   bash backup.sh --to /mnt/usb         # where backups go (and are looked for);
#                                        # else pytv-backups beside the videos' folder
#   sudo bash backup.sh --nightly on     # the settings, every night by itself (off: no more);
#                                        # the last 14 stay, others are never deleted
#   bash backup.sh --settings-now        # what it runs: no questions
#
# What it can do:
#
#   1  Settings only – a small pytv-settings-<computer>-<date>.tar.gz:
#      movies/pytv.json (looks, guide, presets, names and phrases, groups,
#      card templates …), movies/channels.json (every channel, hidden ones
#      too), the library's links to the videos' folders, card pictures,
#      fonts and sounds, and the videos' captions (.srt).  No videos.
#   2  Settings and the videos – the same, and pytv-videos-<…>.tar beside
#      it: every video the channels play (stored in the library, or where
#      its links lead), and movies/static_video.mp4.  Optionally the
#      lighter copies too (utilities/web_copies.py can make them again).
#   3  Import settings – from a settings backup, into this library: all of
#      it, only the site settings (pytv.json, fonts, sounds) or only the
#      channels.  The settings there now are backed up first.  Backups
#      from before channels.json (with channel folders) work too.
#   4  Put the videos back – from a videos backup, each to where it was;
#      a file already there is kept.
#
# A .tar is an archive like a zip: it keeps links as links, very large
# files and owners, and every Linux and Mac (and Windows 10 and later, or
# 7-Zip) opens it.  Run it as the user the library belongs to (the one
# pytv-web runs as), or with sudo to put files back outside the library;
# what it brings back then belongs to the library's owner.
# Nothing is pushed anywhere: the backups are files on this computer – copy
# them off it yourself (rsync, a USB disk …).

if [ "$(uname -s)" = Darwin ]; then      # (Apple's bash and tools are too different)
    echo "backup.sh runs on Linux only. Nothing was changed."
    echo "On a Mac, open the setup page:  .venv/bin/python configure.py"
    echo "Then: Look & fonts, Copy channels. It saves the channels and settings as one file."
    exit 1
fi

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MOVIES=""
OUT=""
MODE=ask                       # now: --settings-now; on, off: --nightly
KEEP=14                        # nightly backups that stay
UNITS="${PYTV_UNITS:-/etc/systemd/system}"        # (another folder: the tests)
usage() { sed -n '3,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [ "$#" -gt 0 ]; do
    case "$1" in
        --movies)   [ "$#" -ge 2 ] || usage 2; MOVIES="$2"; shift 2 ;;
        --movies=*) MOVIES="${1#*=}"; shift ;;
        --to)       [ "$#" -ge 2 ] || usage 2; OUT="$2"; shift 2 ;;
        --to=*)     OUT="${1#*=}"; shift ;;
        --settings-now) MODE=now; shift ;;
        --nightly)  case "${2:-}" in on|off) MODE="$2" ;; *) usage 2 ;; esac; shift 2 ;;
        -h|--help)  usage 0 ;;
        *)          echo "Unknown option: $1" >&2; usage 2 ;;
    esac
done

say()  { printf '%s\n' "$*"; }
warn() { printf '  ! %s\n' "$*" >&2; }
die()  { printf 'Error: %s\n' "$*" >&2; exit 1; }
ask()  { local a; read -r -p "$1 " a || true; printf '%s' "${a:-$2}"; }   # ask "question" default
yes_no() {   # yes_no "question" y|n
    local a; a="$(ask "$1 [$( [ "$2" = y ] && echo Y/n || echo y/N )]" "$2")"
    case "$a" in [yY]*) return 0 ;; *) return 1 ;; esac
}
human() { numfmt --to=iec --suffix=B "${1:-0}" 2>/dev/null || echo "${1:-0} bytes"; }

[ "$MODE" != ask ] || [ -t 0 ] || die "this script asks questions: run it in a terminal"
command -v tar >/dev/null || die "tar is not installed"

# ── the library: as the service has it, PYTV_MOVIES_PATH, or ./movies ──────
if [ -z "$MOVIES" ] && command -v systemctl >/dev/null 2>&1; then
    MOVIES="$(systemctl cat pytv-web 2>/dev/null | sed -n 's/^ExecStart=.*--movies[ =]\([^ ]*\).*/\1/p' | tail -1 || true)"
fi
MOVIES="${MOVIES:-${PYTV_MOVIES_PATH:-movies}}"
case "$MOVIES" in /*) ;; *) MOVIES="$PROJECT_DIR/$MOVIES" ;; esac
[ -d "$MOVIES" ] || die "no library at $MOVIES (give it with --movies DIR)"
M="$(cd "$MOVIES" && pwd -P)"                 # its real path: links are resolved against it
[ "$M" != / ] || die "the library can't be / itself"
PY="$PROJECT_DIR/.venv/bin/python"; [ -x "$PY" ] || PY=python3
channels() { "$PY" -B "$PROJECT_DIR/utilities/channels_backup.py" "$@"; }
OWNER="$(stat -c %u:%g "$M")"


VID='.*\.\(mkv\|mp4\|mov\|avi\|webm\|flv\)'                       # as channel_manager.py
SMALL='.*\.\(srt\|vtt\|png\|jpe?g\|webp\|gif\|ttf\|otf\|ogg\|wav\|mp3\|m4a\|flac\)'
STAMP="$(date +%Y%m%d-%H%M)"
HOST="$(hostname -s 2>/dev/null || echo pytv)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

inside() { case "$1/" in "$M"/*) return 0 ;; *) return 1 ;; esac; }
is_video() { [[ "${1,,}" =~ \.(mkv|mp4|mov|avi|webm|flv)$ ]]; }
# a regex for tar's --transform (sed): the path, its special characters escaped
re_esc()  { printf '%s' "$1" | sed -e 's/[]\[\\.*^$,]/\\&/g'; }
rep_esc() { printf '%s' "$1" | sed -e 's/[\\&,]/\\&/g'; }

# the copies' folder (utilities/web_copies.py), if any: left out unless asked
COPIES=""
for c in "$M/.web" "$M/pytv-copies" "$M/.pytv-copies"; do
    if [ -d "$c" ]; then COPIES="$(cd "$c" && pwd -P)"; break; fi
done
# everything in the library but the copies and the "a Save happened" stamps
# (a folder it may not read is said and passed over)
lib_find() {
    find "$M" \( -path "$M/pytv-copies" -o -path "$M/.pytv-copies" -o -name '.pytv-moving-*' \
                 -o -name '.pytv-changed' -o -name '.pytv-loaded' -o -path "$M/.channels" \) -prune -o "$@" || true
}
# the channels' videos outside the library, and where its other links lead (the
# library's own lead to whole folders: only what is played counts there)
outside_targets() {
    while IFS= read -r -d '' t; do inside "$t" || printf '%s\0' "$t"; done < "$PLAYED"
    lib_find -type l ! -path "$M/.web" ! -path "$M/library/*" ! -path "$M/chan_*" ! -path "$M/hidden/*" -print0 | while IFS= read -r -d '' l; do
        t="$(readlink -f -- "$l" 2>/dev/null)" || continue
        if [ -e "$t" ] && ! inside "$t"; then printf '%s\0' "$t"; fi
    done
}
# a video's captions: name.srt, name.<lang>.srt, beside it or in subs/
srts_of() {
    local d n f; d="$(dirname -- "$1")"; n="$(basename -- "$1")"; n="${n%.*}"
    shopt -s nullglob
    for f in "$d/$n".[sS][rR][tT] "$d/$n".*.[sS][rR][tT] "$d/subs/$n".[sS][rR][tT] "$d/subs/$n".*.[sS][rR][tT]; do
        printf '%s\0' "$f"
    done
    shopt -u nullglob
}

# ── the lists: absolute paths, NUL-separated ────────────────────────────────
old_cards() {        # card pictures the channel folders of before link to
    lib_find -type l \( -path "$M/chan_*" -o -path "$M/hidden/*" \) -print0 | while IFS= read -r -d '' l; do
        t="$(readlink -f -- "$l" 2>/dev/null)" || continue
        if [ -f "$t" ] && ! inside "$t" && ! is_video "$t"; then printf '%s\0' "$t"; fi
    done
}
settings_list() {    # the library without its videos, and small files outside it
    if [ -f "$M/channels.json" ]; then      # (the channel folders of before: only captions stored in them)
        lib_find \( -path "$M/chan_*" -o -path "$M/hidden" -o -path "$M/hidden/*" \) \( -type f \( -iname '*.srt' -o -iname '*.vtt' \) -print0 -o -true \) \
            -o \( -type l -o -type d -o \( -type f ! -iregex "$VID" \) \) -print0
    else
        lib_find \( -type l -o -type d -o \( -type f ! -iregex "$VID" \) \) -print0
        old_cards
    fi
    outside_targets | while IFS= read -r -d '' t; do
        if [ -d "$t" ]; then find "$t" -type f -iregex "$SMALL" -print0 || true
        elif is_video "$t"; then srts_of "$t"
        else printf '%s\0' "$t"; fi
    done
}
videos_list() {      # every video the library plays (and the copies, if $1)
    lib_find -type f -iregex "$VID" -print0
    outside_targets | while IFS= read -r -d '' t; do
        if [ -d "$t" ]; then find "$t" -type f -iregex "$VID" -print0 || true
        elif is_video "$t"; then printf '%s\0' "$t"; fi
    done
    if [ "${1:-}" = copies ] && [ -n "$COPIES" ]; then find "$COPIES" -type f -print0 || true; fi
}

# tar members: the library under library/, everything else under outside/
# (its whole path), the note about the backup as pytv-backup.txt
MRE="$(re_esc "${M#/}")"
TRE="$(re_esc "${TMP#/}")"
PACK=(--transform 's,^,outside/,S'
      --transform "s,^outside/${MRE}\$,library,S"
      --transform "s,^outside/${MRE}/,library/,S"
      --transform "s,^outside/${TRE}/pytv-backup\\.txt\$,pytv-backup.txt,S"
      --transform "s,^outside/${TRE}/pytv-links\$,pytv-links,S")
make_tar() {   # make_tar list-file archive [z]
    local rc=0
    sed -z 's,^/,,' "$1" | sort -zu > "$1.rel"
    tar "-c${3:-}f" "$2.part" -C / --no-recursion --null -T "$1.rel" "${PACK[@]}" || rc=$?
    # 1: a file changed while it was read (a log …) – the archive is still good
    [ "$rc" -le 1 ] || { rm -f "$2.part"; die "tar failed ($rc) – nothing was written"; }
    mv "$2.part" "$2"
}
size_of() { if [ -s "$1" ]; then du -cb --files0-from="$1" 2>/dev/null | tail -1 | cut -f1; else echo 0; fi; }

note() {   # the note in a settings backup
    {
        say "PyTV settings backup"
        say "made:     $(date '+%Y-%m-%d %H:%M %Z')"
        say "computer: $HOST"
        say "library:  $M"
        say "code:     $(git -C "$PROJECT_DIR" log -1 --format='%h %s' 2>/dev/null || echo '?')"
        say "videos:   $1"
    } > "$TMP/pytv-backup.txt"
}

backup_settings() {   # backup_settings name-prefix "videos line" → prints the file
    local f="$OUT/$1-$HOST-$STAMP.tar.gz"
    note "$2"
    # the library's links, as a list too (path, where it leads): an import
    # makes them from it, so it doesn't depend on how tar unpacks links
    lib_find -type l -printf '%P\0%l\0' > "$TMP/pytv-links"
    settings_list > "$TMP/s.list"
    printf '%s\0' "$TMP/pytv-backup.txt" "$TMP/pytv-links" >> "$TMP/s.list"
    make_tar "$TMP/s.list" "$f" z
    printf '%s' "$f"
}

do_backup() {   # $1 = videos too
    mkdir -p "$OUT" || die "can't make $OUT"
    own "$OUT"
    local copies="" vf="" vsize=0 free
    if [ "$1" = yes ]; then
        if [ -n "$COPIES" ] && yes_no "Also the lighter copies in $COPIES? (utilities/web_copies.py can make them again)" n; then
            copies=copies
        fi
        say "Finding the videos…"
        videos_list "$copies" | sort -zu > "$TMP/v.list"
        vsize="$(size_of "$TMP/v.list")"
        free="$(df -B1 --output=avail "$OUT" | tail -1 | tr -d ' ')"
        say "  $(tr -cd '\0' < "$TMP/v.list" | wc -c) video file(s), $(human "$vsize"); free in $OUT: $(human "$free")"
        while [ "$vsize" -gt "$free" ]; do      # too little room: somewhere else?
            warn "not enough room in $OUT"
            local o; o="$(ask "Where instead? (a folder, e.g. on a bigger disk; empty: stop)" "")"
            [ -n "$o" ] || die "nothing backed up"
            mkdir -p -- "$o" || continue
            rmdir -- "$OUT" 2>/dev/null || true       # the one made for nothing, if empty
            OUT="$(cd "$o" && pwd)"; own "$OUT"
            free="$(df -B1 --output=avail "$OUT" | tail -1 | tr -d ' ')"
            say "  free in $OUT: $(human "$free")"
        done
        vf="$OUT/pytv-videos-$HOST-$STAMP.tar"
    fi
    say "Backing up the settings…"
    local vline="not in this backup"
    if [ -n "$vf" ]; then vline="$(basename "$vf")"; fi
    local sf; sf="$(backup_settings pytv-settings "$vline")"
    say "  $sf ($(human "$(stat -c %s "$sf")"))"
    if [ -n "$vf" ]; then
        say "Backing up the videos (this takes a while)…"
        make_tar "$TMP/v.list" "$vf"
        say "  $vf ($(human "$(stat -c %s "$vf")"))"
    fi
    say ""
    say "Done.  Copy the backup off this computer, e.g. from your own one:"
    say "  rsync -P '$(whoami)@$HOST:$sf' ."
    local inner
    inner="$(lib_find -type f -iregex "$VID" -print0 | tr -cd '\0' | wc -c)"
    if [ "$1" != yes ] && [ "$inner" -gt 0 ]; then
        say "Note: $inner video(s) are stored in the library itself – a settings"
        say "backup doesn't have them (choose 2 for the videos too)."
    fi
}

pick_backup() {   # pick_backup pattern → prints a file
    local files=() i f
    if [ -d "$OUT" ]; then
        while IFS= read -r -d '' f; do files+=("$f"); done \
            < <(find "$OUT" -maxdepth 1 -type f -name "$1" -printf '%T@\t%p\0' | sort -zrn | cut -z -f2-)
    fi
    if [ "${#files[@]}" -gt 0 ]; then
        say "Backups in $OUT (newest first):" >&2
        for i in "${!files[@]}"; do
            [ "$i" -lt 15 ] || break
            say "  $((i + 1))) $(basename "${files[$i]}")  $(human "$(stat -c %s "${files[$i]}")")" >&2
        done
    fi
    f="$(ask "Which one? (a number, or the path of a backup file)" "1")"
    if [[ "$f" =~ ^[0-9]+$ ]] && [ "$f" -ge 1 ] && [ "$f" -le "${#files[@]}" ]; then f="${files[$((f - 1))]}"; fi
    [ -f "$f" ] || die "no such backup: $f"
    printf '%s' "$(cd "$(dirname -- "$f")" && pwd -P)/$(basename -- "$f")"
}

own_channels() {      # what channels_backup.py wrote
    [ "$(id -u)" -eq 0 ] || return 0
    own "$M/channels.json"; own "$M/library"
    find "$M/library" -type l -exec chown -h "$OWNER" {} + 2>/dev/null || true
    for d in "$M/cards" "$M/.channels"; do [ ! -d "$d" ] || chown -hR "$OWNER" "$d" 2>/dev/null || true; done
}
own() { if [ "$(id -u)" -eq 0 ]; then chown -h "$OWNER" -- "$1" 2>/dev/null || true; fi; }
# one thing from the backup (relative to library/) into the library: links
# are made again, files copied; a real file or folder here is never replaced
# by a link, and no video here is touched
declare -A LINK=()
put() {
    local s="$X/library/$1" d="$M/$1" to=""
    if [ -n "${LINK[$1]+x}" ]; then to="${LINK[$1]}"; elif [ -L "$s" ]; then to="$(readlink -- "$s")"; fi
    if [ -n "$to" ]; then
        if [ -e "$d" ] && [ ! -L "$d" ]; then warn "kept $d – a real file or folder is there"; return; fi
        ln -sfn -- "$to" "$d" && own "$d"
    elif [ -d "$s" ]; then
        if [ ! -d "$d" ]; then
            if [ -L "$d" ] || [ -e "$d" ]; then warn "kept $d – it is not a folder"; return; fi
            mkdir -p -- "$d" && own "$d"
        fi
    else
        if [ -L "$d" ]; then rm -f -- "$d"; fi
        if [ -d "$d" ]; then warn "kept $d – a folder is there"; return; fi
        cp -p -- "$s" "$d" && own "$d"
    fi
}
do_import() {
    local f; f="$(pick_backup 'pytv-settings-*.tar.gz')"
    X="$TMP/x"; mkdir -p "$X"
    tar -xzf "$f" -C "$X" --no-same-owner || die "can't read $f"
    [ -d "$X/library" ] || die "$f is not a PyTV settings backup"
    say ""
    [ -f "$X/pytv-backup.txt" ] && sed 's/^/  /' "$X/pytv-backup.txt"
    if [ -f "$X/pytv-links" ]; then        # the links: only ones inside the library
        local lp lt
        while IFS= read -r -d '' lp && IFS= read -r -d '' lt; do
            case "/$lp/" in */../*|*/./*|//) continue ;; esac
            LINK["$lp"]="$lt"
            mkdir -p -- "$X/library/$(dirname -- "$lp")"
            if [ -L "$X/library/$lp" ] || [ ! -e "$X/library/$lp" ]; then ln -sfn -- "$lt" "$X/library/$lp"; fi
        done < "$X/pytv-links"
    fi
    say ""
    say "Into the library at $M:"
    say "  1) everything: site settings, channels, fonts, sounds"
    say "  2) only the site settings: pytv.json (looks, guide, presets, names …), fonts, sounds"
    say "  3) only the channels (and hidden channels)"
    local scope; scope="$(ask "Which? [1]" 1)"
    case "$scope" in 1|2|3) ;; *) die "1, 2 or 3" ;; esac
    # the site settings in the backup
    local site=() e
    while IFS= read -r -d '' e; do
        e="${e#"$X/library/"}"
        case "$e" in chan_*|hidden|library|cards|channels.json|.channels) ;; *) site+=("$e") ;; esac
    done < <(find "$X/library" -mindepth 1 -maxdepth 1 -print0 | sort -z)
    # channels here the backup doesn't have
    local extra=""
    if [ "$scope" != 2 ]; then extra="$(channels extra "$M" "$X/library")" || die "can't read the backup's channels – nothing changed"; fi
    say "The page's settings are replaced by the backup's: close the setup page now (or reload it afterwards)."
    yes_no "Go ahead?" y || { say "Nothing changed."; return; }
    mkdir -p "$OUT" && own "$OUT"
    say "First, the settings there are now…"
    local before; before="$(backup_settings pytv-settings-before-import "not in this backup")"
    say "  $before"

    local n=0 t p drop=""
    if [ "$scope" != 3 ]; then
        for t in "${site[@]}"; do
            while IFS= read -r -d '' p; do put "${p#"$X/library/"}"; n=$((n + 1)); done < <(find "$X/library/$t" -print0)
        done
    fi
    if [ "$scope" != 2 ] && [ -n "$extra" ]; then
        say "Here, not in the backup:"
        printf '%s\n' "$extra" | sed 's/^/  /'
        if yes_no "Clear them? (their videos stay)" n; then drop=--drop; fi
    fi
    say "  $n item(s) put in place."
    # the small files outside the library (captions, card pictures) that are missing here
    if [ -d "$X/outside" ] && [ "$scope" != 2 ]; then
        local miss=()
        while IFS= read -r -d '' p; do
            [ -e "/${p#"$X/outside/"}" ] || miss+=("$p")
        done < <(find "$X/outside" -type f -print0)
        if [ "${#miss[@]}" -gt 0 ] && yes_no "${#miss[@]} caption / picture file(s) outside the library are missing here – put them back where they were?" y; then
            for p in "${miss[@]}"; do
                t="/${p#"$X/outside/"}"
                if mkdir -p -- "$(dirname -- "$t")" 2>/dev/null && cp -p -- "$p" "$t" 2>/dev/null; then own "$t"
                else warn "can't write $t (run with sudo?)"; fi
            done
        fi
    fi
    if [ "$scope" != 2 ]; then
        # card pictures and what is stored in the library beside the videos, then the channels
        while IFS= read -r -d '' p; do
            t="${p#"$X/library/"}"
            mkdir -p -- "$(dirname -- "$M/$t")" && own "$(dirname -- "$M/$t")"
            put "$t"
        done < <(for t in cards library; do [ ! -d "$X/library/$t" ] || find "$X/library/$t" -type f -print0; done
                 find "$X/library" \( -path "$X/library/chan_*" -o -path "$X/library/hidden/*" \) -type f \( -iname '*.srt' -o -iname '*.vtt' \) -print0)
        channels put "$M" "$X/library" $drop || die "the channels could not be put in place; those there are as they were (undo the rest: import $(basename "$before"))"
        own_channels
    fi
    touch "$M/.pytv-changed" && own "$M/.pytv-changed"     # the player picks it up, as after a Save
    say ""
    say "Imported."
    say "If a player doesn't follow:  sudo systemctl restart pytv-web"
    say "Undo:  import $(basename "$before")"
}

do_videos() {
    local f; f="$(pick_backup 'pytv-videos-*.tar')"
    local MREP; MREP="$(rep_esc "${M#/}")"
    say "Each video goes back where it was; the library's own into $M."
    say "A file already there is kept."
    yes_no "Go ahead?" y || { say "Nothing changed."; return; }
    local rc=0
    tar -xf "$f" -C / --skip-old-files --no-same-owner \
        --transform "s,^library/,${MREP}/," --transform 's,^outside/,,' || rc=$?
    if [ "$(id -u)" -eq 0 ]; then       # the library's own: its owner's again
        tar -tf "$f" | sed -n 's,^library/,,p' | while IFS= read -r p; do own "$M/$p"; done
    fi
    [ "$rc" -eq 0 ] || warn "some files could not be written (tar said $rc) – run with sudo for videos outside the library?"
    touch "$M/.pytv-changed" && own "$M/.pytv-changed"
    say "Done."
}

# the videos the channels play, wherever they are
PLAYED="$TMP/played"
channels files "$M" > "$PLAYED" || warn "the channels can't be read: their videos and captions outside the library are left out"

# where backups go: --to, or pytv-backups beside the media – in the parent of
# the folder the videos are in (where the links lead), on their disk, as
# utilities/web_copies.py puts pytv-copies (beside those, when they are
# there); else beside the library
media_parent() {
    local common="" d
    while IFS= read -r -d '' d; do
        if [ -n "$COPIES" ] && case "$d/" in "$COPIES"/*) true ;; *) false ;; esac; then continue; fi
        if [ -f "$d" ]; then is_video "$d" || continue; d="$(dirname -- "$d")"; fi
        if [ -z "$common" ]; then common="$d"; continue; fi
        while [ "$common" != / ] && case "$d/" in "$common"/*) false ;; *) true ;; esac; do
            common="$(dirname -- "$common")"
        done
    done < <(outside_targets)
    [ -n "$common" ] || return 1
    d="$(dirname -- "$common")"
    # not too high up ("/", "/mnt"), and somewhere we may write
    [ "$(tr -cd / <<< "$d" | wc -c)" -ge 2 ] && [ -w "$d" ] || return 1
    printf '%s' "$d"
}
if [ -z "$OUT" ]; then
    # copies already next to the originals (pytv-copies, on their disk): beside them
    if [ -n "$COPIES" ] && ! inside "$COPIES" && [ "$(basename -- "$COPIES")" = pytv-copies ] && [ -w "$(dirname -- "$COPIES")" ]; then
        OUT="$(dirname -- "$COPIES")/pytv-backups"
    elif p="$(media_parent)"; then OUT="$p/pytv-backups"
    else p="$(dirname -- "$(realpath -s -- "$MOVIES")")"; OUT="${p%/}/pytv-backups"; fi
fi

# ── by itself ───────────────────────────────────────────────────────────────
settings_now() {     # one nightly backup; then the oldest nightly ones go
    local sf old=() n
    if [ -f "$M/channels.json" ]; then           # (looked at first: a good backup is never written over)
        "$PY" -c 'import json, sys; json.load(open(sys.argv[1]))["channels"]' "$M/channels.json" 2>/dev/null \
            || die "$(date '+%Y-%m-%d %H:%M')  channels.json can't be read – no new backup, the older ones stay"
    fi
    mkdir -p "$OUT" || die "can't make $OUT"
    own "$OUT"
    sf="$(backup_settings pytv-settings-nightly "not in this backup")"
    tar -tzf "$sf" >/dev/null || die "$sf can't be read back – the older ones stay"
    own "$sf"
    while IFS= read -r -d '' n; do old+=("$n"); done \
        < <(find "$OUT" -maxdepth 1 -type f -name "pytv-settings-nightly-$HOST-*.tar.gz" -print0 | sort -zr)
    for n in "${old[@]:KEEP}"; do rm -f -- "$n"; done
    say "$(date '+%Y-%m-%d %H:%M')  $sf ($(human "$(stat -c %s "$sf")"))"
}
nightly() {          # on / off: a systemd timer
    local who; who="$(stat -c %U "$M")"
    [ -w "$UNITS" ] || die "this needs sudo:  sudo bash backup.sh --nightly $1"
    if [ "$1" = off ]; then
        systemctl disable --now pytv-backup.timer 2>/dev/null || true
        rm -f "$UNITS/pytv-backup.timer" "$UNITS/pytv-backup.service"
        systemctl daemon-reload
        say "No more nightly backups.  The ones there stay."
        return
    fi
    cat > "$UNITS/pytv-backup.service" <<EOF
[Unit]
Description=PyTV settings backup (backup.sh --settings-now)

[Service]
Type=oneshot
User=$who
WorkingDirectory=$PROJECT_DIR
ExecStart=/bin/bash "$PROJECT_DIR/backup.sh" --settings-now --movies "$M" --to "$OUT"
StandardOutput=append:$PROJECT_DIR/pytv-backup.log
StandardError=append:$PROJECT_DIR/pytv-backup.log
Nice=19
IOSchedulingClass=idle
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
EOF
    cat > "$UNITS/pytv-backup.timer" <<EOF
[Unit]
Description=PyTV settings backup, every night

[Timer]
OnCalendar=*-*-* 03:30
RandomizedDelaySec=10min
Persistent=true

[Install]
WantedBy=timers.target
EOF
    mkdir -p "$OUT" && own "$OUT"
    systemctl daemon-reload
    systemctl enable --now pytv-backup.timer
    say "Every night at about 03:30, into $OUT (the last $KEEP stay)."
    say "The first one now…"
    if systemctl start pytv-backup.service; then say "✓ $(tail -1 "$PROJECT_DIR/pytv-backup.log" 2>/dev/null)"
    else die "that didn't work:  tail $PROJECT_DIR/pytv-backup.log"; fi
}
case "$MODE" in
    now) settings_now; exit ;;
    on|off) nightly "$MODE"; exit ;;
esac

say "PyTV backup"
say "  library: $M"
say "  backups: $OUT"
say ""
say "  1) back up the settings: channels, looks, guide, cards, fonts, sounds (small, no videos)"
say "  2) back up the settings and the videos"
say "  3) import settings from a backup"
say "  4) put videos back from a videos backup"
say "  q) quit"
case "$(ask "Which? [1]" 1)" in
    1) do_backup no ;;
    2) do_backup yes ;;
    3) do_import ;;
    4) do_videos ;;
    *) say "Nothing done." ;;
esac
