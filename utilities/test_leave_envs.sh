#!/usr/bin/env bash
# test_leave_envs.sh – utilities/leave_envs.sh: an active conda / venv left out
# for PyTV's scripts (PATH, CONDA_*, VIRTUAL_ENV, PYTHONPATH).  Exit 0 = pass.
set -u
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
F=$(mktemp -d); mkdir -p $F/miniconda3/bin $F/miniconda3/condabin $F/miniconda3/envs/x/bin $F/myvenv/bin
for d in $F/miniconda3/bin $F/miniconda3/envs/x/bin $F/myvenv/bin; do printf '#!/bin/sh\necho fake\n' > $d/python3; chmod +x $d/python3; done
ok=0; bad=0; t() { if eval "$2"; then echo "  ok    $1"; ok=$((ok+1)); else echo "  FAIL  $1"; bad=$((bad+1)); fi; }
# conda base active
out=$(env -i HOME=$HOME PATH="$F/miniconda3/bin:$F/miniconda3/condabin:/usr/bin:/bin" CONDA_PREFIX=$F/miniconda3 CONDA_EXE=$F/miniconda3/bin/conda CONDA_DEFAULT_ENV=base PYTHONPATH=/x bash -c ". $R/utilities/leave_envs.sh; echo PATH=\$PATH; command -v python3; echo CP=\${CONDA_PREFIX:-} PP=\${PYTHONPATH:-}")
t "conda base: said, its folders out of PATH, python3 the system's, CONDA_/PYTHONPATH unset" '[[ "$out" == *"left out for this run: conda (base)"* && "$out" == *"PATH=/usr/bin:/bin"* && "$out" == *"/usr/bin/python3"* && "$out" == *"CP= PP="* ]]'
# a conda env (base's bin also on PATH)
out=$(env -i HOME=$HOME PATH="$F/miniconda3/envs/x/bin:$F/miniconda3/condabin:$F/miniconda3/bin:/usr/bin:/bin" CONDA_PREFIX=$F/miniconda3/envs/x CONDA_EXE=$F/miniconda3/bin/conda CONDA_DEFAULT_ENV=x bash -c ". $R/utilities/leave_envs.sh; echo PATH=\$PATH")
t "a conda env: it and base both out of PATH" '[[ "$out" == *"PATH=/usr/bin:/bin"* && "$out" == *"conda (x)"* ]]'
# a venv
out=$(env -i HOME=$HOME PATH="$F/myvenv/bin:/usr/bin:/bin" VIRTUAL_ENV=$F/myvenv bash -c ". $R/utilities/leave_envs.sh; echo PATH=\$PATH; echo VE=\${VIRTUAL_ENV:-}")
t "a venv: out of PATH, VIRTUAL_ENV unset" '[[ "$out" == *"the venv $F/myvenv"* && "$out" == *"PATH=/usr/bin:/bin"* && "$out" == *"VE="* ]]'
# nothing active: silent, PATH as it was
out=$(env -i HOME=$HOME PATH="/usr/local/bin:/usr/bin:/bin" bash -c ". $R/utilities/leave_envs.sh; echo PATH=\$PATH")
t "nothing active: says nothing, PATH unchanged" '[[ "$out" == "PATH=/usr/local/bin:/usr/bin:/bin" ]]'
# bash 3.2-ish: set -u in the sourcing script, an empty PATH entry
out=$(env -i HOME=$HOME PATH="$F/myvenv/bin::/usr/bin:/bin" VIRTUAL_ENV=$F/myvenv bash -uc ". $R/utilities/leave_envs.sh; echo PATH=\$PATH")
t "set -u, an empty PATH entry: fine" '[[ "$out" == *"PATH=/usr/bin:/bin"* ]]'
# the wizard with conda active picks the .venv / system python, not conda's
out=$(env -i HOME=$HOME PATH="$F/miniconda3/bin:/usr/bin:/bin" CONDA_PREFIX=$F/miniconda3 CONDA_EXE=$F/miniconda3/bin/conda CONDA_DEFAULT_ENV=base bash $R/utilities/clone_wizard.sh --help 2>&1 | head -3)
t "the wizard: says conda is left out" '[[ "$out" == *"left out for this run: conda (base)"* ]]'
# PyTV's own .venv activated by hand: left too, without a word
mkdir -p $F/repo/.venv/bin && touch $F/repo/main.py
out=$(env -i HOME=$HOME PATH="$F/repo/.venv/bin:/usr/bin:/bin" VIRTUAL_ENV=$F/repo/.venv bash -c ". $R/utilities/leave_envs.sh; echo PATH=\$PATH")
t "PyTV's own .venv activated: out of PATH, nothing said" '[[ "$out" == "PATH=/usr/bin:/bin" ]]'
rm -rf $F; echo "$ok ok, $bad failed"; [ $bad -eq 0 ]
