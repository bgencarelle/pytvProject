# leave_envs.sh – sourced by PyTV's scripts (bootstrap.sh, runPytv.sh,
# utilities/clone_wizard.sh): an active conda environment or another venv
# is left out for the script's run, so PyTV uses its own .venv (built from
# the system's Python, which has GStreamer's bindings) – never conda's
# python3, or a venv's.  The shell it was started from is not changed.
#
#     . utilities/leave_envs.sh        # (bash 3.2 and up)
#
# Takes out: that environment's folders from PATH (a conda install's
# bin/condabin too), VIRTUAL_ENV, CONDA_*, PYTHONHOME, PYTHONPATH.  Says so,
# once, if there was one.

pytv_leave_envs() {
  local was="" keep="" d root=""
  # (PyTV's own .venv, activated by hand: left too – runPytv.sh activates it – but not worth a word)
  [ -n "${VIRTUAL_ENV:-}" ] && [ ! -f "${VIRTUAL_ENV%/.venv}/main.py" ] && was="the venv $VIRTUAL_ENV"
  if [ -n "${CONDA_PREFIX:-}" ] || [ -n "${CONDA_EXE:-}" ]; then
    root="${CONDA_EXE:+${CONDA_EXE%/bin/conda}}"; root="${root:-${CONDA_PREFIX%/envs/*}}"
    [ -n "${CONDA_PREFIX:-}" ] && was="${was:+$was, }conda (${CONDA_DEFAULT_ENV:-$CONDA_PREFIX})"
  fi
  [ -n "${PYTHONHOME:-}${PYTHONPATH:-}" ] && was="${was:+$was, }PYTHONHOME/PYTHONPATH"
  [ -z "$was" ] && [ -z "${VIRTUAL_ENV:-}" ] && return 0
  local IFS=:
  for d in $PATH; do
    case "$d" in
      "") continue ;;
      "${VIRTUAL_ENV:-/nonexistent-venv}"/*) continue ;;
      "${CONDA_PREFIX:-/nonexistent-conda}"/*) continue ;;
    esac
    if [ -n "$root" ]; then
      case "$d" in "$root"/bin|"$root"/condabin|"$root"/envs/*) continue ;; esac
    fi
    keep="${keep:+$keep:}$d"
  done
  PATH="$keep"
  export PATH
  unset VIRTUAL_ENV CONDA_PREFIX CONDA_DEFAULT_ENV CONDA_SHLVL CONDA_PROMPT_MODIFIER CONDA_PYTHON_EXE \
        CONDA_EXE _CE_M _CE_CONDA PYTHONHOME PYTHONPATH
  [ -n "$was" ] && echo "(left out for this run: $was – PyTV uses its own .venv)"
  return 0
}
pytv_leave_envs
